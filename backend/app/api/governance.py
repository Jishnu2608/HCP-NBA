"""Audit log, engine configuration and engine operations."""

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.encoders import jsonable_encoder
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import audit, cycle, history, jobs
from app import backup as demo_backup
from app.analytics import snapshots
from app.api.auth import set_session_cookie
from app.api.deps import require_permission
from app.api.schemas import StrictBody
from app.auth.repository import SqlUserRepository
from app.auth.service import account_out
from app.auth.sessions import sessions
from app.core import institution
from app.core.config import get_settings
from app.core.db import get_db
from app.core.engine_config import DEFAULTS, get_config, set_config, validate_value
from app.core.permissions import Permission
from app.core.responses import UtcJSONResponse as JSONResponse
from app.datagen.generate import GenConfig, generate
from app.models import EngineCycle, Job, ModelVersion, User
from app.services import audit as audit_service

router = APIRouter(prefix="/api", tags=["governance"])

auditors = require_permission(Permission.AUDIT_READ)
configurer = require_permission(Permission.CONFIG_MANAGE)
admin = require_permission(Permission.ENGINE_OPERATE)
model_readers = require_permission(Permission.MODELS_READ)


class BulkSendBody(StrictBody):
    limit: int = Field(default=300, ge=1, le=5000)


RESET_CONFIRMATION = "RESET DEMO DATA"


class ResetBody(StrictBody):
    # The exact phrase, typed by the administrator: a click alone never rebuilds data.
    confirm: str = Field(max_length=32)
    patients: int = Field(default=3000, ge=50, le=20000)
    hcps: int = Field(default=300, ge=12, le=2000)


class ConfigValue(StrictBody):
    value: Any


institution_managers = require_permission(Permission.INSTITUTION_MANAGE)


class DomainSwitch(StrictBody):
    care: bool | None = None
    pharma: bool | None = None


class InstitutionChange(StrictBody):
    domains: DomainSwitch | None = None
    care_data_for_pharma: bool | None = None
    pharma_data_for_care: bool | None = None
    # Why; for turning sharing on, the documented legal, contractual, consent and governance
    # basis. Required for every change.
    reason: str | None = Field(default=None, max_length=500)


@router.get("/audit")
def audit_log(
    action: str | None = Query(None, max_length=48),
    nba_id: int | None = None,
    actor: str | None = Query(None, max_length=254),
    entity_id: str | None = Query(None, max_length=64),
    mine: bool = False,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    user: User = Depends(auditors),
    db: Session = Depends(get_db),
) -> dict:
    """Readers without audit:read:identified (Compliance) get account emails and patient /
    HCP ids masked: what happened, when and by which role, without who it was about."""
    page = audit_service.audit_entries(
        db, user, action=action, nba_id=nba_id, actor=actor, entity_id=entity_id, mine=mine,
        limit=limit, offset=offset,
    )  # fmt: skip
    return page.model_dump()


@router.get("/audit/archive")
def audit_archive(
    table: str = Query("audit_log", pattern=r"^(audit_log|ai_generation|job)$"),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    user: User = Depends(auditors),
    db: Session = Depends(get_db),
) -> dict:
    """History archived by demo rebuilds, newest first. Same readers as the audit log; rows that
    concern a patient show what happened and when, never free text."""
    return jsonable_encoder(
        history.archived_entries(db, user, table=table, limit=limit, offset=offset)
    )


@router.get("/admin/config")
def read_config(_: User = Depends(configurer), db: Session = Depends(get_db)) -> dict:
    return {
        key: {"value": get_config(db, key), "default": default} for key, default in DEFAULTS.items()
    }


@router.put("/admin/config/{key}")
def write_config(
    key: str, body: ConfigValue, user: User = Depends(configurer), db: Session = Depends(get_db)
) -> dict:
    if key not in DEFAULTS:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown setting")
    problem = validate_value(key, body.value)
    if problem:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, {"code": "invalid_setting", "message": problem}
        )
    previous = get_config(db, key)
    set_config(db, key, body.value)
    audit.record(
        db,
        "config_changed",
        "engine_config",
        key,
        actor=user.username,
        actor_role=user.role,
        detail={"previous": previous, "new": body.value},
    )
    db.commit()
    return {"key": key, "value": body.value}


def _busy(exc: "jobs.JobConflict") -> JSONResponse:
    return JSONResponse(
        jsonable_encoder(
            {
                "detail": {
                    "code": "job_active",
                    "message": "Another engine operation is already queued or running.",
                    "job": jobs.job_out(exc.job) if exc.job else None,
                }
            }
        ),
        status_code=status.HTTP_409_CONFLICT,
    )


def _queued(db: Session, kind: str, user: User, params: dict | None = None) -> JSONResponse:
    """Queues an engine job for the worker and answers 202 with it at once; 409 with the
    active job if another engine operation is already queued or running."""
    try:
        job = jobs.submit(db, kind, user, params)
    except jobs.JobConflict as exc:
        return JSONResponse(
            jsonable_encoder(
                {
                    "detail": {
                        "code": "job_active",
                        "message": "Another engine operation is already queued or running.",
                        "job": jobs.job_out(exc.job) if exc.job else None,
                    }
                }
            ),
            status_code=status.HTTP_409_CONFLICT,
        )
    return JSONResponse(
        jsonable_encoder({"job": jobs.job_out(job)}), status_code=status.HTTP_202_ACCEPTED
    )


@router.post("/admin/cycle", status_code=status.HTTP_202_ACCEPTED)
def run_cycle(
    retrain: bool = False, user: User = Depends(admin), db: Session = Depends(get_db)
) -> JSONResponse:
    """Queues a cycle (catch the synthetic population up to today, refresh features,
    regenerate recommendations and drafts, publish summaries). The worker runs it; poll
    GET /api/admin/jobs/{id}. Its `result` is what this endpoint used to return:
    {cycle_id, as_of_date, stats}."""
    return _queued(db, "cycle", user, {"retrain": retrain})


@router.get("/admin/jobs")
def list_jobs(_: User = Depends(admin), db: Session = Depends(get_db)) -> list[dict]:
    rows = db.scalars(select(Job).order_by(Job.id.desc()).limit(20))
    return [jobs.job_out(j) for j in rows]


@router.get("/admin/jobs/{job_id}")
def get_job(job_id: int, _: User = Depends(admin), db: Session = Depends(get_db)) -> dict:
    job = db.get(Job, job_id)
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Job not found")
    return jobs.job_out(job)


@router.get("/admin/cycles")
def list_cycles(_: User = Depends(admin), db: Session = Depends(get_db)) -> list[dict]:
    rows = db.scalars(select(EngineCycle).order_by(EngineCycle.id.desc()).limit(20))
    return [
        {
            "id": c.id,
            "as_of_date": c.as_of_date,
            "started_ts": c.started_ts,
            "finished_ts": c.finished_ts,
            "stats": c.stats,
        }
        for c in rows
    ]


@router.get("/admin/models")
def list_models(_: User = Depends(model_readers), db: Session = Depends(get_db)) -> list[dict]:
    rows = db.scalars(select(ModelVersion).order_by(ModelVersion.name, ModelVersion.version.desc()))
    return [
        {
            "name": m.name,
            "version": m.version,
            "algorithm": m.algorithm,
            "trained_ts": m.trained_ts,
            "as_of_date": m.as_of_date,
            "is_active": m.is_active,
            "metrics": m.metrics,
            "features": m.features,
        }
        for m in rows
    ]


@router.post("/admin/play-out", status_code=status.HTTP_202_ACCEPTED)
def play_out(user: User = Depends(admin), db: Session = Depends(get_db)) -> JSONResponse:
    """Queues a play-out: simulated people respond now to what was sent to them, their own
    refills are caught up to today, and the engine runs again (the date is never moved).
    The job's `result` is {as_of_date, responses, cycle_id, cycle}."""
    return _queued(db, "play_out", user)


def _reset_refused(code: str, message: str, status_code: int = 403) -> JSONResponse:
    return JSONResponse({"detail": {"code": code, "message": message}}, status_code=status_code)


@router.get("/admin/reset")
def reset_status(_: User = Depends(admin)) -> dict:
    """Whether a demo rebuild is possible here, and the confirmation phrase it needs."""
    allowed, reason = get_settings().demo_reset_allowed
    return {"allowed": allowed, "reason": reason or None, "confirmation": RESET_CONFIRMATION}


@router.post("/admin/reset")
def reset_demo(
    request: Request,
    body: ResetBody,
    user: User = Depends(admin),
    db: Session = Depends(get_db),
) -> JSONResponse:
    """Throw the synthetic demo data away and rebuild it. Allowed only in a local demo
    environment that enables it explicitly, with the typed confirmation phrase. A backup is
    taken first; audit, AI generation and job history is archived unchanged (app/history.py);
    registered accounts, invitations and the security audit trail are carried across; every
    session ends (account ids may change), and the caller gets a new one."""
    allowed, reason = get_settings().demo_reset_allowed
    if not allowed:
        audit.record(
            db, "demo_reset_refused", "engine_cycle", "-", actor=user.username,
            actor_role=user.role, reason="not_allowed_here",
        )  # fmt: skip
        db.commit()
        return _reset_refused("reset_not_allowed", reason)
    if body.confirm != RESET_CONFIRMATION:
        return _reset_refused(
            "confirmation_required", f"Type {RESET_CONFIRMATION} to confirm.", status_code=422
        )
    actor_email = user.email
    try:
        lock_id = jobs.acquire(db, "reset", user)
    except jobs.JobConflict as exc:
        return _busy(exc)
    try:
        backup_file = demo_backup.before_reset(db)
    except Exception as exc:  # noqa: BLE001 - no backup, no reset
        jobs.release(db, lock_id, ok=False)
        logging.getLogger("nba").error("Backup before reset failed: %s", type(exc).__name__)
        return _reset_refused(
            "backup_failed", "The backup before the reset failed, so nothing was changed.", 503
        )
    reset_id = history.new_reset_id()
    try:
        from app.core import institution

        generate(
            db,
            GenConfig(
                n_patients=body.patients,
                n_hcps=body.hcps,
                domains_off=institution.disabled_domains(db),
            ),
            reset_id=reset_id,
        )
        result = cycle.run(db, retrain=True)
        db.commit()
    except BaseException:
        db.rollback()
        jobs.release(db, lock_id, ok=False)
        raise
    archived = db.info.pop("archived_history", {})
    # The rebuild emptied the job table, lock row included: nothing is left to release.
    snapshots.publish_safely(db, result.cycle.id)
    audit.record(
        db,
        "demo_reset",
        "engine_cycle",
        result.cycle.id,
        actor=user.username,
        actor_role=user.role,
        detail={
            "patients": body.patients, "hcps": body.hcps, "reset_id": reset_id,
            "archived": archived, "backup": backup_file,
        },
    )  # fmt: skip
    # The rebuild re-creates every account row, so the caller's session is re-issued.
    me = SqlUserRepository(db).get_by_email(actor_email)
    token = sessions.issue(db, me, request.headers.get("user-agent"))
    db.commit()
    response = JSONResponse(
        jsonable_encoder(
            {
                "as_of_date": result.cycle.as_of_date,
                "cycle_id": result.cycle.id,
                "stats": result.stats,
                "reset_id": reset_id,
                "archived": archived,
                "backup": backup_file,
                "user": account_out(me, db),
            }
        )
    )
    set_session_cookie(response, token)
    return response


@router.get("/admin/bulk-send/preview")
def bulk_send_preview(
    limit: int = Query(default=300, ge=1, le=5000),
    _: User = Depends(admin),
    db: Session = Depends(get_db),
) -> dict:
    """What "Send top N" would send now (count, patients, HCPs), shown before the administrator
    confirms. Reads only; the job selects with the same query."""
    return jobs.bulk_send_preview(db, limit)


@router.post("/admin/bulk-send", status_code=status.HTTP_202_ACCEPTED)
def bulk_send(
    body: BulkSendBody | None = None, user: User = Depends(admin), db: Session = Depends(get_db)
) -> JSONResponse:
    """Demo shortcut: approve and send the highest-priority ready recommendations in one go.
    Queued for the worker (202 with the job); its `result` is {considered, sent,
    blocked_at_send}. Each one still goes through the same gate re-check and audit trail as a
    manual approval."""
    body = body or BulkSendBody()
    return _queued(db, "bulk_send", user, {"limit": body.limit})


# --- Institution settings (BIZ-03) -----------------------------------------------------------


@router.get("/admin/institution")
def institution_settings(
    _: User = Depends(institution_managers), db: Session = Depends(get_db)
) -> dict:
    """Enabled domains and data sharing between them, with who last changed each and why."""
    return institution.view(db)


@router.put("/admin/institution")
def change_institution_settings(
    body: InstitutionChange,
    user: User = Depends(institution_managers),
    db: Session = Depends(get_db),
) -> dict:
    changes: dict[str, Any] = {
        k: v
        for k, v in (("care_data_for_pharma", body.care_data_for_pharma),
                     ("pharma_data_for_care", body.pharma_data_for_care))
        if v is not None
    }  # fmt: skip
    if body.domains is not None:
        changes["domains"] = {k: v for k, v in body.domains.model_dump().items() if v is not None}
    result = institution.update(db, user, changes, body.reason)
    db.commit()
    return result
