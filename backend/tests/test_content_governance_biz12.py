"""Content versioning and governance (BIZ-12, owner decisions 2026-10-31).

- Four-eyes: whoever wrote a version never approves it, not even with a light confirmation.
- A new version is flagged "possibly_minor" (small title or body corrections only) or
  "material" when submitted. MLR confirms a possibly minor revision with one click; material
  changes need the full review; nothing is approved automatically.
- The approved version stays usable while its next version is in review.
- The MLR page counts only recommendations held back by the content itself."""

from types import SimpleNamespace

import pytest
from conftest import REVIEW_CONTEXT, ApiClient, approve_by_signoffs, auth, new_session
from sqlalchemy import select

from app import cycle
from app.api import content as content_api
from app.content import governance as gov
from app.core import clock
from app.core.db import get_db
from app.datagen.generate import GenConfig, generate
from app.main import app
from app.models import AuditLog, Content, ContentReview, Nba
from app.models.enums import MlrStatus, NbaStatus
from app.services import serializers as out

ALL_OK = {p: {"verdict": "ok", "note": ""} for p in ("medical", "legal", "regulatory")}


@pytest.fixture(scope="module")
def env():
    db = new_session()
    generate(db, GenConfig(seed=47, n_patients=60, n_hcps=12, n_reps=2, n_care_managers=1))
    cycle.run(db)
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    yield ApiClient(app), db
    app.dependency_overrides.clear()
    db.close()


def library_items(db) -> list[Content]:
    """Approved library material that is the latest version of its lineage (nothing open)."""
    approved = db.scalars(
        select(Content)
        .where(Content.origin == "library", Content.mlr_status == MlrStatus.APPROVED)
        .order_by(Content.content_id)
    ).all()
    today = clock.get_today(db)
    return [
        c
        for c in approved
        if gov.versions(db, c.lineage_id)[-1].content_id == c.content_id
        and not gov.is_expired(c)
        and c.expiry_date is not None
        and c.expiry_date > today
    ]


def fields_of(c: Content, **changes) -> dict:
    body = {
        "title": c.title, "body": c.body, "action_type": c.action_type, "channels": c.channels,
        "measure": c.measure, "specialty": c.specialty, "claims": c.claims,
        "indication": c.indication, "safety_info": c.safety_info,
        "labelling_note": c.labelling_note, "jurisdictions": c.jurisdictions,
        "product": c.product,
    }  # fmt: skip
    # A library item that names a specialty targets it, not all specialties.
    context = {**REVIEW_CONTEXT, "target_all_specialties": not c.specialty}
    return {**{k: v for k, v in body.items() if v is not None}, **context, **changes}


def new_version(client, who, old: Content, **changes) -> dict:
    # Library items predate the review context (BIZ-06): give the approved version the same
    # context, so only the requested change differs.
    from sqlalchemy.orm import object_session

    for key, value in {**REVIEW_CONTEXT, "target_all_specialties": not old.specialty}.items():
        if getattr(old, key) in (None, False):
            setattr(old, key, value)
    object_session(old).commit()
    v2 = client.post(f"/api/content/{old.content_id}/revise", headers=auth(client, who))
    assert v2.status_code == 201, v2.text
    cid = v2.json()["content_id"]
    r = client.patch(
        f"/api/content/{cid}", json=fields_of(old, **changes), headers=auth(client, who)
    )
    assert r.status_code == 200, r.text
    r = client.post(f"/api/content/{cid}/submit", headers=auth(client, who))
    assert r.status_code == 200, r.text
    return r.json()


def decide(client, who, cid, decision, **extra):
    if decision == "approve":
        # A full approval is three sign-offs by different reviewers, `who` first (rule 78).
        return approve_by_signoffs(client, cid, who=who, take_over=True, **extra)
    return client.post(
        f"/api/content/{cid}/review",
        json={"decision": decision, "take_over": True, **extra},
        headers=auth(client, who),
    )


def typo_fix(text: str) -> str:
    # One character changed near the end: a correction, not a rewording.
    return text[:-1] + ("!" if text[-1] != "!" else ".")


# --- Classification (unit) ------------------------------------------------------------------


def version(**kw):
    base = {f: None for f in gov.VERSION_FIELDS}
    base.update(title="Refill reminder", body="Your refill is due in 3 days. Reply YES to confirm.")
    return SimpleNamespace(**{**base, **kw})


@pytest.mark.parametrize(
    ("changes", "kind"),
    [
        ({"body": "Your refill is due in 3 days.  Reply YES to confirm."}, "possibly_minor"),
        ({"body": "Your refill is due in 3 days. Reply YES to confirm!"}, "possibly_minor"),
        ({"title": "Refill reminders"}, "possibly_minor"),
        ({"body": "Your refill is due in 5 days. Reply YES to confirm."}, "material"),
        (
            {"body": "Talk to your pharmacist about cheaper options for your medicine today."},
            "material",
        ),
        ({"claims": [{"text": "x", "reference": "y"}]}, "material"),
        ({"indication": "Adults"}, "material"),
        ({"safety_info": "Changed"}, "material"),
        ({"jurisdictions": ["GB"]}, "material"),
        ({"product": "Brand X"}, "material"),
        ({"channels": ["sms"]}, "material"),
    ],
)
def test_only_small_wording_corrections_are_flagged_possibly_minor(changes, kind):
    got, changed = gov.classify_revision(version(), version(**changes))
    assert got == kind and changed == list(changes)


# --- Four-eyes --------------------------------------------------------------------------------


def test_the_reviewer_who_wrote_a_library_version_cannot_approve_it(env):
    client, db = env
    old = library_items(db)[0]
    v2 = new_version(client, "compliance1", old, body=old.body + " Updated wording for clarity.")
    cid = v2["content_id"]
    detail = client.get(f"/api/content/{cid}", headers=auth(client, "compliance1")).json()
    assert detail["four_eyes"] is True
    assert "sign_off" not in detail["actions"]["decide"]
    assert detail["signoff"]["can_sign"] == []
    for decision, extra in (("approve", ALL_OK), ("confirm_minor", {})):
        r = decide(client, "compliance1", cid, decision, **extra)
        assert r.status_code == 403 and r.json()["detail"]["code"] == "four_eyes"
    other = client.get(f"/api/content/{cid}", headers=auth(client, "compliance2")).json()
    assert other["four_eyes"] is False and "sign_off" in other["actions"]["decide"]
    assert other["signoff"]["can_sign"] == ["medical", "legal", "regulatory"]
    r = decide(client, "compliance2", cid, "approve", **ALL_OK)
    assert r.status_code == 200, r.text
    db.expire_all()
    assert db.get(Content, cid).mlr_status == MlrStatus.APPROVED
    assert db.get(Content, cid).approved_by_user_id != db.get(Content, cid).editor_user_ids[0]
    assert db.get(Content, old.content_id).mlr_status == MlrStatus.SUPERSEDED


# --- Minor revisions ---------------------------------------------------------------------------


def test_a_typo_fix_is_flagged_and_confirmed_with_one_click_by_another_reviewer(env):
    client, db = env
    old = library_items(db)[1]
    old_expiry = old.expiry_date
    v2 = new_version(client, "compliance1", old, body=typo_fix(old.body))
    cid = v2["content_id"]
    c = db.get(Content, cid)
    # Flagged, never approved automatically; the approved version is still usable meanwhile.
    assert c.mlr_status == MlrStatus.PENDING
    assert c.revision_kind == "possibly_minor" and c.changed_fields == ["body"]
    assert out.content_out(db.get(Content, old.content_id), clock.get_today(db))["usable"]
    detail = client.get(f"/api/content/{cid}", headers=auth(client, "compliance2")).json()
    assert detail["revision"] == {
        "kind": "possibly_minor", "changed_fields": ["body"], "light_review_of": old.content_id,
    }  # fmt: skip
    assert "confirm_minor" in detail["actions"]["decide"]
    r = decide(client, "compliance2", cid, "confirm_minor")
    assert r.status_code == 200, r.text
    db.expire_all()
    c = db.get(Content, cid)
    assert c.mlr_status == MlrStatus.APPROVED and c.expiry_date == old_expiry
    assert db.get(Content, old.content_id).mlr_status == MlrStatus.SUPERSEDED
    review = db.scalar(select(ContentReview).where(ContentReview.content_id == cid))
    assert review.decision == "confirm_minor" and review.content_version == c.version
    entry = db.scalar(
        select(AuditLog).where(
            AuditLog.action == "content_minor_revision_confirmed", AuditLog.entity_id == cid
        )
    )
    assert entry.detail["light_review_of"] == old.content_id


def test_material_changes_need_the_full_review(env):
    client, db = env
    old = library_items(db)[2]
    claims = [*(old.claims or []), {"text": "New synthetic claim", "reference": "Synthetic S-9"}]
    v2 = new_version(client, "compliance1", old, claims=claims)
    cid = v2["content_id"]
    assert db.get(Content, cid).revision_kind == "material"
    detail = client.get(f"/api/content/{cid}", headers=auth(client, "compliance2")).json()
    assert "confirm_minor" not in detail["actions"]["decide"]
    r = decide(client, "compliance2", cid, "confirm_minor")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "full_review_required"
    assert db.get(Content, cid).mlr_status == MlrStatus.PENDING
    # The approved version keeps working until the full review approves the new one.
    assert db.get(Content, old.content_id).mlr_status == MlrStatus.APPROVED
    assert decide(client, "compliance2", cid, "approve", **ALL_OK).status_code == 200


def test_no_light_confirmation_without_an_approved_in_date_version(env):
    client, db = env
    old = library_items(db)[3]
    v2 = new_version(client, "compliance1", old, body=typo_fix(old.body))
    cid = v2["content_id"]
    # The version it corrects is withdrawn meanwhile: only a full review can approve.
    r = decide(
        client, "compliance2", old.content_id, "withdraw", feedback="Withdrawn for the test."
    )
    assert r.status_code == 200, r.text
    r = decide(client, "compliance2", cid, "confirm_minor")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "full_review_required"


def test_a_representatives_minor_revision_is_confirmed_by_mlr(env):
    client, db = env
    rep = auth(client, "rep01")
    facts = {
        "title": "Adherence conversations", "action_type": "hcp_education",
        "body": "Three short questions that help patients talk about barriers.",
        "channels": ["portal"], "measure": "diabetes", "jurisdictions": ["US"], **REVIEW_CONTEXT,
        "claims": [{"text": "Asking helps disclosure", "reference": "Synthetic study S-1"}],
        "indication": "Adults with type 2 diabetes", "safety_info": "No product claim.",
    }  # fmt: skip
    draft = client.post("/api/content", json=facts, headers=rep).json()
    client.post(f"/api/content/{draft['content_id']}/submit", headers=rep)
    assert (
        decide(client, "compliance1", draft["content_id"], "approve", **ALL_OK).status_code == 200
    )
    v1 = db.get(Content, draft["content_id"])
    v2 = new_version(client, "rep01", v1, body=typo_fix(v1.body))
    assert db.get(Content, v2["content_id"]).revision_kind == "possibly_minor"
    assert decide(client, "compliance1", v2["content_id"], "confirm_minor").status_code == 200


# --- Held-back count -------------------------------------------------------------------------


def test_the_mlr_page_counts_only_holds_the_content_caused(env):
    client, db = env
    waiting = [
        n for n in db.scalars(select(Nba).where(Nba.status == NbaStatus.READY_FOR_REVIEW)).all()
    ][:2]
    cid = library_items(db)[-1].content_id
    waiting[0].withheld = {"content_id": cid, "failures": ["consent_missing"]}
    waiting[1].withheld = {"content_id": cid, "failures": ["mlr_pending"]}
    db.flush()
    assert content_api._waiting_on(db).get(cid, 0) == 1
