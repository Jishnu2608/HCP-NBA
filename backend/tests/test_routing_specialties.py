"""Country-aware HCP routing, the specialty catalogue and HCP practice locations (product
enhancements F1 and F5, 2026-11-07).

- A patient is offered only HCPs in their own country, or HCPs who explicitly serve that country
  remotely; a missing practice location never matches; assignment enforces the same rule.
- An administrator manages the specialty catalogue (add, relabel, deactivate; never delete);
  deactivated specialties keep their labels in history and cannot be chosen again.
- An HCP records their practice location and remote-care countries; an administrator verifies.
- A demo rebuild keeps the catalogue and reviewers' MLR qualifications.
"""

import pytest
from conftest import ApiClient, auth, new_session
from sqlalchemy import select

from app import cycle
from app.auth.errors import AuthError
from app.clinical import care, hcps, specialties, vocabulary
from app.core.db import get_db
from app.datagen.generate import GenConfig, generate
from app.main import app
from app.models import AuditLog, Hcp, Patient, Specialty, User


@pytest.fixture(scope="module")
def env():
    db = new_session()
    generate(db, GenConfig(seed=31, n_patients=80, n_hcps=60, n_reps=2, n_care_managers=2))
    cycle.run(db)
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    yield ApiClient(app), db
    app.dependency_overrides.clear()
    db.close()


def test_country_match_rules():
    us = Hcp(hcp_id="X1", first_name="A", last_name="B", country="US", origin="synthetic")
    remote = Hcp(hcp_id="X2", first_name="A", last_name="B", country="US", origin="synthetic",
                 remote_care=True, remote_countries=["GB"])  # fmt: skip
    missing = Hcp(hcp_id="X3", first_name="A", last_name="B", country=None, origin="invited")
    assert care.country_match(us, "US") == (True, "same_country")
    assert care.country_match(us, "GB") == (False, "country_not_supported")
    assert care.country_match(remote, "GB") == (True, "remote")
    assert care.country_match(remote, "IN") == (False, "country_not_supported")
    assert care.country_match(missing, "GB") == (False, "missing_location")
    assert care.country_match(us, None) == (False, "patient_country_missing")


def test_a_uk_patient_is_never_offered_a_us_hcp_who_does_not_serve_the_uk(env):
    _, db = env
    patient = db.scalar(select(Patient).order_by(Patient.patient_id))
    patient.country, patient.state = "GB", None
    db.flush()
    found = care.hcp_options(db, patient, None, limit=200)
    offered = [db.get(Hcp, i["hcp_id"]) for i in found["items"]]
    assert offered, "the synthetic world has UK and remote-care HCPs"
    for h, item in zip(offered, found["items"], strict=True):
        if h.country == "GB":
            assert item["match"] == "same_country"
        else:
            assert h.remote_care and "GB" in h.remote_countries and item["match"] == "remote"
    reasons = {e["reason"] for e in found["excluded"]}
    assert "country_not_supported" in reasons
    # Same-country HCPs come before remote ones.
    matches = [i["match"] for i in found["items"]]
    assert matches == sorted(matches, key=lambda m: m != "same_country")
    # Assignment applies the same rule on the server.
    us = db.scalar(select(Hcp).where(Hcp.country == "US", Hcp.remote_care.is_(False)))
    patient.origin = "self_registered"
    cm = db.scalar(select(User).where(User.username == "cm01"))
    with pytest.raises(AuthError) as exc:
        care.assign_hcp(db, cm, patient, us.hcp_id)
    assert exc.value.code == "hcp_not_eligible"
    db.rollback()


def test_an_hcp_without_a_location_is_never_offered(env):
    _, db = env
    missing = db.scalar(select(Hcp).where(Hcp.country.is_(None)))
    assert missing is not None and missing.location_status == "missing"
    for country in ("US", "GB", "IN"):
        patient = db.scalar(select(Patient).order_by(Patient.patient_id))
        patient.country = country
        ids = {i["hcp_id"] for i in care.hcp_options(db, patient, None, limit=500)["items"]}
        assert missing.hcp_id not in ids
    db.rollback()


def test_the_administrator_manages_the_specialty_catalogue(env):
    client, db = env
    admin = auth(client, "admin")
    assert client.get("/api/admin/specialties", headers=auth(client, "cm01")).status_code == 403
    r = client.post("/api/admin/specialties",
                    json={"code": "Nephrology", "label": "Nephrology (kidney care)"},
                    headers=admin)  # fmt: skip
    assert r.status_code == 201, r.text
    assert any(o["code"] == "Nephrology" for o in client.get(
        "/api/care/specialties", headers=auth(client, "cm01")).json())  # fmt: skip
    dup = client.post("/api/admin/specialties", json={"code": "Nephrology", "label": "X Y"},
                      headers=admin)  # fmt: skip
    assert dup.status_code == 409
    listed = {s["code"]: s for s in client.get("/api/admin/specialties", headers=admin).json()}
    assert listed["Endocrinology"]["hcps"] > 0
    off = client.patch("/api/admin/specialties/Nephrology", json={"active": False},
                       headers=admin)  # fmt: skip
    assert off.status_code == 200
    # Deactivated: no longer offered or accepted, but the label stays for history.
    assert all(o["code"] != "Nephrology" for o in vocabulary.specialty_options())
    with pytest.raises(AuthError):
        hcps.validate_specialties(["Nephrology"])
    assert vocabulary.specialty_label("Nephrology") == "Nephrology (kidney care)"
    actions = {
        a.action for a in db.scalars(select(AuditLog).where(AuditLog.entity_type == "specialty"))
    }
    assert {"specialty_created", "specialty_deactivated"} <= actions


def test_an_hcp_records_their_location_and_the_administrator_verifies(env):
    client, db = env
    hcp_user = db.scalar(select(User).where(User.hcp_id.is_not(None), User.username == "hcp0001"))
    h = auth(client, "hcp0001")
    bad = client.put("/api/me/practice-location",
                     json={"country": "US", "region": "MA", "remote_care": True},
                     headers=h)  # fmt: skip
    assert bad.status_code == 422
    ok = client.put("/api/me/practice-location",
                    json={"organization": "Harbor Clinic", "city": "Boston", "country": "US",
                          "region": "MA", "remote_care": True, "remote_countries": ["GB"]},
                    headers=h)  # fmt: skip
    assert ok.status_code == 200 and ok.json()["location_status"] == "confirmed"
    assert ok.json()["remote_countries"] == ["GB"]
    verified = client.post(f"/api/admin/users/{hcp_user.id}/hcp-location/verify",
                           headers=auth(client, "admin"))  # fmt: skip
    assert verified.status_code == 200
    assert verified.json()["practice"]["location_status"] == "verified"


def test_a_specialty_decision_is_emailed_to_the_hcp(env, monkeypatch):
    _, db = env
    sent = []

    class Mailer:
        def deliver(self, message):
            sent.append(message)

    monkeypatch.setattr("app.mail.transport.get_mailer", lambda *a, **k: Mailer())
    user = db.scalar(select(User).where(User.username == "hcp0001"))
    admin = db.scalar(select(User).where(User.username == "admin"))
    request = hcps.submit_request(db, user, "add", ["Internal Medicine"], "Added general medicine")
    hcps.decide(db, admin, request.id, False, "Please send your certificate.")
    assert sent and "not approved" in sent[0]["Subject"]
    db.rollback()


def test_a_demo_rebuild_keeps_the_catalogue(env):
    _, db = env
    db.add(Specialty(code="Geriatrics", label="Geriatrics"))
    db.commit()
    generate(db, GenConfig(seed=31, n_patients=80, n_hcps=60, n_reps=2, n_care_managers=2))
    assert db.get(Specialty, "Geriatrics") is not None
    assert db.get(Specialty, "Endocrinology") is not None
    assert specialties.catalogue(db)
