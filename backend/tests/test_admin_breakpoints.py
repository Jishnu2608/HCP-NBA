"""Admin journey audit fixes (2026-10-30, docs/Reports/ADMIN_JOURNEY_BREAKPOINTS.md).

ADM-01: dashboard adherence comes from finished engine cycles, never from a partial same-day
refresh. ADM-03: the bulk-send preview shows exactly what the job would send, and writes nothing.
ADM-05: re-reading a profile within minutes is one audited view, not one per refetch.
(ADM-02 is in test_erasure.py; the ADM-03 and ADM-04 confirmations in Admin.test.tsx.)

Every state-changing step runs on this module's own throwaway database."""

from datetime import date, timedelta

import pytest
from conftest import ApiClient, auth, engine_job, new_session
from sqlalchemy import func, select

from app import cycle, pipeline
from app.analytics.queries import adherence_summary
from app.api import people
from app.core import clock
from app.core.db import get_db
from app.datagen.generate import GenConfig, generate
from app.main import app
from app.models import AdherenceSnapshot, AuditLog, Nba, PatientTherapy
from app.models.enums import NbaStatus, ReviewStatus

CYCLE_DAY = date(2026, 10, 17)
LATER_DAY = date(2026, 10, 30)


@pytest.fixture(scope="module")
def env():
    db = new_session()
    generate(db, GenConfig(seed=47, n_patients=60, n_hcps=12, n_reps=2, n_care_managers=1))
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    yield ApiClient(app), db
    app.dependency_overrides.clear()
    db.close()


# --- ADM-01 ------------------------------------------------------------------------------------


def test_before_any_cycle_there_is_no_current_adherence(env):
    _, db = env
    summary = adherence_summary(db)
    assert summary["cycle_date"] is None and summary["current"] == []


def test_dashboard_adherence_ignores_a_partial_same_day_refresh(env):
    client, db = env
    with clock.override(CYCLE_DAY):
        cycle.run(db)
        db.commit()
    full = db.scalar(
        select(func.count())
        .select_from(AdherenceSnapshot)
        .where(AdherenceSnapshot.as_of_date == CYCLE_DAY)
    )
    assert full > 10
    # A later day without a cycle: one patient's refill refreshes only that patient's figures.
    pid = db.scalar(
        select(PatientTherapy.patient_id).where(
            PatientTherapy.review_status == ReviewStatus.CONFIRMED,
            PatientTherapy.days_supply.is_not(None),
        )
    )
    with clock.override(LATER_DAY):
        pipeline.refresh_patient(db, pid)
        db.commit()
        partial = db.scalar(
            select(func.count())
            .select_from(AdherenceSnapshot)
            .where(AdherenceSnapshot.as_of_date == LATER_DAY)
        )
        assert 0 < partial < full  # the situation the dashboard used to read as "everyone"
        summary = adherence_summary(db)
        api = client.get("/api/analytics/overview", headers=auth(client, "admin")).json()
    assert summary["cycle_date"] == CYCLE_DAY
    everyone = next(c for c in summary["current"] if c["measure"] == "all")
    assert everyone["as_of_date"] == CYCLE_DAY and everyone["therapies"] == full
    # The partial day is in neither the current figures nor the trend.
    assert all(t["as_of_date"] != LATER_DAY for t in summary["trend"])
    assert api["adherence"]["cycle_date"] == CYCLE_DAY.isoformat()
    api_all = next(c for c in api["adherence"]["current"] if c["measure"] == "all")
    assert api_all["therapies"] == full


# --- ADM-03 ------------------------------------------------------------------------------------


def test_bulk_send_preview_counts_what_the_job_sends_and_writes_nothing(env):
    client, db = env
    admin = auth(client, "admin")
    ready = db.scalar(
        select(func.count()).select_from(Nba).where(Nba.status == NbaStatus.READY_FOR_REVIEW)
    )
    preview = client.get("/api/admin/bulk-send/preview?limit=5", headers=admin)
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body["limit"] == 5 and 0 < body["count"] <= 5
    assert body["patients"] + body["hcps"] == body["count"]
    # Reading the preview changed nothing.
    assert ready == db.scalar(
        select(func.count()).select_from(Nba).where(Nba.status == NbaStatus.READY_FOR_REVIEW)
    )
    for who in ("rep01", "cm01", "hcp0001"):
        assert (
            client.get("/api/admin/bulk-send/preview", headers=auth(client, who)).status_code == 403
        )
    assert client.get("/api/admin/bulk-send/preview?limit=0", headers=admin).status_code == 422
    # The job takes exactly the recommendations the preview counted.
    with clock.override(CYCLE_DAY):
        job = engine_job(env, client.post("/api/admin/bulk-send", json={"limit": 5}, headers=admin))
    assert job["result"]["considered"] == body["count"]


# --- ADM-05 ------------------------------------------------------------------------------------


def _views(db, entity_type, entity_id, actor) -> int:
    return db.scalar(
        select(func.count())
        .select_from(AuditLog)
        .where(
            AuditLog.action == "profile_viewed",
            AuditLog.entity_type == entity_type,
            AuditLog.entity_id == entity_id,
            AuditLog.actor == actor,
        )
    )


def test_refetching_a_profile_is_one_audited_view(env, monkeypatch):
    client, db = env
    admin = auth(client, "admin")
    hcp_id = "HCP_0001"
    before = _views(db, "hcp", hcp_id, "admin")
    for _ in range(4):  # the page refetching on focus, after an action, on reconnect
        assert client.get(f"/api/hcps/{hcp_id}", headers=admin).status_code == 200
    assert _views(db, "hcp", hcp_id, "admin") == before + 1
    # Another account reading the same profile is its own access.
    rep = auth(client, "rep01")
    rep_hcp = client.get("/api/hcps?limit=1", headers=rep).json()
    rep_id = (rep_hcp.get("items") or rep_hcp)[0]["hcp_id"]
    client.get(f"/api/hcps/{rep_id}", headers=rep)
    client.get(f"/api/hcps/{rep_id}", headers=rep)
    assert _views(db, "hcp", rep_id, "rep01") == 1
    # A view after the window is a new access, recorded again.
    later = people.utcnow() + people.VIEW_WINDOW + timedelta(minutes=1)
    monkeypatch.setattr(people, "utcnow", lambda: later)
    from app.audit import log as audit_log

    monkeypatch.setattr(audit_log, "utcnow", lambda: later, raising=False)
    client.get(f"/api/hcps/{hcp_id}", headers=admin)
    assert _views(db, "hcp", hcp_id, "admin") == before + 2


def test_patient_profile_views_are_deduplicated_too(env):
    client, db = env
    cm = auth(client, "cm01")
    listing = client.get("/api/patients?limit=1", headers=cm).json()
    pid = (listing.get("items") or listing)[0]["patient_id"]
    before = _views(db, "patient", pid, "cm01")
    for _ in range(3):
        assert client.get(f"/api/patients/{pid}", headers=cm).status_code == 200
    assert _views(db, "patient", pid, "cm01") == before + 1
