"""HCP read-only access to shared Health Plan readings (owner decision 2026-11-08).

Access needs the HCP on the patient's care team and two current per-HCP consents in the
existing consent records: medication-progress sharing and readings sharing. A connection or
progress sharing alone grants nothing; withdrawing either ends access at once; the HCP can
only read; nobody else gets this view; every view and consent change is audited."""

from pathlib import Path

import pytest
from conftest import ApiClient, as_user, auth, new_session, onboard
from sqlalchemy import select
from test_hcp_journey import patient_with_diabetes

from app import cycle
from app.core.db import get_db
from app.datagen.generate import GenConfig, generate
from app.main import app
from app.models import AuditLog, Consent, PatientHcp
from app.models.enums import ConsentPurpose

READINGS = ConsentPurpose.PROVIDER_SHARING_READINGS
BP = {"key": "blood_pressure", "targets": {"systolic": {"low": 90, "high": 130}}}
GLUCOSE = {"key": "blood_glucose"}


@pytest.fixture(scope="module")
def env():
    db = new_session()
    generate(db, GenConfig(seed=71, n_patients=60, n_hcps=24, n_reps=2, n_care_managers=2))
    cycle.run(db)
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    client = ApiClient(app)
    hcps = {}
    for key in ("a", "b"):
        s = onboard(client, f"readings.hcp.{key}@example.org", "hcp", name=f"Reader {key}")
        hcps[key] = {"h": as_user(s), "hcp_id": s["user"]["hcp_id"]}
    rep = as_user(onboard(client, "readings.rep@example.org", "medical_rep"))
    yield client, db, hcps, rep
    app.dependency_overrides.clear()
    db.close()


@pytest.fixture(scope="module")
def patient(env):
    client, db, hcps, _ = env
    p = patient_with_diabetes(client, db, "readings.patient@example.org")
    plan = {"measures": [BP, GLUCOSE], "checkin_quota": 1}
    r = client.put(f"/api/care/patients/{p['pid']}/plan", json=plan, headers=p["cm"])
    assert r.status_code == 200, r.text
    for measure, values in (
        ("blood_pressure", {"systolic": 128, "diastolic": 82}),
        ("blood_glucose", {"glucose": 110}),
    ):
        r = client.post("/api/me/readings", json={"measure": measure, "values": values},
                        headers=p["me"])  # fmt: skip
        assert r.status_code == 201, r.text
    # Connected with both HCPs (the patient asks, each HCP accepts).
    for key in ("a", "b"):
        hcp = hcps[key]
        r = client.post("/api/connections/requests", json={"hcp_id": hcp["hcp_id"]},
                        headers=p["me"])  # fmt: skip
        assert r.status_code == 201, r.text
        cid = next(
            i["id"] for i in r.json()["items"]
            if i["hcp"]["hcp_id"] == hcp["hcp_id"] and i["status"] == "pending"
        )  # fmt: skip
        ok = client.post(f"/api/connections/{cid}/respond", json={"response": "accept"},
                         headers=hcp["h"])  # fmt: skip
        assert ok.status_code == 200, ok.text
        assert db.get(PatientHcp, (p["pid"], hcp["hcp_id"])) is not None
    return p


def share(client, p, hcp, granted, scope="progress"):
    return client.put(f"/api/connections/sharing/{hcp['hcp_id']}",
                      json={"granted": granted, "scope": scope}, headers=p["me"])  # fmt: skip


def readings(client, hcp, pid):
    return client.get(f"/api/me/patients/{pid}/readings", headers=hcp["h"])


def listed(client, hcp) -> dict:
    return {r["patient_id"]: r for r in client.get("/api/me/patients", headers=hcp["h"]).json()}


def current(db, pid, hcp_id, purpose) -> bool:
    rows = db.scalars(
        select(Consent).where(Consent.patient_id == pid, Consent.hcp_id == hcp_id,
                              Consent.purpose == purpose, Consent.effective_to.is_(None))
    ).all()  # fmt: skip
    return any(r.granted for r in rows)


def audited(db, action, pid) -> list:
    return db.scalars(
        select(AuditLog).where(AuditLog.action == action, AuditLog.entity_id == pid)
    ).all()


def code(r) -> str:
    return r.json()["detail"]["code"]


def test_a_connection_alone_grants_no_readings(env, patient):
    client, _, hcps, _ = env
    assert readings(client, hcps["a"], patient["pid"]).status_code == 404
    assert patient["pid"] not in listed(client, hcps["a"])


def test_progress_sharing_alone_grants_no_readings(env, patient):
    client, _, hcps, _ = env
    assert share(client, patient, hcps["a"], True).status_code == 200
    row = listed(client, hcps["a"])[patient["pid"]]
    assert row["readings_shared"] is False
    assert readings(client, hcps["a"], patient["pid"]).status_code == 404


def test_readings_need_progress_sharing_with_the_same_hcp_first(env, patient):
    client, _, hcps, _ = env
    r = share(client, patient, hcps["b"], True, "readings")
    assert r.status_code == 409 and code(r) == "share_progress_first"


def test_explicit_readings_sharing_gives_a_read_only_view_of_readings_only(env, patient):
    client, db, hcps, _ = env
    r = share(client, patient, hcps["a"], True, "readings")
    assert r.status_code == 200, r.text
    item = next(i for i in r.json()["items"] if i["hcp"]["hcp_id"] == hcps["a"]["hcp_id"])
    assert item["sharing"] is True and item["sharing_readings"] is True
    assert current(db, patient["pid"], hcps["a"]["hcp_id"], READINGS)
    granted = audited(db, "consent_granted", patient["pid"])
    assert any(a.detail.get("purpose") == READINGS for a in granted)

    assert listed(client, hcps["a"])[patient["pid"]]["readings_shared"] is True
    view = readings(client, hcps["a"], patient["pid"])
    assert view.status_code == 200, view.text
    body = view.json()
    assert set(body) == {"patient_id", "name", "days", "measures"}
    by_key = {m["key"]: m for m in body["measures"]}
    assert set(by_key) == {"blood_pressure", "blood_glucose"}
    assert set(by_key["blood_pressure"]) == {"key", "label", "components", "readings"}  # no targets
    bp = by_key["blood_pressure"]["readings"][0]
    assert set(bp) == {"taken_at", "values", "unit", "entered_values", "entered_unit"}
    assert bp["values"] == {"systolic": 128, "diastolic": 82}
    seen = audited(db, "hcp_readings_viewed", patient["pid"])
    assert seen and seen[-1].detail["hcp"] == hcps["a"]["hcp_id"]
    assert seen[-1].detail["readings"] == 2


def test_the_hcp_cannot_create_edit_or_delete_readings(env, patient):
    client, _, hcps, _ = env
    url = f"/api/me/patients/{patient['pid']}/readings"
    for method in ("post", "put", "patch", "delete"):
        assert getattr(client, method)(url, headers=hcps["a"]["h"]).status_code == 405
    body = {"measure": "blood_glucose", "values": {"glucose": 90}}
    own = client.post("/api/me/readings", json=body, headers=hcps["a"]["h"])
    assert own.status_code == 403


def test_no_other_hcp_or_role_gets_the_readings(env, patient):
    client, _, hcps, rep = env
    # Another HCP on the care team, with progress sharing but no readings sharing.
    assert share(client, patient, hcps["b"], True).status_code == 200
    assert readings(client, hcps["b"], patient["pid"]).status_code == 404
    assert listed(client, hcps["b"])[patient["pid"]]["readings_shared"] is False
    for headers in (rep, patient["cm"], auth(client, "admin"), patient["me"]):
        r = client.get(f"/api/me/patients/{patient['pid']}/readings", headers=headers)
        assert r.status_code == 403, r.text
    assert readings(client, hcps["a"], "not-an-id").status_code == 422


def test_withdrawing_readings_sharing_blocks_access_the_same_day(env, patient):
    client, db, hcps, _ = env
    assert readings(client, hcps["a"], patient["pid"]).status_code == 200
    assert share(client, patient, hcps["a"], False, "readings").status_code == 200
    assert readings(client, hcps["a"], patient["pid"]).status_code == 404
    assert not current(db, patient["pid"], hcps["a"]["hcp_id"], READINGS)
    # Medication progress stays shared: the two choices are separate.
    assert listed(client, hcps["a"])[patient["pid"]]["readings_shared"] is False
    withdrawn = audited(db, "consent_withdrawn", patient["pid"])
    assert any(a.detail.get("purpose") == READINGS for a in withdrawn)


def test_withdrawing_progress_sharing_also_withdraws_readings(env, patient):
    client, db, hcps, _ = env
    assert share(client, patient, hcps["a"], True, "readings").status_code == 200
    assert readings(client, hcps["a"], patient["pid"]).status_code == 200
    assert share(client, patient, hcps["a"], False).status_code == 200
    assert readings(client, hcps["a"], patient["pid"]).status_code == 404
    assert not current(db, patient["pid"], hcps["a"]["hcp_id"], READINGS)
    # Granting progress again does not bring readings back by itself.
    assert share(client, patient, hcps["a"], True).status_code == 200
    assert readings(client, hcps["a"], patient["pid"]).status_code == 404


def test_stop_sharing_with_all_and_ending_the_connection_withdraw_readings(env, patient):
    client, db, hcps, _ = env
    assert share(client, patient, hcps["a"], True, "readings").status_code == 200
    stop = client.put("/api/me/consents/provider-sharing", json={"granted": False},
                      headers=patient["me"])  # fmt: skip
    assert stop.status_code == 200, stop.text
    assert readings(client, hcps["a"], patient["pid"]).status_code == 404
    assert not current(db, patient["pid"], hcps["a"]["hcp_id"], READINGS)

    assert share(client, patient, hcps["a"], True).status_code == 200
    assert share(client, patient, hcps["a"], True, "readings").status_code == 200
    mine = client.get("/api/connections/mine", headers=patient["me"]).json()
    a_id = hcps["a"]["hcp_id"]
    cid = next(
        i["id"] for i in mine["items"] if i["hcp"]["hcp_id"] == a_id and i["status"] == "accepted"
    )
    assert client.post(f"/api/connections/{cid}/end", headers=patient["me"]).status_code == 200
    assert readings(client, hcps["a"], patient["pid"]).status_code == 404
    assert not current(db, patient["pid"], hcps["a"]["hcp_id"], READINGS)


def test_readings_are_not_an_ai_source():
    """Health Plan readings stay an unsupported AI source with no reader, and no AI module
    reads readings or the readings consent: that would need its own authorisation."""
    from app.ai import sources
    from app.ai.sources.base import SourceStatus

    plans = sources.get_source("health_goal_plans")
    assert plans.status == SourceStatus.UNSUPPORTED and plans.read is None
    root = Path(__file__).resolve().parents[1] / "app" / "ai"
    code_text = "\n".join(p.read_text(encoding="utf-8") for p in root.rglob("*.py"))
    for needle in ("HealthReading", "import plan", "provider_sharing_readings",
                   "PROVIDER_SHARING_READINGS", "readings_shared", "shared_readings"):  # fmt: skip
        assert needle not in code_text, needle
