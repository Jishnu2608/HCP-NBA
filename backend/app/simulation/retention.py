"""Retention reminders for projections (F10, owner decision D2).

Results are kept until an administrator deletes them; nothing is deleted automatically. A
finished projection (succeeded, failed, interrupted or cancelled) gets a reminder when it is
90 days old, then every 30 days while it is kept. The worker's pass (`process`) is idempotent:
`retention_reminders` counts the periods already reminded, so a pass that runs every few
seconds, or after the worker was down for months, issues at most one reminder for the current
period. Each reminder is audited (no patient data) and shows as a notice to the accounts that
hold `engine:operate` (the Engine badge, `api/me.py`) until one of them keeps the projection
(`acknowledge`) or deletes it. A reminder never starts, changes or deletes a projection.
"""

from datetime import datetime, timedelta

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app import audit
from app.models import SimulationRun
from app.models.tables import utcnow

FIRST_DAYS = 90
REPEAT_DAYS = 30
FINISHED = ("succeeded", "failed", "interrupted", "cancelled")


def periods_due(created_at: datetime, now: datetime) -> int:
    """How many reminders a run of this age should have had: 0 before 90 days, then one more
    every 30 days."""
    age = now - created_at
    if age < timedelta(days=FIRST_DAYS):
        return 0
    return 1 + (age - timedelta(days=FIRST_DAYS)) // timedelta(days=REPEAT_DAYS)


def process(db: Session, now: datetime | None = None) -> int:
    """Issues the reminders that are due. Returns how many. Caller commits."""
    now = now or utcnow()
    issued = 0
    cutoff = now - timedelta(days=FIRST_DAYS)
    for run in db.scalars(
        select(SimulationRun).where(
            SimulationRun.status.in_(FINISHED), SimulationRun.created_at <= cutoff
        )
    ):
        due = periods_due(run.created_at, now)
        if due <= (run.retention_reminders or 0):
            continue
        run.retention_reminders = due
        run.last_retention_reminder_at = now
        audit.record(
            db,
            "simulation_retention_reminder",
            "simulation_run",
            run.id,
            detail={"reminder": due, "age_days": (now - run.created_at).days},
        )
        issued += 1
    db.flush()
    return issued


def needs_attention(run: SimulationRun) -> bool:
    """A reminder was issued and nobody has kept or deleted the projection since."""
    return run.last_retention_reminder_at is not None and (
        run.retention_acknowledged_at is None
        or run.retention_acknowledged_at < run.last_retention_reminder_at
    )


def open_reminders(db: Session) -> int:
    return len(
        db.scalars(
            select(SimulationRun.id).where(
                SimulationRun.last_retention_reminder_at.is_not(None),
                or_(
                    SimulationRun.retention_acknowledged_at.is_(None),
                    SimulationRun.retention_acknowledged_at
                    < SimulationRun.last_retention_reminder_at,
                ),
            )
        ).all()
    )


def acknowledge(db: Session, run: SimulationRun, user) -> None:
    """An administrator keeps the projection for now; the next period reminds again."""
    run.retention_acknowledged_at = utcnow()
    audit.record(
        db,
        "simulation_retention_kept",
        "simulation_run",
        run.id,
        actor=user.username,
        actor_role=user.role,
        actor_user_id=user.id,
        detail={"reminder": run.retention_reminders},
    )
    db.commit()
