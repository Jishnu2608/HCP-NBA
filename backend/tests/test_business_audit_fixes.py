"""Business-side end-to-end audit fixes F-01 to F-22 (docs/Reports/BUSINESS_SIDE_FULL_E2E_AUDIT.md,
fixes authorised 2026-11-01). One regression test, or more, per finding that has server-side
behaviour; the frontend-only findings are covered by the Vitest suite."""

from datetime import timedelta

import pytest
from conftest import REVIEW_CONTEXT, ApiClient, approve_by_signoffs, auth, new_session
from sqlalchemy import select

from app import cycle
from app.ai import orchestrator
from app.ai.policy import fields as field_policy
from app.api.content import eligible_hcp_count
from app.commercial import tasks
from app.content import governance
from app.core import jurisdiction
from app.core.db import get_db
from app.core.permissions import ROLE_PERMISSIONS, Permission
from app.datagen.generate import GenConfig, generate
from app.integration import crm
from app.main import app
from app.models import AuditLog, Content, Hcp, Nba, ProductApproval, RepHcp, User
from app.models.enums import NbaStatus, Role, TargetType
from app.models.tables import utcnow
from app.nba import gates

ALL_OK = {p: {"verdict": "ok", "note": ""} for p in ("medical", "legal", "regulatory")}


@pytest.fixture(scope="module")
def env():
    db = new_session()
    generate(db, GenConfig(seed=91, n_patients=60, n_hcps=20, n_reps=3, n_care_managers=1))
    cycle.run(db)
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    hcp_user = db.scalar(select(User).where(User.username == "hcp0001"))
    owner_id = db.scalar(select(RepHcp.rep_user_id).where(RepHcp.hcp_id == hcp_user.hcp_id))
    owner = db.get(User, owner_id).username
    outsider = next(
        u.username
        for u in db.scalars(select(User).where(User.role == Role.MEDICAL_REP).order_by(User.id))
        if u.id != owner_id and db.get(RepHcp, (u.id, hcp_user.hcp_id)) is None
    )
    yield ApiClient(app), db, hcp_user.hcp_id, owner, outsider
    app.dependency_overrides.clear()
    db.close()


def proposal(**over) -> dict:
    return {
        "title": "Synthetic adherence digest", "action_type": "share_study", "channels": ["portal"],
        "body": "Synthetic digest of adherence signals for demonstration only.",
        "measure": "diabetes",
        "claims": [{"text": "Synthetic claim", "reference": "Synthetic study S-9"}],
        "indication": "Adults with type 2 diabetes", "safety_info": "Synthetic safety text.",
        "jurisdictions": ["US"], "classification": "educational", **REVIEW_CONTEXT, **over,
    }  # fmt: skip


def create(client, who, **over) -> dict:
    r = client.post("/api/content", json=proposal(**over), headers=auth(client, who))
    assert r.status_code == 201, r.text
    return r.json()


def submit(client, who, cid):
    return client.post(f"/api/content/{cid}/submit", headers=auth(client, who))


def review(client, who, cid, decision, **extra):
    if decision == "approve":
        # A full approval is three sign-offs by different reviewers, `who` first (rule 78).
        return approve_by_signoffs(client, cid, who=who, take_over=True, **extra)
    return client.post(
        f"/api/content/{cid}/review",
        json={"decision": decision, "take_over": True, **extra},
        headers=auth(client, who),
    )


def approved(client, rep, **over) -> str:
    c = create(client, rep, **over)
    assert submit(client, rep, c["content_id"]).status_code == 200
    done = review(client, "compliance1", c["content_id"], "approve", **ALL_OK)
    assert done.status_code == 200, done.text
    return c["content_id"]


def book(client, rep, hcp_id, **extra):
    return client.post(
        "/api/hcp-work",
        json={
            "hcp_id": hcp_id, "kind": "meeting", "reason": "Discuss adherence signals",
            "scheduled_at": "2060-03-02T10:00", "timezone": "America/New_York",
            "mode": "in_person", **extra,
        },
        headers=auth(client, rep),
    )  # fmt: skip


# --- F-01 AI engagement brief -----------------------------------------------------------------


def test_f01_brief_works_for_an_hcp_with_an_answered_meeting(env):
    client, db, hcp_id, owner, _ = env
    task = book(client, owner, hcp_id)
    assert task.status_code == 201, task.text
    answer = client.post(
        f"/api/me/meetings/{task.json()['id']}/respond",
        json={"response": "decline", "note": "Thursday would suit me better"},
        headers=auth(client, "hcp0001"),
    )
    assert answer.status_code == 200, answer.text
    r = client.get(
        f"/api/ai/engagement_brief/current?subject_id={hcp_id}", headers=auth(client, owner)
    )
    # 200 with the AI tables, 503 ai_unavailable without them: never a server error.
    assert r.status_code in (200, 503), r.text
    if r.status_code == 503:
        assert r.json()["detail"]["code"] == "ai_unavailable"
    else:
        assert "Thursday would suit me better" not in str(r.json()["result"])


def test_f01_every_hcp_work_field_is_classified():
    for name in ("mode_label", "pitch", "hcp_response", "hcp_responded_at", "hcp_response_note"):
        assert name in field_policy.FIELD_POLICY["hcp_task"]
    assert field_policy.FIELD_POLICY["hcp_task"]["hcp_response_note"] == field_policy.D.READER_ONLY


def test_f01_an_unclassified_field_gives_unavailable_not_a_server_error(env, monkeypatch):
    client, db, hcp_id, owner, _ = env
    trimmed = {k: v for k, v in field_policy.FIELD_POLICY["hcp_task"].items() if k != "mode_label"}
    monkeypatch.setitem(field_policy.FIELD_POLICY, "hcp_task", trimmed)
    if not orchestrator.ai_tables_present(db):
        pytest.skip("this test database has no AI tables")
    r = client.get(
        f"/api/ai/engagement_brief/current?subject_id={hcp_id}", headers=auth(client, owner)
    )
    assert r.status_code == 503 and r.json()["detail"]["code"] == "context_unavailable", r.text


# --- F-02 Outreach is the representative's alone ----------------------------------------------


def test_f02_only_representatives_hold_the_outreach_permission():
    assert Permission.HCP_CONTACT_PROPOSE in ROLE_PERMISSIONS[Role.MEDICAL_REP]
    for role in (Role.ADMIN, Role.COMPLIANCE, Role.CARE_MANAGER, Role.HCP, Role.PATIENT):
        assert Permission.HCP_CONTACT_PROPOSE not in ROLE_PERMISSIONS[role]


def test_f02_admin_cannot_originate_book_or_send_hcp_outreach(env):
    client, db, hcp_id, owner, _ = env
    admin = auth(client, "admin")
    assert client.get(f"/api/hcps/{hcp_id}/contact-options", headers=admin).status_code == 403
    r = client.post(
        f"/api/hcps/{hcp_id}/contact", json={"content_id": "CNT_003", "channel": "portal"},
        headers=admin,
    )  # fmt: skip
    assert r.status_code == 403
    assert book(client, "admin", hcp_id).status_code == 403
    assert client.get(f"/api/hcps/{hcp_id}/meeting-options", headers=admin).status_code == 403
    assert client.get("/api/hcp-work", headers=admin).status_code == 403
    waiting = db.scalar(
        select(Nba).where(Nba.target_type == TargetType.HCP, Nba.status == "ready_for_review")
    )
    detail = client.get(f"/api/nba/{waiting.id}", headers=admin).json()
    assert detail["can_review"] is False and detail["can_reject"] is True
    assert client.post(f"/api/nba/{waiting.id}/approve", json={}, headers=admin).status_code == 403
    assert client.post(f"/api/nba/{waiting.id}/send", headers=admin).status_code == 403
    # The administrator may still stop outreach (governance).
    stopped = client.post(
        f"/api/nba/{waiting.id}/reject", json={"reason": "Governance stop"}, headers=admin
    )
    assert stopped.status_code == 200, stopped.text
    assert db.get(Nba, waiting.id).status == NbaStatus.REJECTED


def test_f02_a_representative_engages_only_assigned_or_authorised_hcps(env):
    client, db, hcp_id, owner, outsider = env
    ok = client.get(f"/api/hcps/{hcp_id}/meeting-options", headers=auth(client, owner))
    assert ok.status_code == 200, ok.text
    assert book(client, outsider, hcp_id).status_code == 404
    r = client.post(
        f"/api/hcps/{hcp_id}/contact", json={"content_id": "CNT_003", "channel": "portal"},
        headers=auth(client, outsider),
    )  # fmt: skip
    assert r.status_code == 404


# --- F-03 / F-22 Default deny at submission and approval; one reach rule ----------------------


def test_f03_material_without_a_place_is_neither_submitted_nor_approved(env):
    client, db, _, owner, _ = env
    c = create(client, owner, jurisdictions=[])
    refused = submit(client, owner, c["content_id"])
    assert refused.status_code == 422, refused.text
    assert "at least one country or region" in refused.json()["detail"]["message"]
    # A pending version without places (older data) cannot be approved either.
    row = db.get(Content, c["content_id"])
    row.mlr_status = "pending"
    db.commit()
    r = review(client, "compliance1", c["content_id"], "approve", **ALL_OK)
    assert r.status_code == 422 and r.json()["detail"]["code"] == "incomplete_submission"


def test_f22_reach_count_follows_the_delivery_place_rule(env):
    _, db, _, _, _ = env
    hcps = db.scalars(select(Hcp)).all()
    states = {h.hcp_id: jurisdiction.place_of(h) for h in hcps}
    one_state = next(region for _, region in states.values() if region)
    in_state = sum(1 for _, region in states.values() if region == one_state)
    base = dict(audience=TargetType.HCP, specialty=None, classification="educational")
    assert eligible_hcp_count(db, Content(jurisdictions=[], **base)) == 0  # default deny
    assert eligible_hcp_count(db, Content(jurisdictions=["US"], **base)) == len(hcps)
    regional = Content(jurisdictions=[f"US-{one_state}"], **base)
    assert eligible_hcp_count(db, regional) == in_state  # region codes, not countries
    assert eligible_hcp_count(db, Content(jurisdictions=["IN-MH"], **base)) == 0
    # Promotional: the product's approval in each HCP's place counts, a region record winning.
    promo = db.scalar(select(Content).where(Content.classification == "promotional"))
    assert promo is not None
    full = eligible_hcp_count(db, promo)
    db.add(
        ProductApproval(
            product_id=promo.product_id, country="US", region=one_state, status="not_approved"
        )
    )
    db.flush()
    db.refresh(promo.product_ref)
    assert eligible_hcp_count(db, promo) == full - sum(
        1
        for h in hcps
        if states[h.hcp_id][1] == one_state
        and not gates.place_failures(
            Content(jurisdictions=promo.jurisdictions, **base), *states[h.hcp_id]
        )
        and (not promo.specialty or h.specialty == promo.specialty)
    )
    db.rollback()


def test_f22_place_failures_is_the_rule_content_failures_uses():
    c = Content(audience=TargetType.HCP, jurisdictions=[], classification="educational")
    assert gates.place_failures(c, "US", "MA") == [gates.JURISDICTION_MISSING]
    c.jurisdictions = ["US-MA"]
    assert gates.place_failures(c, "US", "MA") == []
    assert gates.place_failures(c, "US", "TX") == ["jurisdiction_mismatch"]


# --- F-04 Legacy minor revisions --------------------------------------------------------------


def test_f04_a_typo_fix_to_legacy_content_stays_possibly_minor():
    old = Content(title="Digest", body="Practical signals for a short visit.", claims=[])
    new = Content(
        title="Digest", body="Practical, signals for a short visit.", claims=[], **REVIEW_CONTEXT
    )
    kind, changed = governance.classify_revision(old, new)
    assert kind == governance.POSSIBLY_MINOR
    assert "purpose" in changed  # shown to MLR as added, without making it material


def test_f04_changing_context_that_was_already_stated_is_material():
    old = Content(title="Digest", body="Same body here.", claims=[], **REVIEW_CONTEXT)
    new = Content(
        title="Digest",
        body="Same body here.",
        claims=[],
        **{**REVIEW_CONTEXT, "estimated_reach": 9},
    )
    assert governance.classify_revision(old, new)[0] == governance.MATERIAL


# --- F-05 / F-06 Meeting options --------------------------------------------------------------


def test_f05_pitch_options_follow_the_hcp_and_the_meeting_mode(env):
    client, db, hcp_id, owner, _ = env
    portal_only = approved(client, owner, title="Portal-only digest", channels=["portal"])
    opts = client.get(
        f"/api/hcps/{hcp_id}/meeting-options?mode=in_person", headers=auth(client, owner)
    ).json()
    allowed = {c["content_id"] for c in opts["allowed"]}
    refused = {c["content_id"]: c for c in opts["not_allowed"]}
    assert portal_only not in allowed and "channel" in refused[portal_only]["reason"]
    refused_booking = book(client, owner, hcp_id, pitch_content_id=portal_only)
    assert refused_booking.status_code == 409
    detail = refused_booking.json()["detail"]
    assert detail["code"] == "pitch_not_allowed" and "channel_not_allowed" in detail["failures"]
    if allowed:
        assert book(client, owner, hcp_id, pitch_content_id=sorted(allowed)[0]).status_code == 201
    assert (
        client.get(
            f"/api/hcps/{hcp_id}/meeting-options?mode=teleport", headers=auth(client, owner)
        ).status_code
        == 422
    )


def test_f06_the_meeting_zone_defaults_to_the_hcp_and_aliases_are_canonical(env):
    client, db, hcp_id, owner, _ = env
    hcp = db.get(Hcp, hcp_id)
    opts = client.get(f"/api/hcps/{hcp_id}/meeting-options", headers=auth(client, owner)).json()
    assert opts["hcp_time_zone"] == jurisdiction.time_zone(*jurisdiction.place_of(hcp))
    assert "Asia/Calcutta" not in opts["time_zones"] and "Asia/Kolkata" in opts["time_zones"]
    task = book(client, owner, hcp_id, timezone="Asia/Calcutta", scheduled_at="2060-05-01T15:30")
    assert task.status_code == 201, task.text
    row = db.get(tasks.HcpTask, task.json()["id"])
    assert row.timezone == "Asia/Kolkata"
    assert row.scheduled_at.hour == 10 and row.scheduled_at.minute == 0  # 15:30 IST is 10:00 UTC
    assert book(client, owner, hcp_id, timezone="Mars/Olympus").status_code == 422


# --- F-07 Classification is consistent --------------------------------------------------------


def test_f07_promotional_material_is_never_hcp_education(env):
    client, _, _, owner, _ = env
    r = client.post(
        "/api/content",
        json=proposal(classification="promotional", product_id="PRD_001",
                      action_type="hcp_education"),
        headers=auth(client, owner),
    )  # fmt: skip
    assert r.status_code == 422 and r.json()["detail"]["code"] == "promotional_as_educational"


def test_f07_crm_records_and_recommendations_carry_the_classification(env):
    client, db, _, owner, _ = env
    assert {"content_classification", "product_code"} <= set(crm.FIELD_NAMES)
    promo = db.scalar(select(Content).where(Content.classification == "promotional"))
    nba = db.scalar(
        select(Nba).where(
            Nba.target_type == TargetType.HCP,
            Nba.target_id.in_(
                select(RepHcp.hcp_id).where(
                    RepHcp.rep_user_id == db.scalar(select(User.id).where(User.username == owner))
                )
            ),
        )
    )
    saved = (nba.content_id, nba.status, nba.reviewed_ts)
    nba.content_id, nba.status, nba.reviewed_ts = promo.content_id, "approved", utcnow()
    db.commit()
    rows = client.get(
        "/api/integration/crm/records?status=approved", headers=auth(client, owner)
    ).json()["records"]
    rec = next(r for r in rows if r["recommendation_id"] == nba.id)
    assert rec["content_classification"] == "promotional"
    assert rec["product_code"] == promo.product_id
    detail = client.get(f"/api/nba/{nba.id}", headers=auth(client, owner)).json()
    assert detail["content"]["classification"] == "promotional"
    nba.content_id, nba.status, nba.reviewed_ts = saved
    db.commit()


# --- F-08 Proposal audit origin ---------------------------------------------------------------


def test_f08_a_proposal_starts_with_the_representative_not_the_engine(env):
    client, db, hcp_id, owner, _ = env
    options = client.get(f"/api/hcps/{hcp_id}/contact-options", headers=auth(client, owner)).json()[
        "options"
    ]
    choice = next((o for o in options if o["eligible"]), None)
    if choice is None:
        pytest.skip("no eligible option for this HCP today")
    for open_nba in db.scalars(
        select(Nba).where(Nba.target_id == hcp_id, Nba.status.in_(("ready_for_review", "approved")))
    ):
        open_nba.status = "rejected"
    db.commit()
    r = client.post(
        f"/api/hcps/{hcp_id}/contact",
        json={"content_id": choice["content_id"], "channel": choice["channel"]},
        headers=auth(client, owner),
    )
    assert r.status_code == 201, r.text
    actions = [
        a.action
        for a in db.scalars(
            select(AuditLog).where(AuditLog.nba_id == r.json()["id"]).order_by(AuditLog.id)
        )
    ]
    assert actions[0] == "nba_proposed_by_rep" and "nba_generated" not in actions


# --- F-09 Authorised representative on the HCP card -------------------------------------------


def test_f09_the_hcp_sees_who_is_authorised_and_until_when(env):
    client, db, hcp_id, owner, outsider = env
    from app.models import CrossTerritoryRequest

    hcp_user = db.scalar(select(User).where(User.username == "hcp0001"))
    rep = db.scalar(select(User).where(User.username == outsider))
    hcp = db.get(Hcp, hcp_id)
    from app.commercial import territories

    home = territories.hcp_territory(db, hcp)
    req = CrossTerritoryRequest(
        kind="hcp", hcp_id=hcp_id, territory_id=home.territory_id,
        requested_by_user_id=hcp_user.id, rep_user_id=rep.id, reason="Synthetic test request",
        status="approved", decided_at=utcnow(), expires_at=utcnow() + timedelta(days=30),
    )  # fmt: skip
    db.add(req)
    db.commit()
    card = client.get("/api/me/representative", headers=auth(client, "hcp0001")).json()
    names = [a["name"] for a in card["authorised"]]
    assert rep.display_name in names
    assert all(a["expires_at"] for a in card["authorised"])
    assert rep.email not in str(card)
    mine = client.get("/api/me/territory-requests", headers=auth(client, "hcp0001")).json()
    shown = next(r for r in mine["requests"] if r["id"] == req.id)
    assert shown["rep"] == rep.display_name and shown["expires_at"]
    db.delete(req)
    db.commit()


# --- F-11 Readable places ---------------------------------------------------------------------


def test_f11_places_are_named_not_coded(env):
    client, db, _, owner, _ = env
    body = client.get("/api/products", headers=auth(client, "compliance1")).json()
    labels = [a["place_label"] for p in body for a in p["approvals"]]
    assert "United States" in labels and all("(" not in x for x in labels)
    c = create(client, owner, jurisdictions=["US-MA", "IN-MH"])
    detail = client.get(f"/api/content/{c['content_id']}", headers=auth(client, owner)).json()
    assert detail["jurisdiction_names"] == ["Massachusetts, United States", "Maharashtra, India"]
    promo = create(
        client, owner, classification="promotional", product_id="PRD_001", jurisdictions=["DE"]
    )
    assert submit(client, owner, promo["content_id"]).status_code == 200
    r = review(client, "compliance1", promo["content_id"], "approve", **ALL_OK)
    assert r.status_code == 409 and "Germany" in r.json()["detail"]["message"]
    assert "this country" not in gates.describe(["jurisdiction_mismatch", "product_not_approved"])


# --- F-12 Withdrawal stops, never "expires" ---------------------------------------------------


def test_f12_withdrawal_blocks_open_hcp_recommendations_with_the_reason(env):
    client, db, hcp_id, owner, _ = env
    nba = db.scalar(
        select(Nba).where(Nba.target_type == TargetType.HCP, Nba.status == "ready_for_review")
    )
    if nba is None:
        pytest.skip("no open HCP recommendation")
    c = db.get(Content, nba.content_id)
    stopped = governance.expire_open_recommendations(db, c, "Stopped: test", withdrawn=True)
    assert nba.id in stopped and nba.status == NbaStatus.BLOCKED and nba.block_reason
    db.rollback()


# --- F-13 Seeded submission dates -------------------------------------------------------------


def test_f13_every_submitted_seeded_version_has_a_submission_date(env):
    _, db, _, _, _ = env
    seeded = db.scalars(
        select(Content).where(Content.origin == "library", Content.mlr_status != "draft")
    ).all()
    assert seeded and all(c.submitted_at is not None for c in seeded)
    assert all(c.decided_at is not None for c in seeded if c.mlr_status != "pending")


# --- F-17 NPI validation ----------------------------------------------------------------------


def test_f17_malformed_npi_is_422_and_unknown_is_404(env):
    client, _, _, owner, _ = env
    bad = client.get("/api/territory/lookup?npi=123", headers=auth(client, owner))
    assert bad.status_code == 422 and bad.json()["detail"]["code"] == "invalid_npi"
    letters = client.get("/api/territory/lookup?npi=12345abcde", headers=auth(client, owner))
    assert letters.status_code == 422
    unknown = client.get("/api/territory/lookup?npi=0000000000", headers=auth(client, owner))
    assert unknown.status_code == 404


# --- F-18 Product vocabulary and label --------------------------------------------------------


def test_f18_products_use_the_therapy_area_list_and_are_labelled_synthetic(env):
    client, db, _, _, _ = env
    reviewer = auth(client, "compliance1")
    options = client.get("/api/content/options", headers=reviewer).json()
    assert options["therapy_areas"] == ["Diabetes", "Cardiovascular", "Cholesterol"]
    free = client.post(
        "/api/products",
        json={"name": "SYN-Free 1", "therapy_area": "Whatever", "indication": "Synthetic"},
        headers=reviewer,
    )
    assert free.status_code == 422
    made = client.post(
        "/api/products",
        json={"name": "SYN-Listed 1", "therapy_area": "Diabetes", "indication": "Synthetic"},
        headers=reviewer,
    )
    assert made.status_code == 201, made.text
    assert made.json()["synthetic"] is True
