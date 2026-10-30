"""Correcting recorded conditions and medications (owner decision 2026-10-31).

A care manager corrects a confirmed medication's details (dose, schedule, supply, dates) and the
wording of an "Other" condition in place; the medicine itself and a condition's type are not
changed here. A patient corrects or withdraws an entry of their own until the care team reviews
it. Every change is audited with the fields that changed, never the free text itself."""

from datetime import timedelta

import pytest
from conftest import ApiClient, as_user, auth, new_session
from sqlalchemy import select
from test_hcp_journey import cm_headers, join

from app import cycle
from app.core import clock
from app.core.db import get_db
from app.datagen.generate import GenConfig, generate
from app.main import app
from app.models import AuditLog, CareRequest, PatientCondition, PatientTherapy


@pytest.fixture(scope="module")
def env():
    db = new_session()
    generate(db, GenConfig(seed=67, n_patients=60, n_hcps=12, n_reps=2, n_care_managers=1))
    cycle.run(db)
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    yield ApiClient(app), db
    app.dependency_overrides.clear()
    db.close()


# A supply collected 75 days ago: 30 days of it are long used up, 90 days are not.
REFILLED = clock.today() - timedelta(days=75)


def code(r) -> str:
    return r.json()["detail"]["code"]


def _report(client, me, *, drug="metformin"):
    medication = {
        "name": drug, "dose_instructions": "500 mg with dinner", "schedule": "once daily",
        "start_date": "2026-01-10", "end_date": None, "ongoing": True, "last_refill_date": None,
    }  # fmt: skip
    assert client.post("/api/me/medications", json=medication, headers=me).status_code == 201
    other = {"condition": "other", "other_text": "Asthma"}
    assert client.post("/api/me/conditions", json=other, headers=me).status_code == 201
    return medication


def _entries(db, pid):
    therapy = db.scalar(select(PatientTherapy).where(PatientTherapy.patient_id == pid))
    condition = db.scalar(select(PatientCondition).where(PatientCondition.patient_id == pid))
    return therapy, condition


# --- The patient, before the care team reviews ---------------------------------------------


def test_a_patient_corrects_and_withdraws_their_own_unreviewed_entries(env):
    client, db = env
    s = join(client, "fix.my.entries@example.org")
    me, pid = as_user(s), s["user"]["patient_id"]
    medication = _report(client, me)
    therapy, condition = _entries(db, pid)

    fixed = client.patch(
        f"/api/me/medications/{therapy.id}",
        json={**medication, "dose_instructions": "850 mg with dinner"},
        headers=me,
    )
    assert fixed.status_code == 200, fixed.text
    db.expire_all()
    assert therapy.dose_instructions == "850 mg with dinner"
    assert (
        client.patch(
            f"/api/me/conditions/{condition.id}",
            json={"condition": "other", "other_text": "Mild asthma"},
            headers=me,
        ).status_code
        == 200
    )
    db.expire_all()
    assert condition.other_text == "Mild asthma"

    # Withdrawing closes the review request the report opened.
    assert client.post(f"/api/me/medications/{therapy.id}/withdraw", headers=me).status_code == 200
    db.expire_all()
    assert therapy.review_status == "withdrawn"
    review = db.scalar(select(CareRequest).where(CareRequest.therapy_id == therapy.id))
    assert review.status == "closed" and review.resolution == "Withdrawn by the patient."
    # A withdrawn entry is no longer the patient's to change.
    again = client.patch(f"/api/me/medications/{therapy.id}", json=medication, headers=me)
    assert again.status_code == 409 and code(again) == "already_reviewed"
    # The same medicine can be reported again: a withdrawn entry is not a duplicate.
    assert client.post("/api/me/medications", json=medication, headers=me).status_code == 201
    audit = [
        a.action
        for a in db.scalars(select(AuditLog).where(AuditLog.entity_id == pid))
        if a.action.endswith(("_corrected", "_withdrawn"))
    ]
    assert sorted(audit) == ["condition_corrected", "medication_corrected", "medication_withdrawn"]


def test_reviewed_or_someone_elses_entries_cannot_be_changed_by_a_patient(env):
    client, db = env
    s = join(client, "reviewed.entries@example.org")
    me, pid = as_user(s), s["user"]["patient_id"]
    medication = _report(client, me)
    therapy, condition = _entries(db, pid)
    cm = cm_headers(client, db, pid)
    confirmed = client.post(
        f"/api/care/medications/{therapy.id}/confirm", json={"days_supply": 30}, headers=cm
    )
    assert confirmed.status_code == 200, confirmed.text
    late = client.patch(f"/api/me/medications/{therapy.id}", json=medication, headers=me)
    assert late.status_code == 409 and code(late) == "already_reviewed"
    assert client.post(f"/api/me/medications/{therapy.id}/withdraw", headers=me).status_code == 409
    # Another patient's entry does not exist for them.
    other = as_user(join(client, "nosy.patient@example.org"))
    assert (
        client.patch(
            f"/api/me/conditions/{condition.id}", json={"condition": "hypertension"}, headers=other
        ).status_code
        == 404
    )
    assert (
        client.post(f"/api/me/conditions/{condition.id}/withdraw", headers=other).status_code == 404
    )


# --- The care manager ---------------------------------------------------------------------------


def test_a_care_manager_corrects_a_confirmed_medication_and_adherence_follows(env):
    client, db = env
    s = join(client, "cm.corrects@example.org")
    me, pid = as_user(s), s["user"]["patient_id"]
    _report(client, me)
    therapy, _ = _entries(db, pid)
    cm = cm_headers(client, db, pid)
    body = {
        "dose_instructions": "1000 mg with dinner", "schedule": "once daily", "days_supply": 30,
        "start_date": "2026-01-10", "end_date": None, "ongoing": True,
    }  # fmt: skip
    # Only a confirmed medication: a reported one is confirmed or dismissed first.
    early = client.patch(f"/api/care/medications/{therapy.id}", json=body, headers=cm)
    assert early.status_code == 409 and code(early) == "not_editable"
    client.post(
        f"/api/care/medications/{therapy.id}/confirm",
        json={"days_supply": 30, "last_refill_date": REFILLED.isoformat()},
        headers=cm,
    )
    edited = client.patch(f"/api/care/medications/{therapy.id}", json=body, headers=cm)
    assert edited.status_code == 200, edited.text
    medication = next(m for m in edited.json()["medications"] if m["therapy_id"] == therapy.id)
    assert medication["dose_instructions"] == "1000 mg with dinner"
    covered_30 = medication["pdc"]

    edited = client.patch(
        f"/api/care/medications/{therapy.id}", json={**body, "days_supply": 90}, headers=cm
    )
    assert edited.status_code == 200, edited.text
    medication = next(m for m in edited.json()["medications"] if m["therapy_id"] == therapy.id)
    assert medication["days_supply"] == 90
    # One fill of 90 days covers more of the window than one of 30: recalculated at once.
    assert medication["pdc"] > covered_30
    rows = db.scalars(
        select(AuditLog).where(AuditLog.entity_id == pid, AuditLog.action == "medication_edited")
    ).all()
    assert [r.detail["fields"] for r in rows] == [["dose_instructions"], ["days_supply"]]
    assert all("1000 mg" not in str(r.detail) for r in rows)  # free text is never audited

    # Dates must still fit the recorded refills; supply must be a supported size.
    bad_start = client.patch(
        f"/api/care/medications/{therapy.id}",
        json={**body, "start_date": (REFILLED + timedelta(days=5)).isoformat()},
        headers=cm,
    )
    assert bad_start.status_code == 422 and code(bad_start) == "start_after_refill"
    bad_supply = client.patch(
        f"/api/care/medications/{therapy.id}", json={**body, "days_supply": 45}, headers=cm
    )
    assert bad_supply.status_code == 422
    # The medicine itself is not part of a correction.
    renamed = client.patch(
        f"/api/care/medications/{therapy.id}", json={**body, "name": "insulin"}, headers=cm
    )
    assert renamed.status_code == 422
    # Nobody without care-management permission corrects anything.
    for who in ("rep01", "hcp0001"):
        assert (
            client.patch(
                f"/api/care/medications/{therapy.id}", json=body, headers=auth(client, who)
            ).status_code
            == 403
        )


def test_a_care_manager_corrects_only_the_wording_of_an_other_condition(env):
    client, db = env
    s = join(client, "cm.wording@example.org")
    me, pid = as_user(s), s["user"]["patient_id"]
    _report(client, me)
    client.post("/api/me/conditions", json={"condition": "hypertension"}, headers=me)
    client.post(
        "/api/me/conditions", json={"condition": "other", "other_text": "Eczema"}, headers=me
    )
    conditions = {
        c.condition + (c.other_text or ""): c
        for c in db.scalars(select(PatientCondition).where(PatientCondition.patient_id == pid))
    }
    cm = cm_headers(client, db, pid)
    asthma, bp = conditions["otherAsthma"], conditions["hypertension"]
    ok = client.patch(
        f"/api/care/conditions/{asthma.id}", json={"other_text": "Asthma (mild)"}, headers=cm
    )
    assert ok.status_code == 200, ok.text
    db.expire_all()
    assert asthma.other_text == "Asthma (mild)" and asthma.condition == "other"
    # A listed condition's type is not reworded: resolve it and record the right one.
    typed = client.patch(
        f"/api/care/conditions/{bp.id}", json={"other_text": "Diabetes"}, headers=cm
    )
    assert typed.status_code == 409 and code(typed) == "not_editable"
    # Two "Other" conditions cannot end up with the same name.
    clash = client.patch(
        f"/api/care/conditions/{asthma.id}", json={"other_text": "eczema"}, headers=cm
    )
    assert clash.status_code == 409 and code(clash) == "duplicate_condition"
    edited = db.scalar(
        select(AuditLog).where(AuditLog.entity_id == pid, AuditLog.action == "condition_edited")
    )
    assert edited is not None and "Asthma" not in str(edited.detail)
