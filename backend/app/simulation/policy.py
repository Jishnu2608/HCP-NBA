"""Sandbox review policies of a forward simulation (F10, phase 3; owner decision D8).

There are no people in a sandbox, so approval of recommendations is a declared policy. It
applies to NBA recommendations only: MLR content is never approved or rejected here, and only
content already approved and valid on the simulated day passes the re-check. Every item goes
through `nba.bulk.approve_and_send`: every safeguard re-checked (consent, MLR approval and
validity, clearance, place, therapy, restriction), the contact-limit deferral, approval, then
the real send path (`engagement.delivery.send`) with its own last check.

- `none`: nothing is reviewed or sent.
- `approve_all_eligible`: every due recommendation ready for review (or approved, not sent)
  is processed, highest priority first.
- `capacity_limited`: each eligible active reviewer (slot) has a daily allowance, one per
  person across all their queues, therapies and recommendations. A recommendation goes to the
  reviewer who owns the patient or HCP; work nobody owns goes to a shared queue, taken by the
  first reviewer with allowance left who may act on it. Every processed item uses one review,
  whatever its outcome. What is left over waits for the next day.

Who may act on a recommendation is decided exactly as in the application: it must be visible
to the reviewer (`rbac.nba_filter`, so a care manager sees assigned patients only) and they
must hold its review right (`rbac.can_review`).
"""

from collections import Counter

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core import rbac
from app.models import CareManagerPatient, Nba, RepHcp, User
from app.models.enums import NbaStatus, TargetType
from app.nba import bulk


def _owners(db: Session) -> dict[tuple[str, str], list[int]]:
    owners: dict[tuple[str, str], list[int]] = {}
    for uid, pid in db.execute(
        select(CareManagerPatient.care_manager_user_id, CareManagerPatient.patient_id)
    ):
        owners.setdefault((TargetType.PATIENT, pid), []).append(uid)
    for uid, hid in db.execute(select(RepHcp.rep_user_id, RepHcp.hcp_id)):
        owners.setdefault((TargetType.HCP, hid), []).append(uid)
    return {k: sorted(v) for k, v in owners.items()}


def due(db: Session, today) -> list[Nba]:
    return list(
        db.scalars(
            select(Nba)
            .where(
                Nba.status.in_((NbaStatus.READY_FOR_REVIEW, NbaStatus.APPROVED)),
                or_(Nba.scheduled_for.is_(None), Nba.scheduled_for <= today),
            )
            .order_by(Nba.priority.desc(), Nba.score.desc(), Nba.id)
        )
    )


def apply(
    db: Session, today, policy: str, slots: dict[str, list[int]], staffing: dict[str, int],
    capacity: dict[str, int] | None,
) -> Counter:  # fmt: skip
    """Runs the day's review policy in the sandbox. Counts only."""
    stats: Counter = Counter()
    if policy == "none":
        stats["review_left_policy"] = len(due(db, today))
        return stats
    users = {
        u.id: u
        for u in db.scalars(select(User).where(User.id.in_([i for v in slots.values() for i in v])))
    }
    if policy == "capacity_limited":
        # Only counted staff review; each has the same daily allowance for their role.
        allowance = {
            uid: (capacity or {}).get(role, 0)
            for role, ids in slots.items()
            for uid in ids[: staffing.get(role, 0)]
        }
    else:
        allowance = None
    owners = _owners(db)
    # Who could act on what, exactly as the application decides it: the recommendation must be
    # visible to the reviewer (`rbac.nba_filter`) and they must hold its review right.
    visible = {
        uid: set(db.scalars(select(Nba.id).where(rbac.nba_filter(user))))
        for uid, user in users.items()
    }
    order = [uid for role in sorted(slots) for uid in slots[role]]
    for nba in due(db, today):
        able = [u for u in order if nba.id in visible[u] and rbac.can_review(users[u], nba)]
        owned = [u for u in owners.get((nba.target_type, nba.target_id), []) if u in able]
        # The owner's own queue; work nobody owns is a shared queue for whoever may act on it.
        candidates = owned or able
        if not candidates:
            stats["review_left_no_reviewer"] += 1
            continue
        if allowance is not None:
            candidates = [u for u in candidates if allowance.get(u, 0) > 0]
            if not candidates:
                stats["review_left_capacity"] += 1
                continue
        reviewer = users[candidates[0]]
        if allowance is not None:
            allowance[reviewer.id] -= 1
        outcome = bulk.approve_and_send(db, reviewer, nba, today)["outcome"]
        stats["reviews_done"] += 1
        stats[f"review_{outcome}"] += 1
    db.flush()
    return stats
