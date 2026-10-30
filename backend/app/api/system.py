from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import PlainTextResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import require_permission
from app.core.clock import get_today
from app.core.config import get_settings
from app.core.db import get_db, has_table, present_tables
from app.core.permissions import Permission
from app.core.responses import UtcJSONResponse as JSONResponse
from app.models import Job, User

router = APIRouter(prefix="/api", tags=["system"])


@router.get("/health")
def health() -> dict[str, str]:
    """Liveness: the process answers. Touches nothing else."""
    return {"status": "ok"}


@router.get("/ready")
def ready(db: Session = Depends(get_db)) -> JSONResponse:
    """Readiness: the database answers and its schema is at the revision this code expects.
    503 otherwise. States only: no URL, host, revision or error text."""
    from app import startup

    state = startup.readiness(db)
    return JSONResponse(state, status_code=200 if state["ready"] else 503)


FORBIDDEN = "Your account is not permitted to do this."


@router.get("/metrics", include_in_schema=False)
def metrics(request: Request, db: Session = Depends(get_db)) -> PlainTextResponse:
    """Prometheus text format: request counts, latency and database histograms by route template,
    errors, requests in flight, connection pool, job queue and database health. No record ids,
    names or values appear in any label. A scraper presents NBA_METRICS_TOKEN as a bearer token;
    otherwise a signed-in account with engine:operate may read it."""
    import hmac

    from app.auth.sessions import SESSION_COOKIE, sessions
    from app.core import observability
    from app.core.permissions import can

    settings = get_settings()
    header = request.headers.get("authorization", "")
    token_ok = bool(
        settings.metrics_token
        and header.lower().startswith("bearer ")
        and hmac.compare_digest(header[7:].strip(), settings.metrics_token)
    )
    if not token_ok:
        user = sessions.resolve(db, request.cookies.get(SESSION_COOKIE))
        if user is None:
            raise HTTPException(
                401, {"code": "not_authenticated", "message": "Sign in to continue."}
            )
        if not can(user, Permission.ENGINE_OPERATE):
            raise HTTPException(
                403, {"code": "forbidden", "message": "Your account is not permitted to do this."}
            )
    return PlainTextResponse(
        observability.METRICS.render(_health_lines(db)), media_type="text/plain; version=0.0.4"
    )


def _health_lines(db: Session) -> list[str]:
    """Database reachability and timing, connection pool use and the job queue."""
    import time

    from app.core.db import engine

    lines = []
    started = time.perf_counter()
    try:
        db.execute(
            select(func.count()).select_from(Job).where(Job.status.in_(("queued", "running")))
        )
        up = 1
    except Exception:  # noqa: BLE001 - the metric reports it
        db.rollback()
        up = 0
    lines += [
        "# HELP nba_db_up 1 when the database answered the health query.",
        "# TYPE nba_db_up gauge",
        f"nba_db_up {up}",
        "# HELP nba_db_health_query_seconds Time of the health query.",
        "# TYPE nba_db_health_query_seconds gauge",
        f"nba_db_health_query_seconds {time.perf_counter() - started:.6f}",
    ]
    pool = engine.pool
    for name, attr in (("size", "size"), ("checked_out", "checkedout"), ("overflow", "overflow")):
        value = getattr(pool, attr, None)
        if callable(value):
            lines.append(f"nba_db_pool_{name} {value()}")
    if up:
        counts = dict(db.execute(select(Job.status, func.count()).group_by(Job.status)).all())
        lines += ["# HELP nba_jobs Background jobs by status.", "# TYPE nba_jobs gauge"]
        for status in ("queued", "running", "failed", "interrupted", "succeeded"):
            lines.append(f'nba_jobs{{status="{status}"}} {counts.get(status, 0)}')
    return lines


@router.get("/meta")
def meta(
    _: User = Depends(require_permission(Permission.MODELS_READ)), db: Session = Depends(get_db)
) -> dict:
    """Environment, current date and row counts per table. Technical reviewers only: row counts
    of the account and audit tables are not public information."""
    settings = get_settings()
    counts = {
        table.name: db.scalar(select(func.count()).select_from(table))
        for table in present_tables(db)
    }
    return {
        "app": settings.app_name,
        "environment": settings.environment,
        "database": settings.database_url.split(":", 1)[0],
        "database_profile": settings.database_label,
        "ai_tables": has_table(db, "ai_generation"),
        "llm_provider": "template",
        "as_of_date": get_today(db).isoformat(),
        "row_counts": counts,
    }
