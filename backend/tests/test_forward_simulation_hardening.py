"""Forward simulation (F10), phase 6: cancellation, the runtime limit, failure handling, and
retention reminders. Every failure path leaves no partial results, frees the global lock and
restores the clock."""

import socket
import threading
from datetime import timedelta

import pytest
from conftest import ApiClient, auth, run_jobs, seeded_session
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from app import jobs, worker
from app.api.deps import get_db
from app.core import clock, simtime
from app.datagen.generate import GenConfig
from app.main import app
from app.models import (
    AuditLog,
    SimLatent,
    SimulationMetric,
    SimulationRun,
    SimulationScenario,
    SimulationSummary,
    User,
)
from app.models.tables import utcnow
from app.simulation import retention, runner, snapshot

WORLD = GenConfig(seed=47, n_patients=40, n_hcps=12, n_reps=2, n_care_managers=1)


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    db = seeded_session(tmp_path_factory.mktemp("models"), WORLD)
    app.dependency_overrides[get_db] = lambda: db
    yield ApiClient(app), db
    app.dependency_overrides.clear()
    db.close()


def _admin(db):
    return db.scalar(select(User).where(User.role == "admin"))


def _results(db, run_id) -> int:
    ids = list(db.scalars(select(SimulationScenario.id).where(SimulationScenario.run_id == run_id)))
    return sum(
        db.scalar(select(func.count()).select_from(m).where(m.scenario_id.in_(ids or [-1])))
        for m in (SimulationMetric, SimulationSummary)
    )


def _assert_clean(db, run_id, status):
    db.expire_all()
    run = db.get(SimulationRun, run_id)
    job = db.get(jobs.Job, run.job_id)
    assert run.status == status, (run.status, run.error)
    assert job.lock_key is None
    assert _results(db, run_id) == 0
    assert simtime.current() is None and clock.today() == utcnow().date()
    return run, job


# --- Cancellation ----------------------------------------------------------------------------


def test_cancelling_a_queued_projection_ends_it_and_frees_the_lock(env):
    client, db = env
    admin = auth(client, "admin")
    created = client.post("/api/simulations", json={}, headers=admin).json()
    assert (
        client.post(
            f"/api/simulations/{created['id']}/cancel", headers=auth(client, "cm01")
        ).status_code
        == 403
    )
    response = client.post(f"/api/simulations/{created['id']}/cancel", headers=admin)
    assert response.status_code == 200 and response.json()["status"] == "cancelled"
    run, job = _assert_clean(db, created["id"], "cancelled")
    assert job.status == jobs.FAILED and "Cancelled" in job.error
    assert client.post(f"/api/simulations/{created['id']}/cancel", headers=admin).status_code == 409
    assert db.scalar(
        select(AuditLog).where(
            AuditLog.action == "simulation_cancelled", AuditLog.entity_id == str(run.id)
        )
    )
    # Nothing is left queued: the worker runs nothing, and a new projection may be requested.
    assert run_jobs(db) == 0


def test_cancelling_a_running_projection_stops_before_the_next_day(env, monkeypatch):
    client, db = env
    run = runner.request(db, _admin(db), {})
    real = runner._day
    calls = {"n": 0}

    def day(sdb, *rest):
        calls["n"] += 1
        if calls["n"] == 3:
            # An administrator presses Cancel while day 3 is simulated: a web request, so
            # another thread (the projecting thread itself cannot reach the application DB).
            def press_cancel():
                other = sessionmaker(bind=db.get_bind())()
                other.get(SimulationRun, run.id).cancelled_at = utcnow()
                other.commit()
                other.close()

            t = threading.Thread(target=press_cancel)
            t.start()
            t.join()
        return real(sdb, *rest)

    monkeypatch.setattr(runner, "_day", day)
    assert run_jobs(db) == 1
    stopped, job = _assert_clean(db, run.id, "cancelled")
    assert calls["n"] == 3  # no further simulated day ran
    assert job.status == jobs.SUCCEEDED and job.result["status"] == "cancelled"
    assert "partial results removed" in stopped.progress


# --- Failures --------------------------------------------------------------------------------


def _fails(db, monkeypatch, target, attribute, replacement, expected):
    monkeypatch.setattr(target, attribute, replacement)
    run = runner.request(db, _admin(db), {})
    assert run_jobs(db) == 1
    failed, job = _assert_clean(db, run.id, "failed")
    assert job.status == jobs.FAILED and expected in failed.error, failed.error
    return failed


def test_the_runtime_limit_stops_a_long_projection(env, monkeypatch):
    _, db = env
    _fails(db, monkeypatch, runner, "MAX_RUNTIME_SECONDS", -1, "RunTimeout")


def test_a_snapshot_failure_fails_cleanly(env, monkeypatch):
    _, db = env

    def broken(_db):
        raise RuntimeError("snapshot copy failed")

    _fails(db, monkeypatch, snapshot, "build", broken, "RuntimeError")


def test_a_network_attempt_inside_a_projection_fails_the_run(env, monkeypatch):
    _, db = env

    def leaky(sdb, *rest):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.connect(("93.184.216.34", 443))

    _fails(db, monkeypatch, runner, "_day", leaky, "SandboxBreach")


def test_malformed_synthetic_data_fails_cleanly(env, monkeypatch):
    _, db = env
    real = snapshot.build

    def corrupt(app_db):
        snap = real(app_db)
        with snap.session() as s:
            for latent in s.scalars(select(SimLatent)):
                latent.traits = {"broken": True}
            s.commit()
        return snap

    _fails(db, monkeypatch, snapshot, "build", corrupt, "Error")
    # The application's own hidden traits were never touched.
    assert all("broken" not in (t or {}) for t in db.scalars(select(SimLatent.traits)))


def test_a_database_failure_while_storing_results_fails_cleanly(env, monkeypatch):
    _, db = env

    def failing_store(*_args):
        raise RuntimeError("database unavailable")

    _fails(db, monkeypatch, runner, "_store_seed", failing_store, "RuntimeError")


# --- Retention reminders ---------------------------------------------------------------------


def test_periods_due():
    now = utcnow()
    assert retention.periods_due(now - timedelta(days=89), now) == 0
    assert retention.periods_due(now - timedelta(days=90), now) == 1
    assert retention.periods_due(now - timedelta(days=119), now) == 1
    assert retention.periods_due(now - timedelta(days=120), now) == 2
    assert retention.periods_due(now - timedelta(days=300), now) == 8


def test_reminders_at_90_days_then_every_30_deduplicated_and_kept(env):
    client, db = env
    admin = auth(client, "admin")
    finished = [
        r
        for r in db.scalars(
            select(SimulationRun).where(SimulationRun.status.in_(retention.FINISHED))
        )
    ]
    assert len(finished) >= 2
    young, old = finished[0], finished[1]
    now = utcnow()
    young.created_at = now - timedelta(days=60)
    old.created_at = now - timedelta(days=91)
    for r in finished[2:]:
        r.created_at = now - timedelta(days=10)
    db.commit()
    factory = sessionmaker(bind=db.get_bind(), autoflush=False, expire_on_commit=False)
    worker._projection_retention(factory)
    db.expire_all()
    assert db.get(SimulationRun, old.id).retention_reminders == 1
    assert db.get(SimulationRun, young.id).retention_reminders == 0
    # Deduplicated: the worker polls every few seconds, nothing more is issued in the period.
    assert retention.process(db, now) == 0 and retention.process(db, now + timedelta(days=5)) == 0
    attention = client.get("/api/me/attention", headers=admin).json()
    assert attention.get("projection_retention", 0) >= 1
    assert (
        "projection_retention"
        not in client.get("/api/me/attention", headers=auth(client, "cm01")).json()
    )
    listed = {r["id"]: r for r in client.get("/api/simulations", headers=admin).json()["items"]}
    assert listed[old.id]["retention_due"] is True and listed[young.id]["retention_due"] is False
    # Keeping it answers the reminder until the next period.
    assert (
        client.post(f"/api/simulations/{young.id}/retention/keep", headers=admin).status_code == 409
    )
    assert (
        client.post(
            f"/api/simulations/{old.id}/retention/keep", headers=auth(client, "cm01")
        ).status_code
        == 403
    )
    kept = client.post(f"/api/simulations/{old.id}/retention/keep", headers=admin)
    assert kept.status_code == 200 and kept.json()["retention_due"] is False
    assert db.scalar(
        select(AuditLog).where(
            AuditLog.action == "simulation_retention_kept", AuditLog.entity_id == str(old.id)
        )
    )
    # Thirty days later: the second reminder.
    # (the 60-day-old projection reaches 90 days at the same time and gets its first)
    assert retention.process(db, now + timedelta(days=30)) == 2
    db.commit()
    db.expire_all()
    assert db.get(SimulationRun, old.id).retention_reminders == 2 and retention.needs_attention(
        db.get(SimulationRun, old.id)
    )
    reminders = db.scalars(
        select(AuditLog).where(
            AuditLog.action == "simulation_retention_reminder", AuditLog.entity_id == str(old.id)
        )
    ).all()
    assert len(reminders) == 2 and all("PAT_" not in str(a.detail) for a in reminders)
    # A reminder never deletes anything, and a deleted projection gets no more reminders.
    assert db.get(SimulationRun, old.id) is not None
    client.post(
        f"/api/simulations/{old.id}/delete",
        json={"confirm": f"DELETE PROJECTION {old.id}"},
        headers=admin,
    )
    assert retention.process(db, now + timedelta(days=90)) >= 0
    assert (
        db.scalar(
            select(func.count())
            .select_from(AuditLog)
            .where(
                AuditLog.action == "simulation_retention_reminder",
                AuditLog.entity_id == str(old.id),
            )
        )
        == 2
    )


def test_a_worker_that_was_down_issues_one_reminder_for_the_current_period(env):
    _, db = env
    run = db.scalars(
        select(SimulationRun).where(SimulationRun.status.in_(retention.FINISHED))
    ).first()
    run.created_at, run.retention_reminders, run.last_retention_reminder_at = (
        utcnow() - timedelta(days=200),
        0,
        None,
    )
    db.commit()
    assert retention.process(db) == 1
    db.commit()
    assert db.get(SimulationRun, run.id).retention_reminders == retention.periods_due(
        run.created_at, utcnow()
    )
    assert retention.process(db) == 0
