"""The hospital's clearance of care content (BIZ-11, owner decision 2026-10-31).

Patient education and outreach content is distributed only where the hospital's clinical,
legal and governance body has cleared it for the patient's country or region. It is separate
from MLR approval: an MLR decision never clears care content, and a clearance never stands in
for one. For the POC an administrator records the hospital body's decision
(`care:clearance:record`), naming the authority and its reference; a clearance is revoked,
never edited, and every change is audited.
"""

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import audit
from app.core import jurisdiction
from app.models import CareClearance, Content, User
from app.models.enums import TargetType
from app.models.tables import utcnow


def _error(code: str, message: str, http: int = status.HTTP_422_UNPROCESSABLE_CONTENT):
    return HTTPException(http, {"code": code, "message": message})


def of(db: Session, content_id: str) -> list[CareClearance]:
    return list(
        db.scalars(
            select(CareClearance)
            .where(CareClearance.content_id == content_id)
            .order_by(CareClearance.id)
        )
    )


def clearance_out(c: CareClearance) -> dict:
    code = jurisdiction.jurisdiction_code(c.country, c.region)
    return {
        "id": c.id,
        "jurisdiction": code,
        "jurisdiction_label": jurisdiction.jurisdiction_label(code),
        "decision": c.decision,
        "authority": c.authority,
        "reference": c.reference,
        "recorded_at": c.recorded_at,
        "revoked_at": c.revoked_at,
        "active": c.decision == "cleared" and c.revoked_at is None,
    }


def record(
    db: Session, user: User, c: Content, place: str, authority: str, reference: str | None
) -> CareClearance:
    """Records the hospital body's clearance of this version for a country or region."""
    if c.audience != TargetType.PATIENT:
        raise _error("not_care_content", "Only patient content is cleared by the hospital.")
    parsed = jurisdiction.parse_jurisdiction(place)
    if parsed is None:
        raise _error("invalid_field", "Choose a country or a region.")
    authority = (authority or "").strip()
    if len(authority) < 3 or len(authority) > 200:
        raise _error("invalid_field", "Name the hospital body that cleared it.")
    reference = (reference or "").strip()[:200] or None
    if not reference:
        raise _error("reference_required", "Record the reference of the hospital's decision.")
    country, region = parsed
    for existing in of(db, c.content_id):
        same = (existing.country, existing.region) == (country, region)
        if same and existing.revoked_at is None and existing.decision == "cleared":
            raise _error("already_cleared", "This place is already cleared.", 409)
    row = CareClearance(
        content_id=c.content_id, country=country, region=region, decision="cleared",
        authority=authority, reference=reference, recorded_by_user_id=user.id,
    )  # fmt: skip
    db.add(row)
    db.flush()
    db.expire(c, ["care_clearances"])  # view-only: reload so this request's gates and reply see it
    audit.record(
        db, "care_clearance_recorded", "content", c.content_id, actor=user.username,
        actor_role=user.role, reason=reference,
        detail={"clearance_id": row.id, "jurisdiction": place, "authority": authority,
                "version": c.version},
    )  # fmt: skip
    return row


def revoke(db: Session, user: User, c: Content, row: CareClearance, reason: str | None) -> None:
    reason = (reason or "").strip()
    if len(reason) < 10:
        raise _error(
            "reason_required", "Say why the clearance is revoked (at least 10 characters)."
        )
    if row.revoked_at is not None:
        raise _error("already_revoked", "This clearance is already revoked.", 409)
    row.revoked_at, row.revoked_by_user_id = utcnow(), user.id
    db.flush()
    db.expire(c, ["care_clearances"])
    stopped = hold_back_uncleared(db, user, c)
    audit.record(
        db, "care_clearance_revoked", "content", c.content_id, actor=user.username,
        actor_role=user.role, reason=reason,
        detail={"clearance_id": row.id,
                "jurisdiction": jurisdiction.jurisdiction_code(row.country, row.region),
                "recommendations_blocked": stopped},
    )  # fmt: skip


def hold_back_uncleared(db: Session, user: User, c: Content) -> list[int]:
    """Open recommendations delivering this content are checked again at once when a clearance
    is revoked (care audit F-03), as when MLR withdraws content: one whose patient's place is no
    longer cleared is blocked with the reason, so nobody is shown it as ready. A care manager
    may check it again once the hospital clears it (F-04)."""
    from app.models import Nba
    from app.models.enums import NbaStatus
    from app.nba import gates
    from app.nba.revalidate import current_failures_many

    rows = list(
        db.scalars(
            select(Nba).where(
                Nba.content_id == c.content_id,
                Nba.status.in_((NbaStatus.READY_FOR_REVIEW, NbaStatus.APPROVED)),
            )
        )
    )
    failures = current_failures_many(db, rows, include_frequency=False)
    stopped = []
    for nba in rows:
        found = [f for f in failures.get(nba.id, []) if f == gates.CARE_CLEARANCE_MISSING]
        if not found:
            continue
        nba.status, nba.block_reason = NbaStatus.BLOCKED, gates.describe(found)
        audit.record(
            db, "nba_blocked_at_review", "nba", nba.id, nba_id=nba.id, actor=user.username,
            actor_role=user.role, compliance_ok=False, reason=nba.block_reason,
            detail={"gate_failures": found, "cause": "care_clearance_revoked"},
        )  # fmt: skip
        stopped.append(nba.id)
    return stopped
