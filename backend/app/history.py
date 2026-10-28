"""Protected history across a demo rebuild (audit FULL_AUDIT_v1, P1-02).

`archive_history` copies every row of the protected tables into `history_archive` unchanged
(every column, the original id) under one reset id, inside the caller's transaction, before the
synthetic data is replaced. Nothing is archived twice for the same reset id, and a database
that holds protected rows but has no archive table cannot be rebuilt at all (fail closed): the
rebuild never silently drops history.

`archived_entries` is the read side for auditors: structural fields always, free text only where
the row does not concern a patient (patient PII rules, Master_Build rule 69, apply to archived
rows too; the archived patient record may no longer exist to decide who may see it). Readers
without `audit:read:identified` get the same masking as the live audit (`serializers.redact`:
emails and patient / HCP ids masked anywhere in the entity id, actor, reason and detail).
"""

import uuid

from fastapi.encoders import jsonable_encoder
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core import history_guard, pii
from app.core.db import has_table, present_tables
from app.core.permissions import Permission, can
from app.models import AiGeneration, AuditLog, HistoryArchive, Job, User
from app.services.errors import Forbidden
from app.services.serializers import redact

# Tables whose rows are history, never demo data. Order: audit first.
PROTECTED = (AuditLog, AiGeneration, Job)
CHUNK = 2000
MAX_LIMIT = 500


class HistoryNotProtected(RuntimeError):
    """The database holds history but no archive table: a rebuild would lose it."""


def new_reset_id() -> str:
    return uuid.uuid4().hex


def _row(model, obj) -> dict:
    return jsonable_encoder({c.name: getattr(obj, c.name) for c in model.__table__.columns})


def archive_history(db: Session, reset_id: str) -> dict[str, int]:
    """Copies all protected rows into the archive. Returns rows archived per table."""
    tables = {t.name for t in present_tables(db)}
    protected = [m for m in PROTECTED if m.__tablename__ in tables]
    holding = {m.__tablename__: db.scalar(select(func.count()).select_from(m)) for m in protected}
    if not has_table(db, HistoryArchive.__tablename__):
        if any(holding.values()):
            raise HistoryNotProtected(
                "This database has audit or job history but no history_archive table. Apply "
                "the migrations (alembic upgrade head) before rebuilding the demo data."
            )
        return {}
    if db.scalar(select(func.count()).where(HistoryArchive.reset_id == reset_id)):
        return {}  # already archived for this reset (idempotent)
    counts: dict[str, int] = {}
    for model in protected:
        n, last = 0, 0
        while True:
            rows = db.scalars(
                select(model).where(model.id > last).order_by(model.id).limit(CHUNK)
            ).all()
            if not rows:
                break
            db.add_all(
                HistoryArchive(
                    reset_id=reset_id,
                    table_name=model.__tablename__,
                    original_id=r.id,
                    row=_row(model, r),
                )
                for r in rows
            )
            n, last = n + len(rows), rows[-1].id
            db.flush()
        counts[model.__tablename__] = n
    history_guard.mark_archived(db)
    return counts


def _concerns_patient(row: dict) -> bool:
    detail = row.get("detail") or {}
    return (
        row.get("entity_type") == "patient"
        or row.get("actor_role") in pii.PATIENT_ROLES
        or (isinstance(detail, dict) and any("patient" in str(k) for k in detail))
    )


def archived_entries(
    db: Session, user: User, *, table: str = "audit_log", limit: int = 100, offset: int = 0
) -> dict:
    """Archived rows of one protected table, newest first, minimised for the reader."""
    if not can(user, Permission.AUDIT_READ):
        raise Forbidden("Your account cannot read the audit log.")
    if table not in {m.__tablename__ for m in PROTECTED}:
        raise Forbidden("Not an archived table.")
    if not has_table(db, HistoryArchive.__tablename__):
        return {"total": 0, "items": [], "available": False}
    identified = can(user, Permission.AUDIT_READ_IDENTIFIED)
    where = HistoryArchive.table_name == table
    total = db.scalar(select(func.count()).select_from(HistoryArchive).where(where))
    rows = db.scalars(
        select(HistoryArchive)
        .where(where)
        .order_by(HistoryArchive.id.desc())
        .limit(max(1, min(limit, MAX_LIMIT)))
        .offset(max(0, offset))
    ).all()
    items = []
    for a in rows:
        data = a.row or {}
        item = {
            "reset_id": a.reset_id,
            "archived_at": a.archived_at,
            "original_id": a.original_id,
        }
        if table == "audit_log":
            actor = data.get("actor")
            if data.get("actor_role") in pii.PATIENT_ROLES or (actor and not identified):
                actor = pii.mask_email(actor) if actor and "@" in actor else actor
            item |= {
                "ts": data.get("ts"),
                "action": data.get("action"),
                "entity_type": data.get("entity_type"),
                "entity_id": data.get("entity_id") if identified else None,
                "actor": actor,
                "actor_role": data.get("actor_role"),
                "compliance_ok": data.get("compliance_ok"),
                "consent_ok": data.get("consent_ok"),
            }
            if _concerns_patient(data):
                item["withheld"] = True
            else:
                item |= {"reason": data.get("reason"), "detail": data.get("detail")}
            if not identified:
                for key in ("actor", "reason", "detail"):
                    if key in item:
                        item[key] = redact(item[key])
        else:
            keep = ("operation", "status", "failure", "mode", "kind", "requested_at",
                    "finished_at", "started_at", "duration_ms", "provider", "model")  # fmt: skip
            item |= {k: data[k] for k in keep if k in data}
        items.append(item)
    return {"total": total, "items": items, "available": True}
