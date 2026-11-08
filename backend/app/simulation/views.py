"""Reading, exporting, estimating, re-running and deleting projections (F10, phase 5).

Every function returns aggregates only: no patient, HCP, name, email or identifier is ever
read from or written to the results. The API (`app/api/simulations.py`) checks
`engine:operate` before calling any of these.
"""

import csv
import io
from collections import defaultdict
from statistics import fmean

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from app import audit, jobs
from app.models import (
    Job,
    Patient,
    SimulationMetric,
    SimulationRun,
    SimulationScenario,
    SimulationSummary,
    User,
)
from app.models.enums import PatientOrigin
from app.models.tables import utcnow
from app.simulation import metrics, retention, runner, scenarios

WARNING = (
    "Projection based on synthetic data and stated simulation assumptions. Results describe "
    "simulated software behaviour and are not clinical evidence or proof of real-world "
    "effectiveness."
)
BAND_LABEL = "Observed range across simulation seeds (minimum–maximum)"
FEW_SEEDS_WARNING = (
    "Few seeds: the observed range is based on only {n} runs and says little about uncertainty. "
    "It is not a confidence or prediction interval."
)
NO_CLEAR_DIFFERENCE = "No clear difference"
# Measured 2026-11-08 after the sandbox speed-ups (900-patient world, SQLite, one seed):
# 0.0044 s per patient-day; rounded up for larger worlds, which scale slightly worse.
ROUGH_SECONDS_PER_PATIENT_DAY = 0.005
ROUGH_SNAPSHOT_SECONDS = 5.0
HIGH_COST_SECONDS = 30 * 60
DELETE_PHRASE = "DELETE PROJECTION {id}"


class NotFoundError(LookupError):
    pass


class ConflictError(ValueError):
    pass


def _get(db: Session, run_id: int) -> SimulationRun:
    run = db.get(SimulationRun, run_id)
    if run is None:
        raise NotFoundError(run_id)
    return run


def _scenarios(db: Session, run_id: int) -> list[SimulationScenario]:
    return list(
        db.scalars(
            select(SimulationScenario)
            .where(SimulationScenario.run_id == run_id)
            .order_by(SimulationScenario.position)
        )
    )


def _status(db: Session, run: SimulationRun) -> str:
    """The run's status, corrected when its job ended without the run hearing of it."""
    if run.status in runner.RUN_ACTIVE and run.job_id:
        job = db.get(Job, run.job_id)
        if job is not None and job.status not in jobs.ACTIVE:
            return "interrupted" if job.status == jobs.INTERRUPTED else job.status
    return run.status


def run_out(db: Session, run: SimulationRun, *, names: dict[int, str] | None = None) -> dict:
    requester = (names or {}).get(run.requested_by_user_id)
    if requester is None and run.requested_by_user_id:
        user = db.get(User, run.requested_by_user_id)
        requester = user.display_name if user else None
    age = (utcnow() - run.created_at).days if run.created_at else None
    return {
        "id": run.id,
        "status": _status(db, run),
        "requested_by": requester,
        "created_at": run.created_at,
        "started_at": run.started_at,
        "finished_at": run.finished_at,
        "horizon_days": run.horizon_days,
        "seeds": run.seeds,
        "scenario_count": run.scenario_count,
        "progress": run.progress,
        "error": run.error,
        "estimated_seconds": run.estimated_seconds,
        "runtime_seconds": run.runtime_seconds,
        "retention_age_days": age,
        "retention_reminders": run.retention_reminders,
        "last_retention_reminder_at": run.last_retention_reminder_at,
        "retention_due": retention.needs_attention(run),
        "cancel_requested": run.cancelled_at is not None and run.status in runner.RUN_ACTIVE,
        "engine_version": run.engine_version,
        "config_version": run.config_version,
        "assumptions_version": run.assumptions_version,
        "snapshot_digest": run.snapshot_digest,
        "start_date": run.start_date,
    }


def list_runs(db: Session, limit: int = 50) -> list[dict]:
    runs = list(db.scalars(select(SimulationRun).order_by(SimulationRun.id.desc()).limit(limit)))
    ids = {r.requested_by_user_id for r in runs if r.requested_by_user_id}
    names = (
        dict(db.execute(select(User.id, User.display_name).where(User.id.in_(ids))).all())
        if ids
        else {}
    )
    return [run_out(db, r, names=names) for r in runs]


def _scenario_out(s: SimulationScenario) -> dict:
    return {
        "id": s.id,
        "position": s.position,
        "name": s.name,
        "description": s.description,
        "kind": s.kind,
        "is_baseline": s.is_baseline,
        "overrides": s.overrides,
        "staffing": s.staffing,
    }


def metric_catalogue(keys) -> list[dict]:
    out = []
    for key in sorted(keys):
        label, classification, aggregation = metrics.info(key)
        out.append(
            {
                "key": key,
                "label": label,
                "classification": classification,
                "aggregation": aggregation,
            }
        )
    return out


def detail(db: Session, run_id: int) -> dict:
    run = _get(db, run_id)
    rows = _scenarios(db, run_id)
    ids = [s.id for s in rows]
    summaries: dict[int, list[dict]] = defaultdict(list)
    keys: set[str] = set()
    for x in db.scalars(
        select(SimulationSummary)
        .where(SimulationSummary.scenario_id.in_(ids or [-1]))
        .order_by(SimulationSummary.metric)
    ):
        keys.add(x.metric)
        summaries[x.scenario_id].append(
            {
                "metric": x.metric,
                "classification": x.classification,
                "mean": x.mean,
                "observed_min": x.observed_min,
                "observed_max": x.observed_max,
                "baseline_delta": x.baseline_delta,
                "no_clear_difference": x.no_clear_difference,
            }
        )
    n_seeds = len(run.seeds or [])
    return {
        "run": run_out(db, run),
        "warning": WARNING,
        "band_label": BAND_LABEL,
        "seed_warning": FEW_SEEDS_WARNING.format(n=n_seeds) if n_seeds < 5 else None,
        "no_clear_difference_label": NO_CLEAR_DIFFERENCE,
        "assumptions": run.assumptions,
        "timings": run.timings,
        "scenarios": [{**_scenario_out(s), "summary": summaries.get(s.id, [])} for s in rows],
        "metrics": metric_catalogue(keys),
    }


def series(db: Session, run_id: int, metric: str) -> dict:
    """One metric's daily mean and observed minimum and maximum across seeds, per scenario."""
    _get(db, run_id)
    try:
        label, classification, aggregation = metrics.info(metric)
    except KeyError:
        raise NotFoundError(metric) from None
    out = []
    for s in _scenarios(db, run_id):
        by_day: dict[int, list[float]] = defaultdict(list)
        for day, value in db.execute(
            select(SimulationMetric.day, SimulationMetric.value).where(
                SimulationMetric.scenario_id == s.id, SimulationMetric.metric == metric
            )
        ):
            by_day[day].append(value)
        points = [
            {"day": d, "mean": min(max(fmean(v), min(v)), max(v)), "min": min(v), "max": max(v)}
            for d, v in sorted(by_day.items())
        ]
        out.append(
            {"scenario_id": s.id, "name": s.name, "is_baseline": s.is_baseline, "points": points}
        )
    return {
        "metric": metric,
        "label": label,
        "classification": classification,
        "aggregation": aggregation,
        "band_label": BAND_LABEL,
        "scenarios": out,
    }


# --- CSV ------------------------------------------------------------------------------------

FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def _cell(value):
    """Text that a spreadsheet could read as a formula gets a leading apostrophe; numbers stay
    numbers (a negative delta is still a number)."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return value
    text = str(value)
    return "'" + text if text.startswith(FORMULA_START) else text


def export_csv(db: Session, run_id: int) -> str:
    """Aggregates only, with everything needed to reproduce and read the run."""
    data = detail(db, run_id)
    run = data["run"]
    buffer = io.StringIO()
    w = csv.writer(buffer)

    def row(*cells):
        w.writerow([_cell(c) for c in cells])

    row("section", "field", "value")
    row("warning", "warning", data["warning"])
    for field in (
        "id",
        "status",
        "horizon_days",
        "start_date",
        "engine_version",
        "config_version",
        "assumptions_version",
        "snapshot_digest",
    ):
        row("run", field, str(run[field]) if run[field] is not None else None)
    row("run", "seeds", " ".join(str(s) for s in run["seeds"] or []))
    row("run", "band", data["band_label"])
    checkin = (data["assumptions"] or {}).get("checkin_model", {})
    for field in ("distribution", "mean", "kappa", "note"):
        row("assumption", f"checkin_model.{field}", checkin.get(field))
    row("assumption", "reminder_uplift.label", scenarios.UPLIFT_LABEL)
    for s in data["scenarios"]:
        o = s["overrides"] or {}
        prefix = f"scenario {s['position']}"
        row(prefix, "name", s["name"])
        row(prefix, "kind", s["kind"])
        row(prefix, "review_policy", o.get("review_policy"))
        for k, v in sorted((o.get("behaviour") or {}).items()):
            label = f"behaviour.{k}" + (
                " (Hypothetical uplift (assumption))" if k == "reminder_uplift" else ""
            )
            row(prefix, label, v)
        for role, cap in sorted((o.get("capacity") or {}).items()):
            row(prefix, f"capacity_per_person.{role}", cap)
        for k, v in sorted((o.get("engine") or {}).items()):
            row(prefix, f"engine.{k}", str(v))
        routing = o.get("routing") or {}
        row(prefix, "routing.remote_care", routing.get("remote_care"))
        row(prefix, "routing.blocked_countries", " ".join(routing.get("blocked_countries") or []))
    w.writerow([])
    row(
        "summary",
        "scenario",
        "metric",
        "label",
        "classification",
        "mean",
        "observed_min",
        "observed_max",
        "baseline_delta",
        "difference",
    )
    labels = {m["key"]: m["label"] for m in data["metrics"]}
    for s in data["scenarios"]:
        for x in s["summary"]:
            difference = (
                None
                if x["no_clear_difference"] is None
                else NO_CLEAR_DIFFERENCE
                if x["no_clear_difference"]
                else "clear difference"
            )
            row(
                "summary",
                s["name"],
                x["metric"],
                labels.get(x["metric"]),
                x["classification"],
                x["mean"],
                x["observed_min"],
                x["observed_max"],
                x["baseline_delta"],
                difference,
            )
    w.writerow([])
    row(
        "daily",
        "scenario",
        "metric",
        "classification",
        "day",
        "mean",
        "observed_min",
        "observed_max",
    )
    for s in data["scenarios"]:
        grouped: dict[tuple[str, int], list[float]] = defaultdict(list)
        cls: dict[str, str] = {}
        for metric, day, value, classification in db.execute(
            select(
                SimulationMetric.metric,
                SimulationMetric.day,
                SimulationMetric.value,
                SimulationMetric.classification,
            ).where(SimulationMetric.scenario_id == s["id"])
        ):
            grouped[(metric, day)].append(value)
            cls[metric] = classification
        for (metric, day), values in sorted(grouped.items()):
            row(
                "daily",
                s["name"],
                metric,
                cls[metric],
                day,
                fmean(values),
                min(values),
                max(values),
            )
    return buffer.getvalue()


# --- Estimate, run again, delete ------------------------------------------------------------


def synthetic_patients(db: Session) -> int:
    return db.scalar(
        select(func.count()).select_from(Patient).where(Patient.origin == PatientOrigin.SYNTHETIC)
    )


def estimate(db: Session, horizon: int, seeds: int, scenario_count: int) -> dict:
    """Runtime before submission (D10): from measured runs when there are any, otherwise a
    rough estimate, labelled as such."""
    patients = max(1, synthetic_patients(db))
    measured = []
    for timings in db.scalars(
        select(SimulationRun.timings)
        .where(SimulationRun.status == "succeeded", SimulationRun.timings.is_not(None))
        .order_by(SimulationRun.id.desc())
        .limit(5)
    ):
        n = (timings or {}).get("synthetic_patients")
        per_day = [
            x["seconds_per_day"] for x in (timings or {}).get("seeds", []) if "seconds_per_day" in x
        ]
        if n and per_day:
            measured.append((fmean(per_day) / n, timings.get("snapshot_seconds", 0.0)))
    days = horizon * seeds * scenario_count
    if measured:
        per_patient_day = fmean(m[0] for m in measured)
        snapshot_s = fmean(m[1] for m in measured)
        basis = "benchmark"
    else:
        per_patient_day, snapshot_s, basis = (
            ROUGH_SECONDS_PER_PATIENT_DAY,
            ROUGH_SNAPSHOT_SECONDS,
            "rough",
        )
    seconds = int(round(snapshot_s + per_patient_day * patients * days))
    is_default = (horizon, seeds) == (
        runner.DEFAULT_HORIZON,
        runner.MIN_SEEDS,
    ) and scenario_count <= 2
    return {
        "seconds": seconds,
        "basis": basis,
        "basis_label": (
            f"Based on {len(measured)} measured run(s)"
            if measured
            else "Rough estimate: no measured run yet"
        ),
        "synthetic_patients": patients,
        "simulated_days": days,
        "high_cost": seconds > HIGH_COST_SECONDS or not is_default,
    }


def create(db: Session, user: User, body: dict, acknowledge_cost: bool) -> SimulationRun:
    params = runner.clean_params(body)
    est = estimate(db, params["horizon_days"], len(params["seeds"]), len(params["scenarios"]))
    if est["high_cost"] and not acknowledge_cost:
        raise ConflictError("cost_not_acknowledged")
    run = runner.request(db, user, body)
    run.estimated_seconds = est["seconds"]
    audit.record(
        db,
        "simulation_requested",
        "simulation_run",
        run.id,
        actor=user.username,
        actor_role=user.role,
        actor_user_id=user.id,
        detail={
            "horizon_days": run.horizon_days,
            "seeds": run.seeds,
            "scenarios": [s["kind"] for s in params["scenarios"]],
            "estimate": est["seconds"],
            "estimate_basis": est["basis"],
        },
    )
    db.commit()
    return run


def run_again(db: Session, user: User, run_id: int) -> SimulationRun:
    """A new, separately audited run with the same seeds and scenario settings, on a fresh
    snapshot. Engine settings stored with the old scenarios are reused as they were."""
    old = _get(db, run_id)
    body = {
        "horizon_days": old.horizon_days,
        "seeds": list(old.seeds),
        "scenarios": [_as_request(s) for s in _scenarios(db, run_id) if not s.is_baseline],
    }
    run = runner.request(db, user, body)
    est = estimate(db, run.horizon_days, len(run.seeds), run.scenario_count)
    run.estimated_seconds = est["seconds"]
    audit.record(
        db,
        "simulation_rerun",
        "simulation_run",
        run.id,
        actor=user.username,
        actor_role=user.role,
        actor_user_id=user.id,
        detail={"from_run": old.id},
    )
    db.commit()
    return run


def _as_request(s: SimulationScenario) -> dict:
    template = s.kind if s.kind in scenarios.ALTERNATIVE_TEMPLATES else "behaviour_sensitivity"
    o = s.overrides or {}
    body = {
        "template": template,
        "name": s.name,
        "description": s.description,
        "review_policy": o.get("review_policy"),
        "behaviour": o.get("behaviour") or {},
    }
    if o.get("capacity"):
        body["capacity"] = o["capacity"]
    if o.get("engine"):
        body["engine"] = o["engine"]
    if o.get("routing") and o["routing"] != scenarios.DEFAULT_ROUTING:
        body["routing"] = o["routing"]
    return body


def cancel(db: Session, user: User, run_id: int) -> SimulationRun:
    """Stops a queued or running projection. Queued: it ends now and frees the lock. Running:
    the worker stops before the next simulated day and removes the partial results."""
    run = _get(db, run_id)
    if _status(db, run) not in runner.RUN_ACTIVE:
        raise ConflictError("not_active")
    now = utcnow()
    run.cancelled_at = run.cancelled_at or now
    # Still queued: end the job here, in one conditional update, so no worker claims it.
    ended = db.execute(
        update(Job)
        .where(Job.id == run.job_id, Job.status == jobs.QUEUED)
        .values(status=jobs.FAILED, lock_key=None, finished_at=now,
                error="Cancelled by an administrator before it started.")
    ).rowcount  # fmt: skip
    if ended:
        run.status, run.finished_at = "cancelled", now
        run.progress = "Cancelled by an administrator before it started"
    audit.record(
        db,
        "simulation_cancelled",
        "simulation_run",
        run.id,
        actor=user.username,
        actor_role=user.role,
        actor_user_id=user.id,
        detail={"while": "queued" if ended else "running"},
    )
    db.commit()
    return run


def keep(db: Session, user: User, run_id: int) -> SimulationRun:
    """Keeps a projection after its retention reminder (the next period reminds again)."""
    run = _get(db, run_id)
    if not retention.needs_attention(run):
        raise ConflictError("no_reminder")
    retention.acknowledge(db, run, user)
    return run


def remove(db: Session, user: User, run_id: int, confirmation: str) -> None:
    """Deletes a finished run and all its scenarios, metrics and summaries in one transaction.
    The audit record of the deletion is kept."""
    run = _get(db, run_id)
    if _status(db, run) in runner.RUN_ACTIVE:
        raise ConflictError("still_running")
    if confirmation != DELETE_PHRASE.format(id=run.id):
        raise ConflictError("confirmation_mismatch")
    ids = [s.id for s in _scenarios(db, run.id)]
    try:
        if ids:
            db.execute(delete(SimulationMetric).where(SimulationMetric.scenario_id.in_(ids)))
            db.execute(delete(SimulationSummary).where(SimulationSummary.scenario_id.in_(ids)))
            db.execute(delete(SimulationScenario).where(SimulationScenario.id.in_(ids)))
        detail_ = {
            "horizon_days": run.horizon_days,
            "scenarios": len(ids),
            "created_at": run.created_at.isoformat() if run.created_at else None,
        }
        db.delete(run)
        audit.record(
            db,
            "simulation_deleted",
            "simulation_run",
            run_id,
            actor=user.username,
            actor_role=user.role,
            actor_user_id=user.id,
            detail=detail_,
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
