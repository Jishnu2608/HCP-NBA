"""Bulk approve-and-send for a reviewer's own queue (care managers and representatives).

Selecting several recommendations never bypasses what one approval checks. Each item, in turn:
the reviewer's scope and review right, its current status, every safeguard again (consent, MLR
approval and validity, clearance, place, therapy still active), and the patient's or HCP's
contact limits as they stand after the items already sent in this batch. Contact limits are the
person's, shared by all their recommendations (a patient has one per therapy), so two selected
therapies of one patient never both go out when the limits allow one: the second is left
waiting for review with the next allowed day, never blocked or discarded.

Items are independent: each runs in its own savepoint, so one failure leaves the others as
they are. Per-person locks (PostgreSQL) stop two batches from passing the same contact limit
together. A batch is capped (`bulk_max_items`) and idempotent: the same key from the same
account returns the first result instead of acting twice.
"""

from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import audit
from app.core import clock, ratelimit, rbac
from app.core.config import get_settings
from app.engagement import delivery
from app.models import AuditLog, Nba, User
from app.models.enums import NbaStatus
from app.models.tables import utcnow
from app.nba import gates
from app.nba.revalidate import current_failures, next_allowed
from app.services import recommendations
from app.services.errors import Forbidden, NotFound

DONE = (NbaStatus.SENT, NbaStatus.RESPONDED)


class BulkError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _previous(db: Session, user: User, key: str) -> dict | None:
    since = utcnow() - timedelta(hours=24)
    row = db.scalar(
        select(AuditLog)
        .where(
            AuditLog.action == "nba_bulk_processed",
            AuditLog.actor_user_id == user.id,
            AuditLog.ts >= since,
            AuditLog.entity_id == key[:32],
        )
        .order_by(AuditLog.id.desc())
    )
    return (row.detail or {}).get("result") if row else None


def _result(nba_id: int, outcome: str, reason: str, **extra) -> dict:
    return {"id": nba_id, "outcome": outcome, "reason": reason, **extra}


def run(db: Session, user: User, ids: list[int], key: str) -> dict:
    """Approves and sends the selected recommendations one by one. Returns per-item outcomes:
    completed, skipped (contact limit, not yet due, not ready), blocked (a safeguard), failed,
    or already_processed."""
    limit = get_settings().bulk_max_items
    ids = list(dict.fromkeys(ids))
    if not ids:
        raise BulkError("invalid_field", "Select at least one recommendation.")
    if len(ids) > limit:
        raise BulkError("too_many", f"Select at most {limit} recommendations at a time.")
    previous = _previous(db, user, key)
    if previous is not None:
        return previous | {"replayed": True}
    today = clock.get_today(db)
    results = []
    for nba_id in ids:
        try:
            nba = recommendations.scoped_recommendation(db, user, nba_id)
        except (Forbidden, NotFound):
            nba = None
        # Outside the reviewer's scope or review right: reported the same as missing.
        if nba is None or not rbac.can_review(user, nba):
            results.append(_result(nba_id, "skipped", "Not available to you."))
            continue
        if nba.status in DONE:
            results.append(_result(nba_id, "already_processed", "Already sent."))
            continue
        if nba.status not in (NbaStatus.READY_FOR_REVIEW, NbaStatus.APPROVED):
            results.append(_result(nba_id, "skipped", f"Status is {nba.status}."))
            continue
        if nba.scheduled_for and nba.scheduled_for > today:
            results.append(
                _result(nba_id, "skipped", f"Scheduled for {nba.scheduled_for.isoformat()}.")
            )
            continue
        # One person at a time: contact limits are the person's, across every recommendation.
        ratelimit.lock(db, "contact", f"{nba.target_type}:{nba.target_id}")
        results.append(_one(db, user, nba, today))
    result = {
        "results": results,
        "completed": sum(r["outcome"] == "completed" for r in results),
        "skipped": sum(r["outcome"] in ("skipped", "already_processed") for r in results),
        "blocked": sum(r["outcome"] == "blocked" for r in results),
        "failed": sum(r["outcome"] == "failed" for r in results),
    }
    audit.record(
        db, "nba_bulk_processed", "bulk", key[:32], actor=user.username, actor_role=user.role,
        actor_user_id=user.id, detail={"count": len(ids), "result": result},
    )  # fmt: skip
    db.commit()
    return result


def approve_and_send(db: Session, user: User, nba: Nba, today) -> dict:
    """One item exactly as bulk approve-and-send treats it: every safeguard re-checked, the
    contact-limit deferral, approval, then the real send path with its own last check. Used by
    the forward simulation's sandbox review policies (F10); the caller has checked review
    right and status."""
    return _one(db, user, nba, today)


def _one(db: Session, user: User, nba: Nba, today) -> dict:
    savepoint = db.begin_nested()
    try:
        failures = current_failures(db, nba)
        if failures and all(f in gates.FREQUENCY_CODES for f in failures):
            # Contact limits only: left as it is for later, with the next allowed day.
            savepoint.rollback()
            nxt = next_allowed(db, nba, today)
            return _result(
                nba.id, "skipped", "Contact limit reached for this person.",
                next_allowed=nxt.isoformat() if nxt else None,
            )  # fmt: skip
        if failures:
            nba.status, nba.block_reason = NbaStatus.BLOCKED, gates.describe(failures)
            audit.record(
                db, "nba_blocked_at_review", "nba", nba.id, nba_id=nba.id,
                actor=user.username, actor_role=user.role,
                compliance_ok=gates.compliance_ok(failures), consent_ok=gates.consent_ok(failures),
                reason=nba.block_reason, detail={"gate_failures": failures, "bulk": True},
            )  # fmt: skip
            savepoint.commit()
            return _result(nba.id, "blocked", nba.block_reason)
        if nba.status == NbaStatus.READY_FOR_REVIEW:
            nba.status = NbaStatus.APPROVED
            nba.reviewed_by_user_id, nba.reviewed_ts = user.id, utcnow()
            audit.record(
                db, "nba_approved", "nba", nba.id, nba_id=nba.id, actor=user.username,
                actor_role=user.role, compliance_ok=True, consent_ok=True,
                reason="Bulk approval after gate re-check", detail={"bulk": True},
            )  # fmt: skip
        delivery.send(db, nba, user)
        savepoint.commit()
        return _result(nba.id, "completed", "Approved and sent.")
    except delivery.SendBlocked as exc:
        savepoint.commit()  # the block itself is recorded
        return _result(nba.id, "blocked", str(exc))
    except Exception:  # noqa: BLE001 - one item's failure never stops the batch
        savepoint.rollback()
        return _result(nba.id, "failed", "Could not be processed; nothing was sent.")
