"""MLR approval validity precedence, care-manager patient-content proposals and the
behaviour-based HCP score (product enhancements F6 and F4, 2026-11-07).

- An approval lasts the content's own validity, else its product's, else the global default;
  the applied days and their source are recorded on the approval and in the audit.
- A care manager proposes patient education or care support only (no product, no specialty,
  never promotional); MLR signs it off as any other material; authors never sign their own.
- The HCP score comes from recorded responses (weights, decay, deduplication), with an
  explained basis; too little evidence gives no score.
"""

from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest
from conftest import ApiClient, approve_by_signoffs, auth, new_session
from sqlalchemy import select

from app import cycle
from app.commercial import engagement_score
from app.core.db import get_db
from app.datagen.generate import GenConfig, generate
from app.main import app
from app.models import AuditLog, Content, Hcp, Product, User
from app.models.enums import Outcome

CONTEXT = {
    "purpose": "Synthetic test: patient education.",
    "intended_audience": "Adults starting a statin",
    "estimated_reach": 30,
    "indication": "Adults with high cholesterol",
    "safety_info": "No product claim; ask the care team about side effects.",
}


@pytest.fixture(scope="module")
def env():
    db = new_session()
    generate(db, GenConfig(seed=41, n_patients=40, n_hcps=16, n_reps=2, n_care_managers=1))
    cycle.run(db)
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    yield ApiClient(app), db
    app.dependency_overrides.clear()
    db.close()


def patient_material(**over) -> dict:
    return {
        "audience": "PATIENT", "title": "Taking your statin", "action_type": "education",
        "channels": ["portal", "sms"], "measure": "cholesterol",
        "body": "Take it at the same time each day. Ask your care team about side effects.",
        "claims": [{"text": "A routine helps", "reference": "Synthetic study S-9"}],
        "jurisdictions": ["US"], **CONTEXT, **over,
    }  # fmt: skip


def hcp_material(**over) -> dict:
    return {
        "title": "Adherence questions", "action_type": "hcp_education",
        "channels": ["portal"], "measure": "diabetes", "jurisdictions": ["US"],
        "body": "Three short questions that help patients talk about barriers.",
        "claims": [{"text": "Asking helps", "reference": "Synthetic study S-1"}],
        "target_all_specialties": True, **CONTEXT, **over,
    }  # fmt: skip


def submitted(client, who, body) -> str:
    h = auth(client, who)
    r = client.post("/api/content", json=body, headers=h)
    assert r.status_code == 201, r.text
    cid = r.json()["content_id"]
    s = client.post(f"/api/content/{cid}/submit", headers=h)
    assert s.status_code == 200, s.text
    return cid


# --- F6b: care-manager patient content -------------------------------------------------------


def test_a_care_manager_proposes_patient_education_through_mlr(env):
    client, db = env
    cid = submitted(client, "cm01", patient_material())
    c = db.get(Content, cid)
    assert c.audience == "PATIENT" and c.classification == "educational" and c.specialty is None
    # The author never signs their own material, whatever their permissions.
    assert approve_by_signoffs(client, cid).status_code == 200
    db.refresh(c)
    assert c.mlr_status == "approved"


def test_patient_material_is_never_promotional(env):
    client, _ = env
    h = auth(client, "cm01")
    for over in (
        {"classification": "promotional"},
        {"product_id": "PRD001"},
        {"product": "Any product"},
        {"specialty": "Endocrinology"},
        {"action_type": "share_study"},
        {"channels": ["rep_visit"]},
    ):
        r = client.post("/api/content", json=patient_material(**over), headers=h)
        assert r.status_code == 422, (over, r.text)


def test_audience_follows_the_permission(env):
    client, _ = env
    # A care manager cannot propose HCP material; a representative cannot propose patient
    # material; an HCP or patient cannot propose at all.
    assert client.post("/api/content", json=hcp_material(),
                       headers=auth(client, "cm01")).status_code == 403  # fmt: skip
    assert client.post("/api/content", json=patient_material(),
                       headers=auth(client, "rep01")).status_code == 403  # fmt: skip
    assert client.post("/api/content", json=patient_material(),
                       headers=auth(client, "hcp0001")).status_code == 403  # fmt: skip


def test_another_care_manager_cannot_edit_the_draft(env):
    client, db = env
    r = client.post("/api/content", json=patient_material(), headers=auth(client, "cm01"))
    cid = r.json()["content_id"]
    other = client.patch(f"/api/content/{cid}", json=patient_material(title="Changed"),
                         headers=auth(client, "rep01"))  # fmt: skip
    assert other.status_code in (403, 404)
    mine = client.patch(f"/api/content/{cid}", json=patient_material(title="Changed"),
                        headers=auth(client, "cm01"))  # fmt: skip
    assert mine.status_code == 200 and db.get(Content, cid).title == "Changed"


# --- F6a: validity precedence -----------------------------------------------------------------


def _approve(client, db, cid) -> Content:
    assert approve_by_signoffs(client, cid).status_code == 200
    c = db.get(Content, cid)
    db.refresh(c)
    return c


def test_validity_precedence_content_then_product_then_default(env):
    client, db = env
    admin = auth(client, "admin")
    r = client.put("/api/admin/config/mlr_approval_valid_days", json={"value": 400},
                   headers=admin)  # fmt: skip
    assert r.status_code == 200, r.text
    bad = client.put("/api/admin/config/mlr_approval_valid_days", json={"value": 5},
                     headers=admin)  # fmt: skip
    assert bad.status_code == 422

    # Default.
    c = _approve(client, db, submitted(client, "cm01", patient_material(title="Default one")))
    assert c.approval_policy == {"days": 400, "source": "default"}
    assert (c.expiry_date - c.effective_date).days == 400

    # Product.
    product = db.scalar(select(Product).order_by(Product.product_id))
    compliance = auth(client, "compliance1")
    bad = client.put(f"/api/products/{product.product_id}/approval-validity", json={"days": 5},
                     headers=compliance)  # fmt: skip
    assert bad.status_code == 422
    ok = client.put(f"/api/products/{product.product_id}/approval-validity", json={"days": 200},
                    headers=compliance)  # fmt: skip
    assert ok.status_code == 200 and ok.json()["approval_valid_days"] == 200
    rep = client.put(f"/api/products/{product.product_id}/approval-validity",
                     json={"days": 200}, headers=auth(client, "rep01"))  # fmt: skip
    assert rep.status_code == 403
    db.refresh(product)
    cid = submitted(client, "rep01", hcp_material(
        title="Promotional one", classification="promotional", product_id=product.product_id,
        action_type="share_study"))  # fmt: skip
    c = _approve(client, db, cid)
    assert c.approval_policy == {"days": 200, "source": "product"}

    # Content override, set by MLR while pending; never by the author or an admin.
    cid = submitted(client, "rep01", hcp_material(
        title="Override one", classification="promotional", product_id=product.product_id,
        action_type="share_study"))  # fmt: skip
    for who in ("rep01", "admin"):
        r = client.put(f"/api/content/{cid}/approval-validity", json={"days": 90},
                       headers=auth(client, who))  # fmt: skip
        assert r.status_code == 403, who
    r = client.put(f"/api/content/{cid}/approval-validity", json={"days": 90},
                   headers=compliance)  # fmt: skip
    assert r.status_code == 200, r.text
    c = _approve(client, db, cid)
    assert c.approval_policy == {"days": 90, "source": "content"}
    assert (c.expiry_date - c.effective_date).days == 90
    # Decided: the validity no longer changes.
    late = client.put(f"/api/content/{cid}/approval-validity", json={"days": 120},
                      headers=compliance)  # fmt: skip
    assert late.status_code == 409
    audited = db.scalar(
        select(AuditLog).where(AuditLog.entity_id == cid, AuditLog.action == "content_approved")
    )
    assert audited is not None and audited.detail["approval_policy"]["source"] == "content"


def test_the_global_default_is_bounded():
    from app.core.engine_config import validate_value

    assert validate_value("mlr_approval_valid_days", 730) is None
    assert validate_value("mlr_approval_valid_days", 10) is not None
    assert validate_value("mlr_approval_valid_days", 5000) is not None


# --- F4: behaviour-based HCP score --------------------------------------------------------------


def touch(outcome, days_ago, as_of, channel="email", content="C1"):
    ts = datetime.combine(as_of - timedelta(days=days_ago), datetime.min.time())
    return SimpleNamespace(outcome=outcome, int_ts=ts, channel=channel, content_id=content)


def test_score_weights_decay_and_deduplication():
    as_of = date(2026, 6, 1)
    few = [touch(Outcome.OPENED, 1, as_of), touch(Outcome.CLICKED, 2, as_of)]
    value, basis = engagement_score.score(few, as_of)
    assert value is None and basis["category"] == "insufficient_evidence"

    good = [touch(Outcome.REPLIED, d, as_of, content=f"C{d}") for d in (1, 5, 9)]
    value, basis = engagement_score.score(good, as_of)
    assert basis["category"] == "emerging" and 0 < value <= 100
    # The same touch recorded twice counts once.
    assert engagement_score.score(good + good[:1], as_of)[0] == value
    # Older behaviour weighs less.
    old = [touch(Outcome.REPLIED, d + 180, as_of, content=f"C{d}") for d in (1, 5, 9)]
    assert engagement_score.score(old, as_of)[0] < value
    # Declines pull down; outside the window and pending touches are ignored.
    declined = good + [touch(Outcome.DECLINED, 1, as_of, content="D")]
    assert engagement_score.score(declined, as_of)[0] < value
    ignored = good + [touch(Outcome.COMPLETED, 400, as_of, content="X"),
                      touch(Outcome.PENDING, 1, as_of, content="Y")]  # fmt: skip
    assert engagement_score.score(ignored, as_of)[0] == value
    many = [touch(Outcome.OPENED, d, as_of, content=f"C{d}") for d in range(10)]
    assert engagement_score.score(many, as_of)[1]["category"] == "established"
    # Deterministic.
    assert engagement_score.score(many, as_of) == engagement_score.score(many, as_of)


def test_the_cycle_stores_the_score_and_its_basis(env):
    client, db = env
    scored = db.scalars(select(Hcp).where(Hcp.value_basis.is_not(None))).all()
    assert scored, "the cycle explains every HCP's score"
    for h in scored:
        assert h.value_basis["version"] == engagement_score.VERSION
        if h.value_basis["category"] == "insufficient_evidence":
            assert h.value_score is None
        else:
            assert 0 <= h.value_score <= 100
    rep = db.scalar(select(User).where(User.username == "rep01"))
    from app.core import rbac

    hcp_id = sorted(db.scalars(rbac.assigned_hcp_ids(rep)))[0]
    r = client.get(f"/api/hcps/{hcp_id}", headers=auth(client, "rep01"))
    assert r.status_code == 200 and r.json()["value_basis"]["version"] == "1"
