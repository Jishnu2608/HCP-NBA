"""HCP contact preferences: what an HCP agreed to, per channel and for promotional contact as a
whole (owner decision 2026-10-30).

- The HCP sets their own (`self:contact_preferences:manage`).
- A representative records what the HCP told them, and an administrator records a written
  request (`hcp:contact_preferences:record`, scoped to the HCPs the account may read).
- An opt-out takes effect at once: it is a gate (nba/gates.hcp_contact_failures), and the
  recommendations already waiting for that HCP on an affected channel are blocked now.
- An opt-in is the HCP's decision. Anyone else recording one gives the HCP's own statement or
  the reference of their written request; so nobody lifts an opt-out without a new, documented
  opt-in.
- Every change is a new row (never edited) and an audit entry with actor, time, source, and the
  previous and new value.
"""

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import audit
from app.core import clock, jurisdiction
from app.core.permissions import Permission, can
from app.models import Hcp, HcpContactPreference, Nba, User
from app.models.enums import Channel, NbaStatus, TargetType
from app.models.tables import utcnow
from app.nba import gates

CHANNELS = (Channel.EMAIL, Channel.SMS, Channel.PHONE, Channel.PORTAL, Channel.REP_VISIT)
CHANNEL_LABEL = {
    Channel.EMAIL: "Email",
    Channel.SMS: "Text message",
    Channel.PHONE: "Phone call",
    Channel.PORTAL: "In-app inbox",
    Channel.REP_VISIT: "Representative visit",
}
SOURCE_SELF, SOURCE_REP, SOURCE_ADMIN = "hcp_self", "rep_recorded", "admin_documented"
SOURCE_LABEL = {
    SOURCE_SELF: "set by the HCP",
    SOURCE_REP: "recorded by their representative",
    SOURCE_ADMIN: "recorded from a written request",
}
OPEN = (NbaStatus.READY_FOR_REVIEW, NbaStatus.APPROVED)


def _error(code: str, message: str, http: int = status.HTTP_422_UNPROCESSABLE_CONTENT):
    return HTTPException(http, {"code": code, "message": message})


def _history(db: Session, hcp_id: str) -> list[HcpContactPreference]:
    return list(
        db.scalars(
            select(HcpContactPreference)
            .where(HcpContactPreference.hcp_id == hcp_id)
            .order_by(HcpContactPreference.recorded_at, HcpContactPreference.id)
        )
    )


def view(db: Session, hcp: Hcp) -> dict:
    """The preferences in force and what each channel allows today, with who recorded each."""
    history = _history(db, hcp.hcp_id)
    today = clock.get_today(db)
    current = gates.hcp_preferences_in_force(history, today)
    recorders = {p.recorded_by_user_id for p in history}
    names = {u.id: u.display_name for u in db.scalars(select(User).where(User.id.in_(recorders)))}

    def entry(p: HcpContactPreference | None) -> dict | None:
        if p is None:
            return None
        return {
            "granted": p.granted,
            "source": p.source,
            "source_label": SOURCE_LABEL.get(p.source, p.source),
            "recorded_at": p.recorded_at,
            "recorded_by": names.get(p.recorded_by_user_id),
            "statement": p.statement,
        }

    channels = []
    for channel in CHANNELS:
        failures = gates.hcp_contact_failures(history, channel, today, hcp.country)
        channels.append(
            {
                "channel": channel,
                "label": CHANNEL_LABEL[channel],
                "recorded": entry(current.get(channel)),
                "allowed": not failures,
                "reason": gates.describe(failures) if failures else None,
            }
        )
    return {
        "hcp_id": hcp.hcp_id,
        "opt_in_required": jurisdiction.hcp_opt_in_required(hcp.country),
        "promotional": entry(current.get(None)),
        "channels": channels,
    }


def _block_open_work(db: Session, user: User, hcp: Hcp, channel: str | None) -> int:
    """Recommendations waiting for this HCP on a channel they just opted out of stop now."""
    query = select(Nba).where(
        Nba.target_type == TargetType.HCP, Nba.target_id == hcp.hcp_id, Nba.status.in_(OPEN)
    )
    if channel is not None:
        query = query.where(Nba.channel == channel)
    blocked = 0
    for nba in db.scalars(query):
        nba.status, nba.block_reason = NbaStatus.BLOCKED, gates.GATE_TEXT[gates.HCP_OPTED_OUT]
        audit.record(
            db, "nba_blocked_hcp_opt_out", "nba", nba.id, nba_id=nba.id, actor=user.username,
            actor_role=user.role, consent_ok=False, reason=nba.block_reason,
        )  # fmt: skip
        blocked += 1
    return blocked


def record(
    db: Session,
    user: User,
    hcp: Hcp,
    *,
    channel: str | None,
    granted: bool,
    statement: str | None,
    on_behalf: bool,
) -> dict:
    """Records one change. `on_behalf` is False only for the HCP's own account."""
    if channel is not None and channel not in CHANNELS:
        raise _error("invalid_field", "Unknown channel.")
    if on_behalf:
        if not can(user, Permission.HCP_CONTACT_RECORD):
            raise _error("forbidden", "Your account cannot record contact preferences.", 403)
        source = SOURCE_ADMIN if can(user, Permission.HCP_READ_ALL) else SOURCE_REP
    else:
        if not can(user, Permission.SELF_CONTACT_PREFERENCES) or user.hcp_id != hcp.hcp_id:
            raise _error("forbidden", "Only the HCP can change their own preferences.", 403)
        source = SOURCE_SELF
    statement = (statement or "").strip() or None
    if statement and len(statement) > 500:
        raise _error("invalid_field", "Keep the statement to 500 characters.")
    if on_behalf and (granted or source == SOURCE_ADMIN) and (not statement or len(statement) < 10):
        raise _error(
            "statement_required",
            "Record the HCP's own words or the reference of their written request: "
            + (
                "an opt-in is the HCP's decision."
                if granted
                else "where did the request come from?"
            ),
        )
    history = _history(db, hcp.hcp_id)
    current = gates.hcp_preferences_in_force(history, clock.get_today(db)).get(channel)
    previous = current.granted if current is not None else None
    if previous == granted:
        return view(db, hcp)
    db.add(
        HcpContactPreference(
            hcp_id=hcp.hcp_id, channel=channel, granted=granted, previous_granted=previous,
            source=source, recorded_by_user_id=user.id, recorded_at=utcnow(), statement=statement,
        )
    )  # fmt: skip
    db.flush()
    blocked = 0 if granted else _block_open_work(db, user, hcp, channel)
    if not granted:
        from app.commercial import tasks

        # The latest choice wins: meetings booked on the channel stop too, even asked-for ones.
        tasks.cancel_for_opt_out(db, user, hcp, channel)
    audit.record(
        db,
        "hcp_contact_preference_changed",
        "hcp",
        hcp.hcp_id,
        actor=user.username,
        actor_role=user.role,
        consent_ok=granted,
        reason=f"{CHANNEL_LABEL.get(channel, 'All promotional contact')}: "
        f"{'opted in' if granted else 'opted out'} ({SOURCE_LABEL[source]})",
        detail={
            "channel": channel,
            "previous": previous,
            "new": granted,
            "source": source,
            "statement_recorded": statement is not None,
            "recommendations_blocked": blocked,
        },
    )
    return view(db, hcp)


def opted_out_since(db: Session, hcp: Hcp, channel: str):
    """When the opt-out now stopping contact on this channel was recorded (of the channel, or
    of all promotional contact), or None when contact is not opted out."""
    current = gates.hcp_preferences_in_force(_history(db, hcp.hcp_id), clock.get_today(db))
    blocking = [p for p in (current.get(None), current.get(channel)) if p and not p.granted]
    return max((p.recorded_at for p in blocking), default=None)


def opted_out(db: Session, hcp: Hcp, channel: str) -> bool:
    """True when the HCP opted out of this channel or of all promotional contact (used for
    contact a representative books directly, such as a meeting)."""
    return gates.HCP_OPTED_OUT in gates.hcp_contact_failures(
        _history(db, hcp.hcp_id), channel, clock.get_today(db), None
    )
