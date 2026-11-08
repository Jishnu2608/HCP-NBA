"""Forward simulation (F10) for administrators: options, runtime estimate, create, list,
detail, daily series, CSV export, run again, delete. Every route needs `engine:operate`,
checked on the server; nothing here starts a projection without an explicit request, and
nothing schedules one. Results are aggregates on synthetic data only."""

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import Response
from pydantic import Field
from sqlalchemy.orm import Session

from app import jobs
from app.api.deps import require_permission
from app.api.schemas import StrictBody
from app.core import engine_config
from app.core.db import get_db
from app.core.permissions import Permission
from app.models import User
from app.simulation import checkins, runner, scenarios, snapshot, views

router = APIRouter(prefix="/api/simulations", tags=["simulations"])
operators = require_permission(Permission.ENGINE_OPERATE)


def _error(code: int, key: str, message: str) -> HTTPException:
    return HTTPException(code, {"code": key, "message": message})


class ProjectionBody(StrictBody):
    horizon_days: int = runner.DEFAULT_HORIZON
    seeds: list[int] = Field(default_factory=lambda: list(runner.DEFAULT_SEEDS), max_length=10)
    scenarios: list[dict[str, Any]] = Field(default_factory=list, max_length=4)
    acknowledge_cost: bool = False


class EstimateBody(StrictBody):
    horizon_days: int = runner.DEFAULT_HORIZON
    seeds: int = Field(default=runner.MIN_SEEDS, ge=runner.MIN_SEEDS, le=runner.MAX_SEEDS)
    scenario_count: int = Field(default=2, ge=1, le=1 + scenarios.MAX_ALTERNATIVES)


class DeleteBody(StrictBody):
    confirm: str = Field(max_length=64)


@router.get("/options")
def options(_: User = Depends(operators), db: Session = Depends(get_db)) -> dict:
    """What the form may offer, with the bounds the server enforces."""
    current = engine_config.all_config(db)
    a, b = checkins.parameters(scenarios.DEFAULT_BEHAVIOUR["checkin_mean"])
    return {
        "horizons": list(runner.HORIZONS),
        "default_horizon": runner.DEFAULT_HORIZON,
        "seeds": {
            "min": runner.MIN_SEEDS,
            "max": runner.MAX_SEEDS,
            "default": list(runner.DEFAULT_SEEDS),
        },
        "max_alternatives": scenarios.MAX_ALTERNATIVES,
        "templates": [
            {"key": k, **scenarios.TEMPLATES[k]} for k in scenarios.ALTERNATIVE_TEMPLATES
        ],
        "policies": list(scenarios.POLICIES),
        "capacity": {
            "roles": scenarios.CAPACITY_ROLES,
            "min": scenarios.CAPACITY_MIN,
            "max": scenarios.CAPACITY_MAX,
            "default": scenarios.DEFAULT_CAPACITY,
        },
        "behaviour": {
            "defaults": scenarios.DEFAULT_BEHAVIOUR,
            "bounds": {k: list(v) for k, v in scenarios.BEHAVIOUR_BOUNDS.items()},
            "uplift_label": scenarios.UPLIFT_LABEL,
            "checkin_model": {
                "distribution": "beta",
                "kappa": checkins.KAPPA,
                "parameters_at_default": [round(a, 6), round(b, 6)],
            },
        },
        "engine": {
            k: {"about": v, "current": current[k]} for k, v in scenarios.ENGINE_KEYS.items()
        },
        "routing": {
            "remote_care": list(scenarios.REMOTE_CARE),
            "max_blocked_countries": scenarios.MAX_BLOCKED_COUNTRIES,
        },
        "synthetic_patients": views.synthetic_patients(db),
        "warning": views.WARNING,
        "band_label": views.BAND_LABEL,
        "delete_phrase": views.DELETE_PHRASE,
        "slot_base": snapshot.SLOT_BASE,
    }


@router.post("/estimate")
def estimate(
    body: EstimateBody, _: User = Depends(operators), db: Session = Depends(get_db)
) -> dict:
    if body.horizon_days not in runner.HORIZONS:
        raise _error(422, "invalid_field", "The horizon must be 30, 60 or 90 days.")
    return views.estimate(db, body.horizon_days, body.seeds, body.scenario_count)


@router.get("")
def list_runs(_: User = Depends(operators), db: Session = Depends(get_db)) -> dict:
    return {
        "items": views.list_runs(db),
        "active": any(r["status"] in runner.RUN_ACTIVE for r in views.list_runs(db, 5)),
    }


@router.post("", status_code=status.HTTP_202_ACCEPTED)
def create(
    body: ProjectionBody, user: User = Depends(operators), db: Session = Depends(get_db)
) -> dict:
    """Records and queues one projection on an explicit request. One projection may be
    queued or running across the system."""
    request = body.model_dump(exclude={"acknowledge_cost"})
    try:
        run = views.create(db, user, request, body.acknowledge_cost)
    except runner.InvalidRequest as exc:
        raise _error(422, "invalid_field", str(exc)) from None
    except views.ConflictError:
        raise _error(
            409,
            "cost_not_acknowledged",
            "This projection may take long. Confirm the runtime warning to start it.",
        ) from None
    except jobs.JobConflict:
        raise _error(
            409,
            "projection_active",
            "A projection is already queued or running. Wait for it to finish.",
        ) from None
    return views.run_out(db, run)


@router.get("/{run_id}")
def detail(run_id: int, _: User = Depends(operators), db: Session = Depends(get_db)) -> dict:
    try:
        return views.detail(db, run_id)
    except views.NotFoundError:
        raise _error(404, "not_found", "Projection not found.") from None


@router.get("/{run_id}/series")
def series(
    run_id: int,
    metric: str = Query(min_length=2, max_length=48),
    _: User = Depends(operators),
    db: Session = Depends(get_db),
) -> dict:
    try:
        return views.series(db, run_id, metric)
    except views.NotFoundError:
        raise _error(404, "not_found", "Projection or metric not found.") from None


@router.get("/{run_id}/export.csv")
def export(run_id: int, _: User = Depends(operators), db: Session = Depends(get_db)) -> Response:
    try:
        text = views.export_csv(db, run_id)
    except views.NotFoundError:
        raise _error(404, "not_found", "Projection not found.") from None
    return Response(
        text,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="projection-{run_id}-aggregates.csv"'
        },
    )


@router.post("/{run_id}/rerun", status_code=status.HTTP_202_ACCEPTED)
def rerun(run_id: int, user: User = Depends(operators), db: Session = Depends(get_db)) -> dict:
    try:
        run = views.run_again(db, user, run_id)
    except views.NotFoundError:
        raise _error(404, "not_found", "Projection not found.") from None
    except runner.InvalidRequest as exc:
        raise _error(422, "invalid_field", str(exc)) from None
    except jobs.JobConflict:
        raise _error(
            409,
            "projection_active",
            "A projection is already queued or running. Wait for it to finish.",
        ) from None
    return views.run_out(db, run)


@router.post("/{run_id}/cancel")
def cancel(run_id: int, user: User = Depends(operators), db: Session = Depends(get_db)) -> dict:
    try:
        run = views.cancel(db, user, run_id)
    except views.NotFoundError:
        raise _error(404, "not_found", "Projection not found.") from None
    except views.ConflictError:
        raise _error(
            409, "not_active", "Only a queued or running projection can be cancelled."
        ) from None
    return views.run_out(db, run)


@router.post("/{run_id}/retention/keep")
def keep(run_id: int, user: User = Depends(operators), db: Session = Depends(get_db)) -> dict:
    try:
        run = views.keep(db, user, run_id)
    except views.NotFoundError:
        raise _error(404, "not_found", "Projection not found.") from None
    except views.ConflictError:
        raise _error(
            409, "no_reminder", "This projection has no open retention reminder."
        ) from None
    return views.run_out(db, run)


@router.post("/{run_id}/delete")
def remove(
    run_id: int, body: DeleteBody, user: User = Depends(operators), db: Session = Depends(get_db)
) -> dict:
    try:
        views.remove(db, user, run_id, body.confirm)
    except views.NotFoundError:
        raise _error(404, "not_found", "Projection not found.") from None
    except views.ConflictError as exc:
        if str(exc) == "still_running":
            raise _error(
                409, "still_running", "A queued or running projection cannot be deleted."
            ) from None
        raise _error(
            422,
            "confirmation_mismatch",
            f"Type {views.DELETE_PHRASE.format(id=run_id)} to delete this projection.",
        ) from None
    return {"deleted": run_id}
