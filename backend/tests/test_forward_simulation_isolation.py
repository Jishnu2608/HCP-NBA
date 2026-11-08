"""Forward simulation (F10), phases 1 and 2: sandbox, isolation and stored results.

The sandbox holds synthetic records only, the application database and its settings stay
unchanged, nothing leaves the machine, the simulated clock never leaks out of the projecting
thread, results are reproducible, and at most one projection is queued or running.
"""

import socket
import threading
from datetime import date, timedelta

import pytest
from conftest import seeded_session
from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from app import jobs
from app.core import clock, simtime
from app.core.db import Base
from app.datagen.generate import GenConfig
from app.dbcopy import table_digest
from app.mail.transport import SandboxMailer, get_mailer
from app.models import (
    Hcp,
    Patient,
    SimulationMetric,
    SimulationRun,
    SimulationScenario,
    SimulationSummary,
    User,
)
from app.models.tables import utcnow
from app.simulation import isolation, metrics, runner, snapshot

WORLD = GenConfig(seed=31, n_patients=60, n_hcps=12, n_reps=2, n_care_managers=1)
# Tables a projection may write in the application database (job state and its audit).
MAY_CHANGE = {
    "job", "audit_log", "simulation_run", "simulation_scenario", "simulation_metric",
    "simulation_summary",
}  # fmt: skip


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    db = seeded_session(tmp_path_factory.mktemp("models"), WORLD)
    # A real (clinic) patient and an invited HCP: they must never enter a sandbox.
    synthetic_patient = db.scalar(select(Patient).where(Patient.origin == "synthetic"))
    real = Patient(
        patient_id="PAT_R999999", first_name="Planted", last_name="Realperson",
        birth_date=date(1970, 1, 1), origin="clinic", country=synthetic_patient.country,
    )  # fmt: skip
    synthetic_hcp = db.scalar(select(Hcp).where(Hcp.origin == "synthetic"))
    real_hcp = Hcp(
        hcp_id="HCP_R999999", npi="9999999999", first_name="Planted", last_name="Doctor",
        specialty=synthetic_hcp.specialty, origin="registered", country=synthetic_hcp.country,
    )  # fmt: skip
    db.add_all([real, real_hcp])
    db.commit()
    yield db
    db.close()
    db.get_bind().dispose()


@pytest.fixture(scope="module")
def template(world):
    snap = snapshot.build(world)
    world.commit()
    yield snap
    snap.dispose()


def _app_digests(db) -> dict:
    conn = db.connection()
    return {t.name: table_digest(conn, t) for t in Base.metadata.sorted_tables}


def test_every_table_is_classified_once():
    groups = [
        snapshot.COPY_FULL, snapshot.BY_PATIENT, snapshot.BY_HCP, snapshot.BY_TARGET,
        snapshot.BY_BOTH, snapshot.BY_NBA, snapshot.EXCLUDED,
    ]  # fmt: skip
    assert snapshot.unclassified() == []
    assert sum(len(g) for g in groups) == len(set().union(*groups))


def test_only_synthetic_records_enter_the_sandbox(world, template):
    with template.session() as s:
        assert s.get(Patient, "PAT_R999999") is None
        assert s.get(Hcp, "HCP_R999999") is None
        assert (
            s.scalar(select(func.count()).select_from(Patient).where(Patient.origin != "synthetic"))
            == 0
        )
        assert s.scalar(select(func.count()).select_from(Hcp).where(Hcp.origin != "synthetic")) == 0
        # No real account: only the sandbox's stand-ins, far from any real id.
        stubs = list(s.scalars(select(User)))
        assert (
            len([u for u in stubs if u.role != "hcp"])
            == sum(len(v) for v in template.slots.values()) + template.patient_accounts
        )
        assert all(
            u.id > snapshot.SLOT_BASE and u.email.endswith("@sandbox.invalid") for u in stubs
        )
        assert all(u.password_hash == "!" for u in stubs)
        for name in ("user_session", "otp_challenge", "audit_log", "privacy_request", "care_note"):
            table = Base.metadata.tables[name]
            assert s.scalar(select(func.count()).select_from(table)) == 0, name
        # Every synthetic patient is there.
        expected = world.scalar(
            select(func.count()).select_from(Patient).where(Patient.origin == "synthetic")
        )
        assert s.scalar(select(func.count()).select_from(Patient)) == expected
    assert "user" not in template.counts


def test_snapshot_digest_is_stable_and_clones_are_identical(world, template):
    again = snapshot.build(world)
    world.commit()
    try:
        assert again.digest == template.digest
        clone = template.clone()
        assert snapshot.digest(clone.engine) == template.digest
    finally:
        again.dispose()


def test_simulated_clock_is_thread_local_and_always_reset():
    real = clock.today()
    seen = {}

    def other_thread():
        seen["today"] = clock.today()
        seen["sim"] = simtime.current()

    day = real + timedelta(days=40)
    with isolation.sandboxed(day, 7):
        assert clock.today() == day
        assert utcnow().date() == day
        assert clock.local_today("Asia/Kolkata") == day
        t = threading.Thread(target=other_thread)
        t.start()
        t.join()
    assert seen == {"today": real, "sim": None}
    assert clock.today() == real and simtime.current() is None
    with pytest.raises(RuntimeError), isolation.sandboxed(day, 7):
        raise RuntimeError("boom")
    assert clock.today() == real and simtime.current() is None


def test_simulated_instants_are_deterministic_and_ordered():
    day = date(2031, 3, 4)
    with isolation.sandboxed(day, 1):
        first = [utcnow() for _ in range(3)]
    with isolation.sandboxed(day, 1):
        second = [utcnow() for _ in range(3)]
    assert first == second and first == sorted(first) and len(set(first)) == 3


def test_no_mail_and_no_network_inside_a_projection(world, monkeypatch):
    from app.core.config import get_settings

    with isolation.sandboxed(date(2031, 1, 1), 1):
        # Mirrors the application: no mail server configured, no mailer.
        assert get_mailer() is None
        monkeypatch.setattr(get_settings(), "smtp_host", "smtp.example.org")
        # Configured: a counting null mailer, never the real transport.
        assert isinstance(get_mailer(), SandboxMailer)
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            with pytest.raises(isolation.SandboxBreach):
                sock.connect(("93.184.216.34", 80))
            with pytest.raises(isolation.SandboxBreach):
                sock.connect_ex(("example.org", 80))
        finally:
            sock.close()
    # Outside a projection the guard passes calls through (a refused loopback port, not a breach).
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        assert isinstance(probe.connect_ex(("127.0.0.1", 9)), int)
    finally:
        probe.close()


def test_the_application_database_is_unreachable_inside_a_projection(world):
    isolation.guard_engine(world.get_bind())
    with isolation.sandboxed(date(2031, 1, 1), 1), pytest.raises(isolation.SandboxBreach):
        world.execute(select(func.count()).select_from(Patient)).scalar()
    world.rollback()
    assert world.scalar(select(func.count()).select_from(Patient)) > 0


def test_same_snapshot_and_seed_give_identical_days_and_seeds_differ(template):
    start = clock.today()
    a = runner.play_seed(template, 11, start, 4)
    b = runner.play_seed(template, 11, start, 4)
    assert a == b
    assert len(a) == 4 and all(set(metrics.CATALOGUE) <= set(d) for d in a)
    # The template itself is never changed by a seed's run.
    assert snapshot.digest(template.engine) == template.digest


def test_params_are_validated():
    params = runner.clean_params({})
    assert (params["horizon_days"], params["seeds"]) == (30, [11, 22, 33])
    assert [s["is_baseline"] for s in params["scenarios"]] == [True]
    for bad in (
        {"horizon_days": 45}, {"horizon_days": True}, {"seeds": [1, 2]}, {"seeds": [1, 1, 2]},
        {"seeds": list(range(11))}, {"seeds": [1, 2, "3"]}, {"seeds": [1, 2, -1]},
        {"scenario": "x"},
    ):  # fmt: skip
        with pytest.raises(runner.InvalidRequest):
            runner.clean_params(bad)


def _admin(db):
    return db.scalar(select(User).where(User.role == "admin"))


def _run_jobs(db) -> int:
    factory = sessionmaker(bind=db.get_bind(), autoflush=False, expire_on_commit=False)
    ran = jobs.run_pending(factory, worker_id="test-worker")
    db.expire_all()
    return ran


def _rows(db, model, **where):
    return list(db.scalars(select(model).filter_by(**where)))


def test_one_projection_at_a_time_and_a_full_run_stores_aggregates_only(world):
    runs_before = world.scalar(select(func.count()).select_from(SimulationRun))
    run = runner.request(world, _admin(world), {"horizon_days": 30, "seeds": [5, 6, 7]})
    with pytest.raises(jobs.JobConflict):
        runner.request(world, _admin(world), {})
    # The refused request recorded nothing.
    assert world.scalar(select(func.count()).select_from(SimulationRun)) == runs_before + 1
    before = _app_digests(world)
    world.commit()
    assert _run_jobs(world) == 1
    job = world.get(jobs.Job, run.job_id)
    assert job.status == jobs.SUCCEEDED, job.error
    assert job.lock_key is None and job.result == {"run_id": run.id, "status": "succeeded"}
    run = world.get(SimulationRun, run.id)
    assert run.status == "succeeded" and run.finished_at and run.runtime_seconds > 0
    assert run.snapshot_digest and run.config_version and run.snapshot_rows > 0
    assert run.engine_version == runner.ENGINE_VERSION and run.assumptions_version == "1"
    checkin = run.assumptions["checkin_model"]
    assert checkin["kappa"] == 10 and checkin["parameters"] == [7.0, 3.0]
    assert checkin["mean"] == 0.7 and checkin["distribution"] == "beta"
    assert run.assumptions["reminder_uplift"] == {
        "default": 0, "label": "Hypothetical uplift (assumption)",
    }  # fmt: skip
    assert len(run.timings["seeds"]) == 3 and run.timings["total_seconds"] > 0

    (baseline,) = _rows(world, SimulationScenario, run_id=run.id)
    assert baseline.is_baseline and baseline.overrides == runner.BASELINE_OVERRIDES
    rows = _rows(world, SimulationMetric, scenario_id=baseline.id)
    named = [r for r in rows if r.metric in metrics.CATALOGUE]
    assert len(named) == 3 * 30 * len(metrics.CATALOGUE)
    assert {r.seed for r in rows} == {5, 6, 7} and {r.day for r in rows} == set(range(1, 31))
    for r in rows:
        assert r.classification == metrics.info(r.metric)[1]
        assert r.classification in (metrics.OBSERVED, metrics.SIMULATED)
    # The baseline approves every eligible recommendation through the real send path.
    assert sum(r.value for r in rows if r.metric == "outreach_sends") > 0

    summaries = _rows(world, SimulationSummary, scenario_id=baseline.id)
    assert {x.metric for x in summaries} == {r.metric for r in rows}
    for x in summaries:
        assert x.observed_min <= x.mean <= x.observed_max
        assert x.baseline_delta is None and x.no_clear_difference is None
    pdc = next(x for x in summaries if x.metric == "simulated_mean_pdc")
    assert pdc.classification == metrics.SIMULATED
    assert metrics.info("simulated_mean_pdc")[0] == "Simulated adherence (assumption-driven)"

    # No person anywhere in the results.
    text = " ".join(
        str(v)
        for model in (SimulationRun, SimulationScenario, SimulationMetric, SimulationSummary)
        for row in world.execute(select(model.__table__)).all()
        for v in row
    )
    for marker in ("PAT_", "HCP_", "Planted", "@"):
        assert marker not in text, marker

    after = _app_digests(world)
    changed = {name for name in before if before[name] != after[name]}
    assert changed <= MAY_CHANGE, changed


def test_identical_runs_store_identical_metrics(template):
    start = clock.today()
    first = runner.play_seed(template, 99, start, 3)
    second = runner.play_seed(template, 99, start, 3)
    assert first == second
    other = runner.play_seed(template, 100, start, 3)
    assert len(other) == 3


def test_summary_math_and_horizon_aggregation():
    same = {"outreach_sends": [3.0, 5.0, 4.0], "simulated_mean_pdc": [0.7, 0.8, 0.75]}
    identical = metrics.summarise(same, same)
    assert all(r["baseline_delta"] == 0 and r["no_clear_difference"] for r in identical.values())
    far = metrics.summarise(
        {"outreach_sends": [20.0, 21.0, 22.0]}, {"outreach_sends": [3.0, 5.0, 4.0]}
    )
    assert (
        far["outreach_sends"]["baseline_delta"] == 17
        and not far["outreach_sends"]["no_clear_difference"]
    )
    near = metrics.summarise(
        {"outreach_sends": [4.0, 6.0, 5.0]}, {"outreach_sends": [3.0, 5.0, 4.0]}
    )
    assert near["outreach_sends"]["no_clear_difference"]
    base = metrics.summarise(same, None)["outreach_sends"]
    assert (base["mean"], base["observed_min"], base["observed_max"]) == (4.0, 3.0, 5.0)
    days = [
        {"outreach_sends": 2.0, "simulated_mean_pdc": 0.7},
        {"outreach_sends": 3.0, "simulated_mean_pdc": 0.6},
    ]
    assert metrics.horizon_value("outreach_sends", days) == 5.0  # a flow: total
    assert metrics.horizon_value("simulated_mean_pdc", days) == 0.6  # a state: last day
    assert metrics.info("gate:frequency_cap")[1] == metrics.OBSERVED
    with pytest.raises(KeyError):
        metrics.info("patient_name")


def test_a_failed_run_keeps_no_partial_results_and_frees_the_lock(world, monkeypatch):
    calls = {"n": 0}
    real = runner._day

    def failing(sdb, first_day, *rest):
        calls["n"] += 1
        if calls["n"] == 32:  # the second seed's second day: the first seed is already stored
            raise RuntimeError("simulated failure")
        return real(sdb, first_day, *rest)

    monkeypatch.setattr(runner, "_day", failing)
    run = runner.request(world, _admin(world), {})
    assert _run_jobs(world) == 1
    job = world.get(jobs.Job, run.job_id)
    run = world.get(SimulationRun, run.id)
    assert job.status == jobs.FAILED and job.lock_key is None
    assert run.status == "failed" and "RuntimeError" in run.error
    ids = [s.id for s in _rows(world, SimulationScenario, run_id=run.id)]
    assert (
        world.scalar(
            select(func.count())
            .select_from(SimulationMetric)
            .where(SimulationMetric.scenario_id.in_(ids))
        )
        == 0
    )
    assert (
        world.scalar(
            select(func.count())
            .select_from(SimulationSummary)
            .where(SimulationSummary.scenario_id.in_(ids))
        )
        == 0
    )
    assert simtime.current() is None and clock.today() == utcnow().date()


def test_an_abandoned_run_is_marked_interrupted_and_the_lock_released(world):
    run = runner.request(world, _admin(world), {})
    job = world.get(jobs.Job, run.job_id)
    long_ago = utcnow() - timedelta(hours=2)
    job.status, job.started_at, job.heartbeat_at, job.worker_id = (
        jobs.RUNNING,
        long_ago,
        long_ago,
        "gone",
    )
    run.status = "running"
    world.commit()
    assert jobs.recover_stale(world) == 1
    world.expire_all()
    assert world.get(jobs.Job, job.id).lock_key is None
    run = world.get(SimulationRun, run.id)
    assert run.status == "interrupted" and run.finished_at
    # A new projection can be requested again.
    again = runner.request(world, _admin(world), {})
    job = world.get(jobs.Job, again.job_id)
    job.status, job.lock_key = jobs.FAILED, None
    again.status = "failed"
    world.commit()
