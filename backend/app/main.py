import logging
from contextlib import asynccontextmanager

import anyio.to_thread
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.exc import TimeoutError as PoolTimeout

from app import startup, worker
from app.api import (
    ai,
    ai_diagnostics,
    analytics,
    auth,
    care,
    commercial,
    connections,
    content,
    governance,
    insights,
    integration,
    invitations,
    me,
    measures,
    nba,
    people,
    plan,
    privacy,
    products,
    simulations,
    specialties,
    system,
    territories,
    users,
)
from app.api.deps import read_errors
from app.core import http_security, idempotency, observability
from app.core.config import REPO_ROOT, get_settings
from app.core.db import SessionLocal, engine, has_table, require_existing
from app.core.responses import UtcJSONResponse

settings = get_settings()
observability.configure_logging(settings.effective_log_format, settings.log_level)


@asynccontextmanager
async def lifespan(_: FastAPI):
    """Make sure the fixed administrator account exists before the first request."""
    settings.secret("jwt_secret")  # refuse to start without a signing secret
    # The configured database must exist: never start on a new, empty file instead.
    require_existing(settings.database_url)
    log = logging.getLogger("nba")
    try:
        ai_tables = has_table(engine, "ai_generation")
    except SQLAlchemyError:
        ai_tables = False
    log.info(
        "Database %s, profile %s; AI features %s",
        settings.database_backend,
        settings.database_label,
        "available" if ai_tables else "unavailable (no AI tables in this database)",
    )
    if settings.request_threads:
        # No more request threads than pooled connections (see config.request_threads).
        anyio.to_thread.current_default_thread_limiter().total_tokens = settings.request_threads
    if not settings.startup_maintenance:
        log.info("Start-up upkeep skipped (NBA_STARTUP_MAINTENANCE=false)")
    else:
        try:
            with SessionLocal() as db:
                if not startup.run(db):
                    log.info("Start-up upkeep skipped: another instance is running it")
        except SQLAlchemyError:
            log.warning("Database not migrated yet; run `alembic upgrade head`.")
    # Background jobs and the scheduled daily cycle: a worker thread here in a local run,
    # otherwise the separate `python -m app.worker` process (never both by default).
    stop = worker.start_embedded(settings.worker_poll_seconds) if settings.embedded_worker else None
    yield
    if stop:
        stop.set()


# The interactive API reference is a development aid: it is not served outside a local run.
app = FastAPI(
    lifespan=lifespan,
    # Timestamps in every response end in Z: stored instants are UTC (app/core/responses.py).
    default_response_class=UtcJSONResponse,
    title=settings.app_name,
    version="0.1.0",
    description="Explainable, compliance-gated next-best-action engine "
    "for HCP and patient engagement.",
    docs_url="/api/docs" if settings.is_local else None,
    redoc_url=None,
    openapi_url="/api/openapi.json" if settings.is_local else None,
)

ROUTERS = (
    system, auth, invitations, users, nba, people, care, content, governance, me, analytics,
    commercial, insights, plan, integration, ai, ai_diagnostics, products, territories,
    connections, specialties, measures, simulations,
)  # fmt: skip
for module in ROUTERS:
    app.include_router(module.router)
app.include_router(privacy.legal)
app.include_router(privacy.router)
app.include_router(privacy.admin)
app.include_router(users.requests_router)

# One deployable unit: when the frontend has been built, this process serves it too.
FRONTEND_DIST = REPO_ROOT / "frontend" / "dist"

# Innermost: a create request's answer is kept for its Idempotency-Key after every check ran.
app.add_middleware(idempotency.Idempotency, api=app)
http_security.install(app, FRONTEND_DIST / "index.html")
# Request id, timing and metrics cover every other layer.
app.add_middleware(observability.ObservabilityMiddleware)
# Outermost: /api/v1/... is served by the /api/... routes.
app.add_middleware(idempotency.ApiVersion)
read_errors(app)


@app.exception_handler(PoolTimeout)
async def _pool_exhausted(_, exc: PoolTimeout):
    """No database connection came free in time: a short "busy, try again" instead of a 500."""
    observability.METRICS.pool_timeout()
    logging.getLogger("nba.db").warning("Database connection pool exhausted; answered 503")
    return JSONResponse(
        {"detail": {"code": "busy", "message": "The service is busy. Try again in a moment."}},
        status_code=503,
        headers={"Retry-After": "5"},
    )


if (FRONTEND_DIST / "index.html").exists():
    app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str) -> FileResponse:
        """Client-side routes all resolve to the single-page app."""
        if path.startswith("api/"):
            raise HTTPException(404, "Not found")
        return FileResponse(FRONTEND_DIST / "index.html")
