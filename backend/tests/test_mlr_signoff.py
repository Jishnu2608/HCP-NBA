"""Separate medical, legal and regulatory MLR sign-off (Master_Build rule 78, owner decisions
2026-11-04).

- A reviewer signs off only the disciplines an administrator qualified them for; a
  qualification is an assignment (`mlr:qualification:manage`), never a role change.
- Three different people sign medical, legal and regulatory; whoever wrote the version signs
  none; the third sign-off approves the version (every gate re-checked).
- One person can no longer approve alone; a concern is a request for changes or a rejection,
  which voids the open sign-offs.
- A possibly minor revision is still confirmed by one reviewer.
"""

import pytest
from conftest import REVIEW_CONTEXT, ApiClient, auth, new_session
from sqlalchemy import select

from app import cycle
from app.core.db import get_db
from app.datagen.generate import GenConfig, generate
from app.main import app
from app.models import AuditLog, Content, ContentReview, ContentSignoff, MlrQualification, User
from app.models.enums import MlrStatus

OK = {"verdict": "ok", "note": ""}


@pytest.fixture(autouse=True)
def three_reviewers(monkeypatch):
    """Rule 78 as designed, whatever a local .env says (NBA_MLR_SINGLE_REVIEWER)."""
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "mlr_single_reviewer", False)


@pytest.fixture(scope="module")
def env():
    db = new_session()
    generate(db, GenConfig(seed=53, n_patients=40, n_hcps=12, n_reps=2, n_care_managers=1))
    cycle.run(db)
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    client = ApiClient(app)
    for who in ("compliance1", "compliance2", "compliance3", "compliance4"):
        auth(client, who)  # onboard the test reviewers (qualified in every discipline)
    yield client, db
    app.dependency_overrides.clear()
    db.close()


def proposal(client, rep="rep01") -> str:
    body = {
        "title": "Synthetic adherence digest", "action_type": "share_study", "channels": ["portal"],
        "body": "Synthetic digest of adherence signals for demonstration only.",
        "measure": "diabetes",
        "claims": [{"text": "Synthetic claim", "reference": "Synthetic study S-9"}],
        "indication": "Adults with type 2 diabetes", "safety_info": "Synthetic safety text.",
        "jurisdictions": ["US"], "classification": "educational", **REVIEW_CONTEXT,
    }  # fmt: skip
    r = client.post("/api/content", json=body, headers=auth(client, rep))
    assert r.status_code == 201, r.text
    cid = r.json()["content_id"]
    s = client.post(f"/api/content/{cid}/submit", headers=auth(client, rep))
    assert s.status_code == 200, s.text
    return cid


def sign(client, who, cid, discipline, view=OK, **extra):
    return client.post(
        f"/api/content/{cid}/review",
        json={"decision": "sign_off", "discipline": discipline, discipline: view, **extra},
        headers=auth(client, who),
    )


def uid(db, who) -> int:
    return db.scalar(select(User.id).where(User.email == f"{who}@nba.demo"))


def code(r) -> str:
    return r.json()["detail"]["code"]


def test_three_different_reviewers_approve_and_one_cannot_alone(env):
    client, db = env
    cid = proposal(client)
    alone = client.post(
        f"/api/content/{cid}/review",
        json={"decision": "approve", "medical": OK, "legal": OK, "regulatory": OK},
        headers=auth(client, "compliance1"),
    )
    assert alone.status_code == 422 and code(alone) == "signoff_required"
    assert sign(client, "compliance1", cid, "medical").status_code == 200
    # One person, one discipline per version.
    twice = sign(client, "compliance1", cid, "legal")
    assert twice.status_code == 403 and code(twice) == "one_discipline_per_reviewer"
    again = sign(client, "compliance2", cid, "medical")
    assert again.status_code == 409 and code(again) == "already_signed"
    detail = client.get(f"/api/content/{cid}", headers=auth(client, "compliance2")).json()
    assert detail["mlr_status"] == "pending"
    assert [s["discipline"] for s in detail["signoff"]["signed"]] == ["medical"]
    assert detail["signoff"]["can_sign"] == ["legal", "regulatory"]
    assert sign(client, "compliance2", cid, "legal").status_code == 200
    db.expire_all()
    assert db.get(Content, cid).mlr_status == MlrStatus.PENDING
    done = sign(client, "compliance3", cid, "regulatory", {"verdict": "ok", "note": "Label OK"})
    assert done.status_code == 200 and done.json()["mlr_status"] == "approved"
    review = db.scalar(select(ContentReview).where(ContentReview.content_id == cid))
    assert review.decision == "approve" and review.regulatory == {
        "verdict": "ok",
        "note": "Label OK",
    }
    approved = db.scalar(
        select(AuditLog).where(AuditLog.entity_id == cid, AuditLog.action == "content_approved")
    )
    assert approved.detail["signed_off_by"] == {
        "medical": uid(db, "compliance1"),
        "legal": uid(db, "compliance2"),
        "regulatory": uid(db, "compliance3"),
    }
    signed = db.scalars(
        select(AuditLog).where(AuditLog.entity_id == cid, AuditLog.action == "content_signed_off")
    ).all()
    assert len(signed) == 3


def test_a_concern_is_not_a_sign_off_and_a_decision_voids_the_round(env):
    client, db = env
    cid = proposal(client)
    concern = sign(
        client, "compliance1", cid, "legal", {"verdict": "concern", "note": "Overstated"}
    )
    assert concern.status_code == 422 and code(concern) == "concern_open"
    missing = client.post(
        f"/api/content/{cid}/review",
        json={"decision": "sign_off", "discipline": "legal"},
        headers=auth(client, "compliance1"),
    )
    assert missing.status_code == 422 and code(missing) == "perspective_missing"
    assert sign(client, "compliance1", cid, "medical").status_code == 200
    back = client.post(
        f"/api/content/{cid}/review",
        json={"decision": "request_changes", "take_over": True, "feedback": "Soften the claim.",
              "legal": {"verdict": "concern", "note": "Overstated"}},
        headers=auth(client, "compliance2"),
    )  # fmt: skip
    assert back.status_code == 200
    rows = db.scalars(select(ContentSignoff).where(ContentSignoff.content_id == cid)).all()
    assert rows and all(r.voided_at is not None for r in rows)


def test_the_author_signs_nothing_and_an_unqualified_reviewer_is_refused(env):
    client, db = env
    cid = proposal(client)
    db.get(Content, cid).editor_user_ids = [uid(db, "compliance4")]
    db.commit()
    wrote = sign(client, "compliance4", cid, "medical")
    assert wrote.status_code == 403 and code(wrote) == "four_eyes"
    detail = client.get(f"/api/content/{cid}", headers=auth(client, "compliance4")).json()
    assert "sign_off" not in detail["actions"]["decide"] and detail["signoff"]["can_sign"] == []
    # An administrator narrows compliance3 to medical only.
    r = client.put(
        f"/api/admin/users/{uid(db, 'compliance3')}/mlr-qualifications",
        json={"disciplines": ["medical"]},
        headers=auth(client, "admin"),
    )
    assert r.status_code == 200 and r.json()["mlr_disciplines"] == ["medical"]
    refused = sign(client, "compliance3", cid, "legal")
    assert refused.status_code == 403 and code(refused) == "not_qualified"
    assert sign(client, "compliance3", cid, "medical").status_code == 200
    revoked = db.scalar(
        select(MlrQualification).where(
            MlrQualification.user_id == uid(db, "compliance3"),
            MlrQualification.discipline == "legal",
        )
    )
    assert revoked.revoked_at is not None  # kept as history
    actions = {
        a.action
        for a in db.scalars(
            select(AuditLog).where(AuditLog.entity_id == str(uid(db, "compliance3")))
        )
    }
    assert "mlr_qualification_revoked" in actions
    # Restore for the other tests.
    client.put(
        f"/api/admin/users/{uid(db, 'compliance3')}/mlr-qualifications",
        json={"disciplines": ["medical", "legal", "regulatory"]},
        headers=auth(client, "admin"),
    )


def test_only_an_administrator_manages_qualifications_and_only_for_reviewers(env):
    client, db = env
    target = uid(db, "compliance2")
    by_reviewer = client.put(
        f"/api/admin/users/{target}/mlr-qualifications",
        json={"disciplines": ["medical"]},
        headers=auth(client, "compliance1"),
    )
    assert by_reviewer.status_code == 403
    rep = db.scalar(select(User.id).where(User.username == "rep01"))
    not_reviewer = client.put(
        f"/api/admin/users/{rep}/mlr-qualifications",
        json={"disciplines": ["legal"]},
        headers=auth(client, "admin"),
    )
    assert not_reviewer.status_code == 409 and code(not_reviewer) == "not_a_reviewer"
    unknown = client.put(
        f"/api/admin/users/{target}/mlr-qualifications",
        json={"disciplines": ["clinical"]},
        headers=auth(client, "admin"),
    )
    assert unknown.status_code == 422
    # The role never changes; the administrator never gains approval.
    assert db.get(User, target).role == "compliance"
    admin = client.get("/api/admin/users/" + str(target), headers=auth(client, "admin")).json()
    assert admin["mlr_disciplines"] == ["medical", "legal", "regulatory"]
    by_admin = client.post(
        f"/api/content/{proposal(client)}/review",
        json={"decision": "sign_off", "discipline": "medical", "medical": OK},
        headers=auth(client, "admin"),
    )
    assert by_admin.status_code == 403
