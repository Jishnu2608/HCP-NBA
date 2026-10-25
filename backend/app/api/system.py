from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import require_permission
from app.core.clock import get_today
from app.core.config import get_settings
from app.core.db import get_db, has_table, present_tables
from app.core.permissions import Permission
from app.models import User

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
