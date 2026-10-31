"""The governed CRM hand-off feed (integration/crm.py): field map, JSON and CSV export."""

from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app import audit
from app.api.deps import require_permission
from app.core import clock
from app.core.db import get_db
from app.core.permissions import Permission
from app.integration import crm
from app.models import User

router = APIRouter(prefix="/api/integration/crm", tags=["integration"])

exporters = require_permission(Permission.HANDOFF_EXPORT)


@router.get("/field-map")
def field_map(_: User = Depends(exporters)) -> dict:
    return {
        "fields": crm.field_map(),
        "statuses": list(crm.HANDED_OFF),
        # The HCP-work feed (?feed=hcp_work): requests, follow-ups and meetings.
        "hcp_work_fields": crm.field_map(crm.HCP_WORK_FIELDS),
        "hcp_work_statuses": list(crm.HCP_WORK_STATUSES),
        "max_rows": crm.MAX_ROWS,
        "max_range_days": crm.MAX_RANGE_DAYS,
        "default_range_days": crm.DEFAULT_RANGE_DAYS,
    }


@router.get("/records", response_model=None)
def export_records(
    target_type: str | None = Query(None, max_length=8),
    record_status: str | None = Query(None, alias="status", max_length=16),
    since: date | None = None,
    until: date | None = None,
    limit: int = Query(1000),
    format: Literal["json", "csv"] = "json",
    feed: Literal["recommendations", "hcp_work"] = "recommendations",
    user: User = Depends(exporters),
    db: Session = Depends(get_db),
) -> dict | Response:
    """Approved recommendations in the reader's scope, with delivery, outcome and what the HCP
    did next; or, with `feed=hcp_work`, the HCP requests, follow-ups and meetings. Read-only;
    every call is audited (parameters and row count, never the rows)."""
    today = clock.get_today(db)
    try:
        params = crm.validate(target_type, record_status, since, until, limit, today, feed)
    except crm.ExportError as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, {"code": "invalid_export", "message": str(exc)}
        ) from exc
    work = params.feed == "hcp_work"
    rows = crm.hcp_work_records(db, user, params) if work else crm.records(db, user, params)
    audit.record(
        db,
        "crm_export",
        "integration",
        "crm",
        actor=user.username,
        actor_role=user.role,
        detail={
            "format": format,
            "feed": params.feed,
            "target_type": params.target_type,
            "status": params.status,
            "since": params.since.isoformat(),
            "until": params.until.isoformat(),
            "limit": params.limit,
            "rows": len(rows),
        },
    )
    db.commit()
    if format == "csv":
        return Response(
            crm.to_csv(rows, crm.HCP_WORK_FIELD_NAMES if work else crm.FIELD_NAMES),
            media_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": (
                    f'attachment; filename="nba-handoff-{"hcp-work-" if work else ""}'
                    f'{params.since}-{params.until}.csv"'
                )
            },
        )
    return {
        "since": params.since,
        "until": params.until,
        "count": len(rows),
        "truncated": len(rows) == params.limit,
        "feed": params.feed,
        "fields": crm.HCP_WORK_FIELD_NAMES if work else crm.FIELD_NAMES,
        "records": rows,
    }
