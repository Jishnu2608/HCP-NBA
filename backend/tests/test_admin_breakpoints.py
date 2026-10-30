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


# --- ADM-08 ------------------------------------------------------------------------------------


def test_a_fraction_setting_out_of_range_is_told_the_same_bounds_either_side():
    from app.core.engine_config import validate_value

    for bad in (-1, -0.01, 1.01, 7):
        assert validate_value("pdc_threshold", bad) == "pdc_threshold must be between 0 and 1."
    assert validate_value("hcp_tiers", {"high": -0.2, "medium": 0.5}) == (
        "hcp_tiers.high must be between 0 and 1."
    )
    assert validate_value("pdc_threshold", 0) is None and validate_value("pdc_threshold", 1) is None
    # Whole-number settings keep their own bounds.
    assert "between 0 and 100000" in validate_value("pdc_window_days", -1)


# --- ADM-09 ------------------------------------------------------------------------------------


def test_a_finished_bulk_send_shows_its_outcome_as_progress(env):
    client, db = env
    from app.models import Job

    with clock.override(CYCLE_DAY):
        job = engine_job(
            env,
            client.post("/api/admin/bulk-send", json={"limit": 3}, headers=auth(client, "admin")),
        )
    result = job["result"]
    expected = f"Sent {result['sent']} of {result['considered']}"
    if result["blocked_at_send"]:
        expected += f"; {result['blocked_at_send']} blocked at send"
    assert db.get(Job, job["id"]).progress == expected


# --- ADM-10 ------------------------------------------------------------------------------------


def test_every_engine_setting_has_help_on_the_engine_page():
    """The Engine page explains each setting; a setting added later without help fails here."""
    from pathlib import Path

    from app.core.engine_config import DEFAULTS

    page = (Path(__file__).resolve().parents[2] / "frontend/src/pages/Admin.tsx").read_text("utf-8")
    help_block = page[
        page.index("const CONFIG_HELP") : page.index("};", page.index("const CONFIG_HELP"))
    ]
    missing = [key for key in DEFAULTS if f"  {key}:" not in help_block]
    assert not missing, missing


# --- ADM-11 ------------------------------------------------------------------------------------


def test_recommendations_generated_now_use_the_ui_date_format(env):
    """The day-month dates the audit saw were text stored by cycles that ran before the
    `day_label` change (2026-10-30); a cycle today writes "Apr 26, 2028" style dates."""
    import re

    _, db = env
    old = re.compile(
        r"\b\d{1,2} (Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\b"
        r"|\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) 0\d\b"
    )
    rows = db.scalars(select(Nba)).all()
    assert rows, "the module's cycle generated recommendations"
    offenders = [n.id for n in rows if old.search(f"{n.rationale} {n.rationale_summary or ''}")]
    assert not offenders, offenders[:5]
    assert any(re.search(r"\b[A-Z][a-z]{2} \d{1,2}(, \d{4})?\b", n.rationale) for n in rows)


# --- ADM-15 ------------------------------------------------------------------------------------


def _listed(body):
    return body.get("items", body) if isinstance(body, dict) else body


def test_search_text_is_matched_literally(env):
    from app.core.search import contains_pattern

    assert contains_pattern(r"50%_a\b") == r"%50\%\_a\\b%"
    client, _ = env
    admin, cm = auth(client, "admin"), auth(client, "cm01")
    # "%" used to match every account; now only names or emails containing a percent sign.
    assert _listed(client.get("/api/admin/users?q=%25", headers=admin).json()) == []
    reps = _listed(client.get("/api/admin/users?q=rep0", headers=admin).json())
    assert {u["email"].split("@")[0] for u in reps} >= {"rep01", "rep02"}
    # An underscore is a character, not "any one character": "PAT_0" still finds patient ids,
    # "PAT%0" (which used to match the same rows) finds none.
    found = _listed(client.get("/api/patients?q=PAT_0", headers=cm).json())
    assert found and all("PAT_0" in p["patient_id"] for p in found)
    assert _listed(client.get("/api/patients?q=PAT%250", headers=cm).json()) == []
    assert _listed(client.get("/api/hcps?q=HCP_00", headers=admin).json())
    assert _listed(client.get("/api/hcps?q=HCP%2500", headers=admin).json()) == []


# --- ADM-14 ------------------------------------------------------------------------------------


def test_disabling_a_rep_names_uncovered_hcps_and_can_move_them(env):
    client, db = env
    from app.models import RepHcp, User

    admin = auth(client, "admin")
    rep2 = db.scalar(select(User).where(User.username == "rep02"))
    rep1 = db.scalar(select(User).where(User.username == "rep01"))
    mine = set(db.scalars(select(RepHcp.hcp_id).where(RepHcp.rep_user_id == rep2.id)))
    shared = set(db.scalars(select(RepHcp.hcp_id).where(RepHcp.rep_user_id != rep2.id)))
    alone = sorted(mine - shared)
    assert alone, "rep02 has HCPs no other representative covers"
    impact = client.get(f"/api/admin/users/{rep2.id}/impact", headers=admin).json()
    assert [h["hcp_id"] for h in impact["hcps_without_rep"]] == alone
    assert rep1.id in {r["id"] for r in impact["reps_available"]}
    assert rep2.id not in {r["id"] for r in impact["reps_available"]}
    # Only another active representative can take them.
    cm = db.scalar(select(User).where(User.username == "cm01"))
    for target in (rep2.id, cm.id, 999999):
        bad = client.patch(
            f"/api/admin/users/{rep2.id}/status",
            json={"status": "disabled", "reassign_hcps_to": target},
            headers=admin,
        )
        assert bad.status_code == 422, target
        assert bad.json()["detail"]["code"] == "invalid_reassignment"
    assert (
        client.patch(
            f"/api/admin/users/{rep1.id}/status",
            json={"status": "active", "reassign_hcps_to": rep2.id},
            headers=admin,
        ).status_code
        == 422
    )
    db.expire_all()
    assert db.get(User, rep2.id).status == "active"
    done = client.patch(
        f"/api/admin/users/{rep2.id}/status",
        json={"status": "disabled", "reassign_hcps_to": rep1.id},
        headers=admin,
    )
    assert done.status_code == 200, done.text
    assert done.json()["hcps_reassigned"] == len(alone)
    db.expire_all()
    taken = set(db.scalars(select(RepHcp.hcp_id).where(RepHcp.rep_user_id == rep1.id)))
    assert set(alone) <= taken
    entry = db.scalar(
        select(AuditLog)
        .where(AuditLog.action == "account_status_changed", AuditLog.entity_id == str(rep2.id))
        .order_by(AuditLog.id.desc())
    )
    assert entry.detail["hcps_reassigned"] == len(alone)
    assert entry.detail["hcps_reassigned_to"] == rep1.id
    # Disabling without a choice still works and moves nothing.
    assert (
        client.patch(
            f"/api/admin/users/{rep2.id}/status", json={"status": "active"}, headers=admin
        ).status_code
        == 200
    )


def test_a_finished_cycle_shows_its_outcome_as_progress(env):
    """Like ADM-09 for bulk send: the last progress line is the outcome, not "Publishing
    summaries"."""
    client, db = env
    from app.models import Job

    with clock.override(CYCLE_DAY):
        job = engine_job(
            env, client.post("/api/admin/cycle", json={}, headers=auth(client, "admin"))
        )
    assert db.get(Job, job["id"]).progress == f"Cycle {job['result']['cycle_id']} finished"
