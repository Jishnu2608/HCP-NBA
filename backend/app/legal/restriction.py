"""Restriction of processing (product enhancement F8; owner decision 2026-11-07).

A restriction is a state of the patient's record, never a preference and never a deletion.
While it is active:

- kept: the record itself; the care team may still read it; audit and retention continue;
  the patient's own access, export and requests continue;
- stopped: the engine (no new recommendations; open ones fail the send re-check with
  `processing_restricted`), outreach of any kind (manual, bulk, scheduled), missed check-in
  reminders, AI context about the patient, population analytics and model learning
  (population-wide loads leave the patient out), and data exports for third parties.

Only a person with `privacy:manage` starts or lifts it, each with a reason, audited.
"""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import audit
from app.auth.errors import AuthError
from app.models import ProcessingRestriction, User
from app.models.tables import utcnow

GATE = "processing_restricted"


def restricted_ids(db: Session) -> set[str]:
    from app.core.db import has_table

    if not has_table(db, "processing_restriction"):
        return set()
    return set(
        db.scalars(
            select(ProcessingRestriction.patient_id).where(ProcessingRestriction.active.is_(True))
        )
    )


def is_restricted(db: Session, subject_type: str, subject_id: str | None) -> bool:
    if not subject_id or str(subject_type).lower() != "patient":
        return False
    return subject_id in restricted_ids(db)


def active(db: Session, patient_id: str) -> ProcessingRestriction | None:
    return db.scalar(
        select(ProcessingRestriction).where(
            ProcessingRestriction.patient_id == patient_id, ProcessingRestriction.active.is_(True)
        )
    )


def start(
    db: Session, actor: User, patient_id: str, reason: str, request_id: int | None = None
) -> ProcessingRestriction:
    reason = (reason or "").strip()
    if len(reason) < 5:
        raise AuthError(422, "reason_required", "Record why processing is restricted.")
    if active(db, patient_id) is not None:
        raise AuthError(409, "already_restricted", "Processing is already restricted.")
    row = ProcessingRestriction(
        patient_id=patient_id, request_id=request_id, reason=reason[:500], active=True,
        started_by_user_id=actor.id, started_at=utcnow(),
    )  # fmt: skip
    db.add(row)
    db.flush()
    expired = _stop_open_work(db, actor, patient_id)
    audit.record(
        db, "processing_restricted", "patient", patient_id, actor=actor.username,
        actor_role=actor.role,
        detail={"request_id": request_id, "recommendations_expired": expired},
    )  # fmt: skip
    return row


def lift(db: Session, actor: User, patient_id: str, reason: str) -> ProcessingRestriction:
    row = active(db, patient_id)
    if row is None:
        raise AuthError(409, "not_restricted", "Processing is not restricted.")
    reason = (reason or "").strip()
    if len(reason) < 5:
        raise AuthError(422, "reason_required", "Record why the restriction is lifted.")
    row.active, row.lifted_at, row.lifted_by_user_id = False, utcnow(), actor.id
    row.lift_reason = reason[:500]
    audit.record(
        db, "processing_restriction_lifted", "patient", patient_id, actor=actor.username,
        actor_role=actor.role, detail={"restriction_id": row.id},
    )  # fmt: skip
    return row


def _stop_open_work(db: Session, actor: User, patient_id: str) -> int:
    """Open recommendations for the patient end now; pending reminders are cancelled."""
    from app.clinical import reminders
    from app.models import Nba
    from app.models.enums import NbaStatus, TargetType

    open_statuses = (NbaStatus.GENERATED, NbaStatus.READY_FOR_REVIEW, NbaStatus.APPROVED)
    rows = db.scalars(
        select(Nba).where(
            Nba.target_type == TargetType.PATIENT,
            Nba.target_id == patient_id,
            Nba.status.in_(open_statuses),
        )
    ).all()
    for n in rows:
        n.status = NbaStatus.EXPIRED
    reminders.cancel_pending(db, patient_id, "restricted")
    return len(rows)


def out(row: ProcessingRestriction | None) -> dict | None:
    if row is None:
        return None
    return {
        "id": row.id, "active": row.active, "reason": row.reason, "started_at": row.started_at,
        "lifted_at": row.lifted_at, "request_id": row.request_id,
    }  # fmt: skip
