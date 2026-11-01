"""Jurisdictions, care clearance, territories and cross-territory engagement (BIZ-11, owner
decisions 2026-10-31). Ownership (the assignment), territory authorisation and jurisdiction
clearance are separate: an authorised representative still needs content and product cleared
for the HCP's place."""

import importlib.util
from datetime import timedelta
from pathlib import Path

import pytest
from conftest import ApiClient, auth, new_session
from sqlalchemy import select

from app import cycle
from app.core import clock, jurisdiction
from app.core.db import get_db
from app.datagen import geography
from app.datagen.generate import GenConfig, generate
from app.main import app
from app.models import (
    AuditLog,
    Content,
    CrossTerritoryRequest,
    Hcp,
    Nba,
    ProductApproval,
    RepHcp,
    RepTerritory,
    User,
)
from app.models.tables import utcnow
from app.nba import gates

ALL_OK = {p: {"verdict": "ok", "note": ""} for p in ("medical", "legal", "regulatory")}


@pytest.fixture(scope="module")
def env():
    db = new_session()
    generate(db, GenConfig(seed=73, n_patients=80, n_hcps=20, n_reps=2, n_care_managers=1))
    cycle.run(db)
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    hcp_user = db.scalar(select(User).where(User.username == "hcp0001"))
    owner_id = db.scalar(select(RepHcp.rep_user_id).where(RepHcp.hcp_id == hcp_user.hcp_id))
    owner = db.get(User, owner_id).username
    outsider = "rep02" if owner == "rep01" else "rep01"
    yield ApiClient(app), db, hcp_user.hcp_id, owner, outsider
    app.dependency_overrides.clear()
    db.close()


# --- Geography --------------------------------------------------------------------------------


def test_us_and_india_with_every_state_and_union_territory():
    assert len(jurisdiction.US_STATES) >= 50 and jurisdiction.regions_of("US")["CA"] == "California"
    india = jurisdiction.regions_of("IN")
    assert len(india) == 36 and len(jurisdiction.INDIA_UNION_TERRITORIES) == 8
    assert india["MH"] == "Maharashtra" and india["DL"] == "Delhi" and india["LA"] == "Ladakh"
    assert jurisdiction.parse_jurisdiction("IN-MH") == ("IN", "MH")
    assert jurisdiction.parse_jurisdiction("IN-XX") is None
    assert jurisdiction.parse_jurisdiction("US") == ("US", None)
    assert jurisdiction.validate("IN", "KA") == ("IN", "KA")


def test_default_deny_and_region_coverage():
    assert not jurisdiction.covers(None, "US", "CA") and not jurisdiction.covers([], "US", None)
    assert jurisdiction.covers(["US"], "US", "CA")  # a whole country covers its regions
    assert jurisdiction.covers(["IN-MH"], "IN", "MH") and not jurisdiction.covers(
        ["IN-MH"], "IN", "KA"
    )
    assert not jurisdiction.covers(["US"], "IN", "MH")  # one country never implies another
    assert not jurisdiction.covers(["US"], None, None)  # unknown place: no


# --- Gates ---------------------------------------------------------------------------------------


def test_content_with_no_places_is_used_nowhere(env):
    _, db, _, _, _ = env
    item = db.scalar(
        select(Content).where(
            Content.audience == "HCP",
            Content.mlr_status == "approved",
            Content.classification == "educational",
        )
    )
    day = clock.get_today(db)
    saved = item.jurisdictions
    item.jurisdictions = None
    assert gates.JURISDICTION_MISSING in gates.content_failures(
        item, "HCP", item.channels[0], day, "US", "CA"
    )
    item.jurisdictions = ["IN-MH"]
    assert "jurisdiction_mismatch" in gates.content_failures(
        item, "HCP", item.channels[0], day, "IN", "KA"
    )
    assert not {"jurisdiction_mismatch", gates.JURISDICTION_MISSING} & set(
        gates.content_failures(item, "HCP", item.channels[0], day, "IN", "MH")
    )
    item.jurisdictions = saved


def test_product_approval_is_per_place_and_a_region_record_wins(env):
    _, db, _, _, _ = env
    promo = db.scalar(select(Content).where(Content.product_id == "PRD_001"))
    day = clock.get_today(db)
    saved = promo.jurisdictions
    promo.jurisdictions = ["US", "IN"]
    db.add(
        ProductApproval(product_id="PRD_001", country="IN", status="approved", reference="SYN-IN")
    )
    db.add(ProductApproval(product_id="PRD_001", country="IN", region="KA", status="not_approved"))
    db.flush()
    db.expire(promo.product_ref)
    fails = lambda c, r: gates.content_failures(promo, "HCP", promo.channels[0], day, c, r)  # noqa: E731
    assert gates.PRODUCT_NOT_APPROVED not in fails("IN", "MH")
    assert gates.PRODUCT_NOT_APPROVED in fails("IN", "KA")
    promo.jurisdictions = saved
    db.rollback()


def test_care_content_needs_the_hospitals_clearance_not_mlr(env):
    client, db, _, _, _ = env
    item = db.scalar(
        select(Content).where(Content.audience == "PATIENT", Content.mlr_status == "approved")
    )
    day = clock.get_today(db)
    channel = item.channels[0]
    assert gates.CARE_CLEARANCE_MISSING not in gates.content_failures(
        item, "PATIENT", channel, day, "US", "TX"
    )
    # The demo clearance covers the US only: India is not cleared even if the content says so.
    item.jurisdictions = ["US", "IN"]
    assert gates.CARE_CLEARANCE_MISSING in gates.content_failures(
        item, "PATIENT", channel, day, "IN", "DL"
    )
    # Revoking the US clearance stops US distribution at once; MLR approval does not stand in.
    admin = auth(client, "admin")
    clearance = item.care_clearances[0]
    r = client.post(
        f"/api/content/{item.content_id}/care-clearance/{clearance.id}/revoke",
        json={"reason": "Hospital governance withdrew it."}, headers=admin,
    )  # fmt: skip
    assert r.status_code == 200, r.text
    db.expire(item)
    assert item.mlr_status == "approved"
    assert gates.CARE_CLEARANCE_MISSING in gates.content_failures(
        item, "PATIENT", channel, day, "US", "TX"
    )
    r = client.post(
        f"/api/content/{item.content_id}/care-clearance",
        json={
            "place": "US", "authority": "Synthetic hospital governance board",
            "reference": "SYN-CARE-9",
        },
        headers=admin,
    )  # fmt: skip
    assert r.status_code == 201, r.text
    db.expire(item)
    assert gates.CARE_CLEARANCE_MISSING not in gates.content_failures(
        item, "PATIENT", channel, day, "US", "TX"
    )
    entry = db.scalar(select(AuditLog).where(AuditLog.action == "care_clearance_recorded"))
    assert entry.detail["authority"] == "Synthetic hospital governance board"
    # Only the administrator records it; Compliance (MLR) cannot.
    r = client.post(
        f"/api/content/{item.content_id}/care-clearance",
        json={"place": "GB", "authority": "MLR", "reference": "X-1"},
        headers=auth(client, "compliance1"),
    )  # fmt: skip
    assert r.status_code == 403
    # HCP content is not cleared by a hospital.
    hcp_item = db.scalar(select(Content).where(Content.audience == "HCP"))
    r = client.post(
        f"/api/content/{hcp_item.content_id}/care-clearance",
        json={"place": "US", "authority": "Board", "reference": "X-2"}, headers=admin,
    )  # fmt: skip
    assert r.status_code == 422


def test_the_engine_respects_default_deny(env):
    _, db, _, _, _ = env
    latest = db.scalar(select(Nba.cycle_id).order_by(Nba.cycle_id.desc()))
    ready = db.scalars(
        select(Nba).where(Nba.cycle_id == latest, Nba.status == "ready_for_review")
    ).all()
    assert ready
    contents = {c.content_id: c for c in db.scalars(select(Content))}
    for n in ready:
        assert contents[n.content_id].jurisdictions, n.id


# --- Synthetic migration --------------------------------------------------------------------------


def test_the_synthetic_migration_is_us_only_idempotent_and_spares_explicit_choices(env):
    _, db, _, _, _ = env
    library = db.scalars(select(Content).where(Content.origin == "library")).all()
    explicit = library[0]
    explicit.jurisdictions = ["GB"]
    library[1].jurisdictions = None
    proposed = Content(
        content_id="CNT_990", version=1, lineage_id="CNT_990", origin="submitted", title="Real",
        body="Real proposal", audience="HCP", action_type="hcp_education",
        topic="general_adherence",
        channels=["portal"], mlr_status="draft",
    )  # fmt: skip
    db.add(proposed)
    db.flush()
    first = geography.apply(db)
    assert first["content_us"] == 1 and library[1].jurisdictions == ["US"]
    assert explicit.jurisdictions == ["GB"] and proposed.jurisdictions is None
    assert geography.apply(db) == {
        "content_us": 0,
        "care_clearances": 0,
        "territories": 0,
        "rep_territories": 0,
    }
    # The migration's own data step follows the same rules on the same data.
    spec = importlib.util.spec_from_file_location(
        "m",
        Path(__file__).parents[1] / "alembic/versions/c7f3a9e2b5d1_jurisdictions_territories.py",
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    db.flush()
    assert module.migrate_synthetic_data(db.connection()) == {
        "content_us": 0, "care_clearances": 0, "territories": 0, "rep_territories": 0,
    }  # fmt: skip
    db.rollback()


# --- Assigned representative card ----------------------------------------------------------------


def test_the_hcp_sees_their_assigned_representative_without_contact_details(env):
    client, db, hcp_id, owner, _ = env
    body = client.get("/api/me/representative", headers=auth(client, "hcp0001")).json()
    rep = db.scalar(select(User).where(User.username == owner))
    assert [r["name"] for r in body["assigned"]] == [rep.display_name]
    assert body["assigned"][0]["territories"] and body["your_territory"]
    flat = str(body)
    assert rep.email not in flat and "@" not in flat and "phone" not in flat
    assert client.get("/api/me/representative", headers=auth(client, owner)).status_code == 403


def test_an_hcp_without_a_representative_gets_an_empty_card(env):
    client, db, hcp_id, owner, _ = env
    links = db.scalars(select(RepHcp).where(RepHcp.hcp_id == hcp_id)).all()
    saved = [(r.rep_user_id, r.hcp_id) for r in links]
    for r in links:
        db.delete(r)
    db.commit()
    assert (
        client.get("/api/me/representative", headers=auth(client, "hcp0001")).json()["assigned"]
        == []
    )
    for rep_id, h in saved:
        db.add(RepHcp(rep_user_id=rep_id, hcp_id=h))
    db.commit()


# --- Cross-territory ------------------------------------------------------------------------------


def outsider_hcp(db, outsider_username) -> Hcp:
    rep = db.scalar(select(User).where(User.username == outsider_username))
    mine = set(db.scalars(select(RepHcp.hcp_id).where(RepHcp.rep_user_id == rep.id)))
    return db.scalar(
        select(Hcp).where(Hcp.hcp_id.not_in(mine), Hcp.npi.is_not(None)).order_by(Hcp.hcp_id)
    )


def test_a_rep_asks_by_npi_and_only_an_administrator_decides(env):
    client, db, hcp_id, owner, outsider = env
    target = db.get(Hcp, hcp_id)
    out = auth(client, outsider)
    assert client.get(f"/api/hcps/{hcp_id}", headers=out).status_code == 404  # outside scope
    found = client.get(f"/api/territory/lookup?npi={target.npi}", headers=out).json()
    assert found["hcp_id"] == hcp_id and not found["assigned_to_you"] and found["territory"]
    assert set(found) == {
        "hcp_id",
        "name",
        "specialty",
        "territory",
        "assigned_to_you",
        "authorised",
    }
    r = client.post(
        "/api/territory-requests", json={"hcp_id": hcp_id, "reason": "short"}, headers=out
    )
    assert r.status_code == 422
    r = client.post(
        "/api/territory-requests",
        json={"hcp_id": hcp_id, "reason": "The HCP asked for our oncology outcomes data."},
        headers=out,
    )  # fmt: skip
    assert r.status_code == 201, r.text
    req_id = r.json()["id"]
    # Representatives (including the requester) and Compliance cannot decide.
    for who in (outsider, owner, "compliance1", "hcp0001"):
        d = client.post(
            f"/api/territory-requests/{req_id}/decision",
            json={"approve": True},
            headers=auth(client, who),
        )
        assert d.status_code == 403, who
    d = client.post(
        f"/api/territory-requests/{req_id}/decision", json={"approve": True, "days": 30},
        headers=auth(client, "admin"),
    )  # fmt: skip
    assert d.status_code == 200 and d.json()["status"] == "approved", d.text
    log = db.scalar(select(AuditLog).where(AuditLog.action == "cross_territory_approved"))
    assert log.detail["hcp_id"] == hcp_id and log.detail["territory"]
    # Decided once only.
    again = client.post(
        f"/api/territory-requests/{req_id}/decision",
        json={"approve": False, "note": "No"},
        headers=auth(client, "admin"),
    )
    assert again.status_code == 409


def test_an_authorised_rep_engages_within_scope_and_ownership_stays(env):
    client, db, hcp_id, owner, outsider = env
    out = auth(client, outsider)
    assert client.get(f"/api/hcps/{hcp_id}", headers=out).status_code == 200
    # Ownership unchanged: the assignment, the card and the owner's notice.
    owner_id = db.scalar(select(User.id).where(User.username == owner))
    assert {r.rep_user_id for r in db.scalars(select(RepHcp).where(RepHcp.hcp_id == hcp_id))} == {
        owner_id
    }
    card = client.get("/api/me/representative", headers=auth(client, "hcp0001")).json()
    assert len(card["assigned"]) == 1
    notices = client.get("/api/territory/notices", headers=auth(client, owner)).json()
    assert notices and notices[0]["hcp_id"] == hcp_id
    before = client.get("/api/me/attention", headers=auth(client, owner)).json()["hcp_work"]
    client.post("/api/territory/notices/seen", headers=auth(client, owner))
    after = client.get("/api/me/attention", headers=auth(client, owner)).json()["hcp_work"]
    assert after == before - len(notices)
    # Scope: no contact-preference recording; the owner's open work is not shown.
    r = client.post(
        f"/api/hcps/{hcp_id}/contact-preferences",
        json={"channel": "email", "granted": False},
        headers=out,
    )
    assert r.status_code == 403
    profile = client.get(f"/api/hcps/{hcp_id}", headers=out).json()
    assert all(w["yours"] for w in profile["open_work"])
    # The engine's recommendations for the HCP stay the owner's.
    queue = client.get("/api/nba?target_type=HCP&limit=200", headers=out).json()["items"]
    assert all(n["target_id"] != hcp_id for n in queue)


def test_authorisation_does_not_clear_content_or_bypass_contact_gates(env):
    client, db, hcp_id, owner, outsider = env
    out = auth(client, outsider)
    hcp = db.get(Hcp, hcp_id)
    # Content not cleared for the HCP's place is not offered or accepted.
    options = client.get(f"/api/hcps/{hcp_id}/contact-options", headers=out).json()["options"]
    country, region = jurisdiction.place_of(hcp)
    contents = {c.content_id: c for c in db.scalars(select(Content))}
    for o in options:
        if o["eligible"]:
            assert jurisdiction.covers(contents[o["content_id"]].jurisdictions, country, region)
    # An opt-out still stops the authorised representative's meeting.
    client.put(
        "/api/me/contact-preferences",
        json={"channel": "rep_visit", "granted": False},
        headers=auth(client, "hcp0001"),
    )
    r = client.post(
        "/api/hcp-work",
        json={"hcp_id": hcp_id, "kind": "meeting", "reason": "Discuss", "mode": "in_person",
              "scheduled_at": "2099-09-01T10:00", "timezone": "UTC"},
        headers=out,
    )  # fmt: skip
    assert r.status_code == 409 and r.json()["detail"]["code"] == "hcp_opted_out"
    client.put(
        "/api/me/contact-preferences",
        json={"channel": "rep_visit", "granted": True},
        headers=auth(client, "hcp0001"),
    )


def test_an_expired_authorisation_closes_access(env):
    client, db, hcp_id, owner, outsider = env
    rep = db.scalar(select(User).where(User.username == outsider))
    req = db.scalar(
        select(CrossTerritoryRequest).where(
            CrossTerritoryRequest.rep_user_id == rep.id, CrossTerritoryRequest.status == "approved"
        )
    )
    req.expires_at = utcnow() - timedelta(minutes=1)
    db.commit()
    assert client.get(f"/api/hcps/{hcp_id}", headers=auth(client, outsider)).status_code == 404


def test_an_hcp_asks_for_another_territory_and_the_admin_picks_a_rep_who_covers_it(env):
    client, db, hcp_id, owner, outsider = env
    me = auth(client, "hcp0001")
    own = client.get("/api/me/representative", headers=me).json()["your_territory"]
    listing = client.get("/api/me/territory-requests", headers=me).json()
    other = next(t for t in listing["territories"] if t["label"] != own)
    r = client.post(
        "/api/me/territory-requests",
        json={"territory_id": other["territory_id"], "details": "Interested in a regional study."},
        headers=me,
    )
    assert r.status_code == 201, r.text
    # The HCP's view of their request: never internal notes; the authorised representative's
    # name and the end date are theirs to see once approved (F-09).
    assert set(r.json()) <= {
        "id", "territory", "reason", "status", "created_at", "decided_at", "rep", "expires_at",
    }  # fmt: skip
    req_id = r.json()["id"]
    covering = db.scalar(
        select(RepTerritory.rep_user_id).where(RepTerritory.territory_id == other["territory_id"])
    )
    not_covering = db.scalar(select(User.id).where(User.role == "medical_rep", User.id != covering))
    admin = auth(client, "admin")
    bad = client.post(
        f"/api/territory-requests/{req_id}/decision",
        json={"approve": True, "rep_user_id": not_covering},
        headers=admin,
    )
    assert bad.status_code in (409, 422)
    owner_id = db.scalar(select(User.id).where(User.username == owner))
    if covering != owner_id:
        ok = client.post(
            f"/api/territory-requests/{req_id}/decision",
            json={"approve": True, "rep_user_id": covering},
            headers=admin,
        )
        assert ok.status_code == 200 and ok.json()["rep"]
    reject = client.post(
        "/api/me/territory-requests",
        json={"territory_id": other["territory_id"], "details": "Second request for the test."},
        headers=me,
    )
    if reject.status_code == 201:
        r = client.post(
            f"/api/territory-requests/{reject.json()['id']}/decision",
            json={"approve": False},
            headers=admin,
        )
        assert r.status_code == 422  # a refusal needs its reason
