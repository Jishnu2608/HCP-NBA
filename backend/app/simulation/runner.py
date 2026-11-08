"""Runs a forward simulation (F10) as a background job. Phase 3: scenarios and policies.

A projection is started only by an administrator's explicit request (`request`). Nothing
schedules or repeats one. It runs only in the job worker, never inside a web request, and at
most one is queued or running across the whole system: the job's `lock_key` is the single
value "simulation", unique in the database, so a second request is refused atomically
whichever administrator or process sends it. A worker that dies mid-run leaves the job and
the run interrupted, partial results removed and the lock released (`jobs.recover_stale`).

Per scenario, per seed, per simulated day, inside `isolation.sandboxed` (this thread only):

1. resolve the touches sent the previous day (simulated responses, scenario multipliers),
2. play the population's own refills forward to the day,
3. the real missed check-in reminder policy (`clinical.reminders.process`) at 03:00, 09:00,
   15:00 and 21:00 UTC, so every time zone gets its morning (quiet hours apply). Reminders
   come before the day's check-ins because a reminder is about yesterday's miss and its
   hypothetical uplift can only act on today's check-in,
4. the day's simulated check-ins (`checkins.simulate_day`, Beta(7, 3) at the default mean),
5. one engine cycle, without retraining, so the scoring model stays fixed,
6. the scenario's review policy (`policy.apply`) through the real re-check and send path,
7. collect the day's metrics (`metrics.collect`), counts only.

Metrics are written to `simulation_metric` after each seed, outside the sandbox; summaries
(`simulation_summary`) at the end. A failure removes the run's partial results and marks it
failed. The application's engine settings are digested before and after; any change fails
the run. Scenarios differ only in their validated settings (`scenarios.py`); every scenario of
a run starts from the same snapshot with the same seeds, and the random draws are keyed by
event, patient and day, never by scenario (common random numbers).
"""

import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from datetime import time as day_time

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app import cycle, jobs
from app.clinical import reminders
from app.core import clock
from app.dbcopy import table_digest
from app.engagement import simulator
from app.models import (
    EngineConfig,
    Job,
    SimulationMetric,
    SimulationRun,
    SimulationScenario,
    SimulationSummary,
    User,
)
from app.models.tables import utcnow
from app.simulation import checkins, isolation, metrics, policy, routing, scenarios, snapshot

KIND = "forward_simulation"
LOCK = "simulation"
HORIZONS = (30, 60, 90)
DEFAULT_HORIZON = 30
MIN_SEEDS, MAX_SEEDS = 3, 10
DEFAULT_SEEDS = (11, 22, 33)
ENGINE_VERSION = "f10-4"
ASSUMPTIONS_VERSION = "1"
# Approved owner decision 2026-11-07: patient-level check-in probabilities ~ Beta(mean x
# kappa, (1 - mean) x kappa), kappa fixed at 10 (Beta(7, 3) at the default mean 0.70). A
# simulation assumption, not a clinically validated parameter.
CHECKIN_KAPPA = checkins.KAPPA
CHECKIN_MEAN = scenarios.DEFAULT_BEHAVIOUR["checkin_mean"]
REMINDER_HOURS = (3, 9, 15, 21)
RUN_ACTIVE = ("queued", "running")
# A projection that runs longer than this is stopped and fails (90 days x 10 seeds x 5
# scenarios is the largest allowed run; see the benchmarks in the implementation report).
MAX_RUNTIME_SECONDS = 12 * 3600


class Cancelled(Exception):
    """An administrator cancelled the projection; it stops before the next simulated day."""


class RunTimeout(RuntimeError):
    """The projection ran longer than MAX_RUNTIME_SECONDS."""


BASELINE_OVERRIDES = scenarios.baseline()["overrides"]


class InvalidRequest(ValueError):
    pass


def clean_params(body: dict, current: dict | None = None) -> dict:
    """The only accepted settings: a horizon of 30, 60 or 90 days, 3 to 10 distinct integer
    seeds and up to four validated alternative scenarios. Anything else is refused."""
    unknown = set(body) - {"horizon_days", "seeds", "scenarios"}
    if unknown:
        raise InvalidRequest(f"Unknown setting: {sorted(unknown)[0]}")
    horizon = body.get("horizon_days", DEFAULT_HORIZON)
    if horizon not in HORIZONS or isinstance(horizon, bool):
        raise InvalidRequest("The horizon must be 30, 60 or 90 days.")
    seeds = list(body.get("seeds", DEFAULT_SEEDS))
    if not all(isinstance(s, int) and not isinstance(s, bool) and 0 <= s < 2**31 for s in seeds):
        raise InvalidRequest("Seeds must be whole numbers from 0 to 2147483647.")
    if not MIN_SEEDS <= len(seeds) <= MAX_SEEDS or len(set(seeds)) != len(seeds):
        raise InvalidRequest("Choose 3 to 10 different seeds.")
    try:
        cleaned = scenarios.clean_scenarios(body.get("scenarios"), current)
    except scenarios.InvalidScenario as exc:
        raise InvalidRequest(str(exc)) from None
    return {"horizon_days": horizon, "seeds": seeds, "scenarios": cleaned}


def assumptions(seeds: list[int]) -> dict:
    """Every assumption the run depends on, recorded with it."""
    a, b = checkins.parameters(CHECKIN_MEAN)
    return {
        "behaviour_model": (
            "Hidden behaviour traits (sim_latent) generated with the synthetic data; "
            "invented to make the demo world plausible, not fitted to data."
        ),
        "seeds": seeds,
        "review_policies": {
            "approve_all_eligible": "every due, eligible recommendation is approved and sent "
            "through the real re-check and send path",
            "capacity_limited": "the same, within a daily allowance per eligible active reviewer",
            "none": "nothing is sent",
            "mlr": "the sandbox never approves or rejects MLR content",
        },
        "behaviour_sensitivity": {
            "response_multiplier": "scales every simulated response probability (0.5 to 1.5)",
            "refill_multiplier": "scales the prompted-refill probability and divides the "
            "discontinuation hazard (0.5 to 1.5)",
            "clamp": "effective probabilities are clamped to [0, 1]; traits are never edited",
        },
        "model_retraining": "off: the scoring model stays fixed during the run",
        "checkin_model": {
            "distribution": "beta",
            "mean": CHECKIN_MEAN,
            "kappa": CHECKIN_KAPPA,
            "parameters": [round(a, 6), round(b, 6)],
            "seeded_by": "the run's seed, one fixed draw per patient",
            "applies_to": "synthetic patients with a check-in plan; readings are not simulated",
            "note": "A simulation assumption, not a clinically validated parameter.",
        },
        "reminder_uplift": {"default": 0, "label": scenarios.UPLIFT_LABEL},
        "common_random_numbers": "draws keyed by seed, event, patient and day, never scenario",
        "engine_overrides": "allowlisted settings, merged and validated as on the settings page, "
        "applied to the sandbox copy only",
        "routing": "the application's routing rules; a scenario may only turn remote care off or "
        "block countries from remote care; measured once per seed on the first day",
        "clinical_outcomes": "none produced",
    }


def request(db: Session, user: User, body: dict) -> SimulationRun:
    """Records and queues one projection: the baseline and up to four alternatives. Raises
    InvalidRequest, or jobs.JobConflict when one is already queued or running anywhere
    (nothing is recorded)."""
    from app.core.engine_config import all_config

    params = clean_params(body, all_config(db))
    run = SimulationRun(
        requested_by_user_id=user.id, status="queued", horizon_days=params["horizon_days"],
        seeds=params["seeds"], engine_version=ENGINE_VERSION,
        assumptions_version=ASSUMPTIONS_VERSION, assumptions=assumptions(params["seeds"]),
        scenario_count=len(params["scenarios"]), created_at=utcnow(),
    )  # fmt: skip
    db.add(run)
    db.flush()
    for s in params["scenarios"]:
        db.add(
            SimulationScenario(
                run_id=run.id, position=s["position"], name=s["name"], kind=s["kind"],
                description=s["description"], is_baseline=s["is_baseline"],
                overrides=s["overrides"],
            )
        )  # fmt: skip
    job = jobs.submit(db, KIND, user, {"run_id": run.id}, lock_key=LOCK)  # commits
    run.job_id = job.id
    db.commit()
    return run


def config_digest(db: Session) -> str:
    return table_digest(db.connection(), EngineConfig.__table__)[1]


def _day(sdb: Session, first_day, seed: int, overrides: dict, sandbox) -> dict[str, float]:
    """One simulated day in the sandbox. Counts only."""
    today = clock.today()
    behaviour = overrides.get("behaviour") or {}
    responses = simulator.resolve_pending(sdb, today)
    caught = simulator.catch_up(sdb)
    sent: Counter = Counter()
    for hour in REMINDER_HOURS:
        r = reminders.process(sdb, now=datetime.combine(today, day_time(hour, 0)))
        sent["reminders_sent"] += r["sent"] + r["retried"]
    done = checkins.simulate_day(sdb, today, seed, behaviour)
    result = cycle.run(sdb, retrain=False)
    reviewed = policy.apply(
        sdb, today, overrides.get("review_policy", scenarios.DEFAULT_POLICY), sandbox.slots,
        sandbox.staffing, overrides.get("capacity"),
    )  # fmt: skip
    extra = {
        **reviewed, **sent, "patients_with_plan": done["planned"],
        "simulated_checkins_completed": done["completed"],
        "simulated_checkins_missed": done["missed"],
    }  # fmt: skip
    return metrics.collect(
        sdb, today, first_day, result.cycle.id, result.stats or {}, responses,
        caught.get("natural_fills", 0), extra,
    )  # fmt: skip


def play_seed(
    template: snapshot.Snapshot, seed: int, start, horizon: int, on_day=None,
    overrides: dict | None = None, effects: Counter | None = None,
    routing_cache: dict | None = None,
) -> list:  # fmt: skip
    """One seed of one scenario on a fresh copy of the snapshot: `horizon` simulated days after
    `start`. `on_day(n)` runs after each day, outside the sandbox (progress, commits).
    `effects` collects what the behaviour multipliers did.

    Routing coverage is measured on day 1, before anything is simulated, so it depends only on
    the snapshot and the scenario's settings, never on the seed. Pass one `routing_cache` dict
    per scenario and the first seed's measurement is reused by the others."""
    overrides = overrides or BASELINE_OVERRIDES
    behaviour = overrides.get("behaviour") or {}
    sandbox = template.clone()
    days = []
    first_day = start + timedelta(days=1)
    routed: dict[str, float] = {}
    try:
        for n in range(1, horizon + 1):
            day = start + timedelta(days=n)
            with isolation.sandboxed(day, seed, behaviour) as sim, sandbox.session() as sdb:
                if n == 1:
                    # The scenario's settings, on this sandbox copy only, before day 1.
                    routing.apply_overrides(sdb, overrides)
                    if routing_cache is not None and routing_cache:
                        routed = dict(routing_cache)
                    else:
                        routed = routing.coverage(sdb)
                        if routing_cache is not None:
                            routing_cache.update(routed)
                days.append({**_day(sdb, first_day, seed, overrides, sandbox), **routed})
                sdb.commit()
            if effects is not None:
                effects.update(sim.effects)
            if on_day:
                on_day(n)
    finally:
        sandbox.engine.dispose()
    return days


def staffing_record(template: snapshot.Snapshot, overrides: dict) -> dict:
    """Staffing and capacity assumptions of a scenario (D8): eligible active people per
    reviewing role, the allowance per person and the resulting daily total."""
    capacity = overrides.get("capacity")
    reviewers = {}
    for role in scenarios.CAPACITY_ROLES:
        active = template.staffing.get(role, 0)
        per_person = capacity.get(role) if capacity else None
        reviewers[role] = {
            "active_eligible": active,
            "capacity_per_person": per_person,
            "daily_total": active * per_person if per_person is not None else None,
        }
    return {
        "review_policy": overrides.get("review_policy"),
        "reviewers": reviewers,
        "patient_accounts": template.patient_accounts,
    }


def behaviour_record(overrides: dict, effects: Counter) -> dict:
    """Original and effective mean probabilities and clamps per behaviour kind."""
    out: dict = {"settings": overrides.get("behaviour") or {}}
    for kind in ("patient_response", "hcp_response", "refill", "discontinue"):
        n = effects.get(f"{kind}_n", 0)
        if n:
            out[kind] = {
                "draws": int(n),
                "mean_original": round(effects[f"{kind}_original"] / n, 6),
                "mean_effective": round(effects[f"{kind}_effective"] / n, 6),
                "clamped": int(effects[f"{kind}_clamped"]),
            }
    return out


def scenario_ids(db: Session, run_id: int) -> list[int]:
    return list(
        db.scalars(select(SimulationScenario.id).where(SimulationScenario.run_id == run_id))
    )


def discard_results(db: Session, run_id: int) -> None:
    """Removes a run's metrics and summaries (a failed, interrupted or deleted run)."""
    ids = scenario_ids(db, run_id)
    if ids:
        db.execute(delete(SimulationMetric).where(SimulationMetric.scenario_id.in_(ids)))
        db.execute(delete(SimulationSummary).where(SimulationSummary.scenario_id.in_(ids)))


def mark_interrupted(db: Session, job_id: int) -> None:
    """Called by the worker's stale-job recovery: the run ends interrupted, partial results
    removed. Never re-run automatically."""
    for run in db.scalars(select(SimulationRun).where(SimulationRun.job_id == job_id)):
        if run.status in RUN_ACTIVE:
            discard_results(db, run.id)
            run.status, run.finished_at = "interrupted", utcnow()
            run.error = "The worker stopped before the projection finished. Nothing was retried."


def _store_seed(db: Session, scenario_id: int, seed: int, days: list[dict[str, float]]) -> None:
    rows = [
        {
            "scenario_id": scenario_id, "seed": seed, "day": n, "metric": key, "value": value,
            "classification": metrics.info(key)[1],
        }
        for n, day in enumerate(days, 1)
        for key, value in sorted(day.items())
    ]  # fmt: skip
    if rows:
        db.execute(SimulationMetric.__table__.insert(), rows)


def _store_summaries(db: Session, scenarios_: list[SimulationScenario], per_scenario: dict) -> None:
    baseline = next(s for s in scenarios_ if s.is_baseline)
    base_values = per_scenario[baseline.id]
    for s in scenarios_:
        summary = metrics.summarise(per_scenario[s.id], None if s.is_baseline else base_values)
        for key, row in summary.items():
            db.add(
                SimulationSummary(
                    scenario_id=s.id, metric=key, classification=metrics.info(key)[1], **row
                )
            )


def run(app_db: Session, job: Job, progress) -> dict:
    run_row = app_db.get(SimulationRun, int((job.params or {})["run_id"]))

    def say(text: str) -> None:
        progress(text)
        run_row.progress = text[:120]

    run_row.status, run_row.started_at = "running", utcnow()
    app_db.commit()
    if run_row.cancelled_at is not None:
        # Cancelled while it was still queued: nothing ran.
        run_row.status, run_row.finished_at = "cancelled", utcnow()
        app_db.commit()
        return {"run_id": run_row.id, "status": "cancelled"}
    try:
        result = _execute(app_db, run_row, say)
    except Cancelled:
        app_db.rollback()
        discard_results(app_db, run_row.id)
        run_row.status, run_row.finished_at = "cancelled", utcnow()
        run_row.progress = "Cancelled by an administrator; partial results removed"
        app_db.commit()
        return {"run_id": run_row.id, "status": "cancelled"}
    except Exception as exc:
        app_db.rollback()
        discard_results(app_db, run_row.id)
        run_row.status, run_row.finished_at = "failed", utcnow()
        run_row.error = jobs.sanitize(exc)
        app_db.commit()
        raise
    return result


def _execute(app_db: Session, run_row: SimulationRun, say) -> dict:
    began = time.perf_counter()
    horizon, seeds = run_row.horizon_days, list(run_row.seeds)
    scenario_rows = list(
        app_db.scalars(
            select(SimulationScenario)
            .where(SimulationScenario.run_id == run_row.id)
            .order_by(SimulationScenario.position)
        )
    )
    isolation.guard_engine(app_db.get_bind())
    before = config_digest(app_db)
    say("Copying the synthetic population into a sandbox")
    t = time.perf_counter()
    template = snapshot.build(app_db)
    timings: dict = {
        "snapshot_seconds": round(time.perf_counter() - t, 3),
        "synthetic_patients": template.counts.get("patient", 0),
        "seeds": [],
    }
    start = clock.today()
    run_row.start_date, run_row.config_version = start, before
    run_row.snapshot_digest = template.digest
    run_row.snapshot_rows = sum(template.counts.values())
    app_db.commit()
    per_scenario: dict[int, dict[str, list[float]]] = {}
    persist = 0.0
    try:
        for scenario in scenario_rows:
            values: dict[str, list[float]] = defaultdict(list)
            overrides = scenario.overrides or BASELINE_OVERRIDES
            effects: Counter = Counter()
            routed: dict = {}
            for index, seed in enumerate(seeds, 1):

                def on_day(n, index=index, name=scenario.name):
                    say(f"{name}: seed {index} of {len(seeds)}, day {n} of {horizon}")
                    app_db.commit()
                    # Between simulated days, outside the sandbox: honour a cancellation and
                    # the runtime limit.
                    app_db.refresh(run_row, ["cancelled_at"])
                    if run_row.cancelled_at is not None:
                        raise Cancelled()
                    if time.perf_counter() - began > MAX_RUNTIME_SECONDS:
                        raise RunTimeout(
                            f"The projection ran longer than {MAX_RUNTIME_SECONDS // 3600} hours."
                        )

                t = time.perf_counter()
                days = play_seed(template, seed, start, horizon, on_day, overrides, effects, routed)
                seed_seconds = time.perf_counter() - t
                t = time.perf_counter()
                _store_seed(app_db, scenario.id, seed, days)
                app_db.commit()
                persist += time.perf_counter() - t
                timings["seeds"].append(
                    {"scenario": scenario.position, "seed": seed, "seconds": round(seed_seconds, 3),
                     "seconds_per_day": round(seed_seconds / horizon, 4)}
                )  # fmt: skip
                keys = set().union(*days) if days else set()
                for key in keys:
                    values[key].append(metrics.horizon_value(key, days))
            per_scenario[scenario.id] = dict(values)
            scenario.staffing = {
                **staffing_record(template, overrides),
                "behaviour_effect": behaviour_record(overrides, effects),
            }
            app_db.commit()
    finally:
        template.dispose()
    if config_digest(app_db) != before:
        raise isolation.SandboxBreach("The application's engine settings changed during the run.")
    _fill_missing(per_scenario, len(seeds))
    t = time.perf_counter()
    _store_summaries(app_db, scenario_rows, per_scenario)
    persist += time.perf_counter() - t
    timings["persist_seconds"] = round(persist, 3)
    total = time.perf_counter() - began
    timings["total_seconds"] = round(total, 3)
    run_row.status, run_row.finished_at = "succeeded", utcnow()
    run_row.runtime_seconds, run_row.timings = round(total, 3), timings
    say(
        f"Projection finished: {len(scenario_rows)} scenario(s), {len(seeds)} seeds, {horizon} days"
    )
    app_db.commit()
    return {"run_id": run_row.id, "status": run_row.status}


def _fill_missing(per_scenario: dict[int, dict[str, list[float]]], n_seeds: int) -> None:
    """A metric seen in one scenario or seed only (a safeguard that never blocked elsewhere)
    counts as 0 where it was not seen, so every scenario is summarised on the same metrics."""
    keys = set().union(*(v.keys() for v in per_scenario.values())) if per_scenario else set()
    for values in per_scenario.values():
        for key in keys:
            seen = values.get(key, [])
            values[key] = seen + [0.0] * (n_seeds - len(seen))
