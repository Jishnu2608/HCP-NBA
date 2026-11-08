"""Patient-HCP connections (Master_Build rule 88): one lifecycle for an HCP's referral and a
patient's own request.

  referral   HCP enters an email -> invitation (no patient record) + pending connection; the
             patient (new account or existing) accepts or declines it in the portal
  request    patient finds an HCP who accepts requests -> pending connection; the HCP accepts
             or declines it
  accepted   the HCP joins the patient's care team (`patient_hcp`, same transaction). Nothing is
             shared by that: sharing is the patient's separate, per-HCP `provider_sharing`
             consent, which `rbac.shared_patient_ids` enforces
  closed     declined, cancelled (withdrawn or revoked), expired, or ended (by the patient, or
             because the HCP's account was disabled); history is kept

Anti-abuse (patient-initiated only; referrals never use the patient's quota): at most
`connection_max_pending` pending requests and `connection_weekly_requests` new ones per rolling
seven days, counted by creation so cancelling gives nothing back; a cooldown after an HCP
declines; one open connection per patient and HCP (a database constraint); burst limits in
core/ratelimit.py. The quota is checked inside the same lock as the insert, so concurrent calls
cannot all pass before any is written. Repeated cancellations or declines pause new requests
for a while (audited); the account is never suspended.

The care manager's assignment, routing and record ownership are untouched: a connection only
adds an HCP to the care team.
"""

from datetime import datetime, timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import audit
from app.auth.errors import AuthError
from app.clinical import activity
from app.clinical import hcps as hcp_records
from app.core import clock, jurisdiction, ratelimit
from app.core.config import get_settings
from app.core.permissions import Permission, can
from app.core.pii import PatientViewer
from app.models import (
    Consent,
    HcpConnection,
    Invitation,
    Patient,
    PatientHcp,
    User,
)
from app.models.enums import (
    OPEN_CONNECTION,
    AccountStatus,
    ConnectionSource,
    ConnectionStatus,
    ConsentPurpose,
    InvitationStatus,
    Role,
)
from app.models.tables import Hcp, utcnow
from app.services import serializers as out

REFERRAL, REQUEST = ConnectionSource.HCP_REFERRAL, ConnectionSource.PATIENT_INITIATED
PENDING, ACCEPTED = ConnectionStatus.PENDING, ConnectionStatus.ACCEPTED
DECLINE_REASONS = ("not_my_patient", "not_taking_patients", "other")
WEEK = timedelta(days=7)


def _now() -> datetime:
    return utcnow()


def _error(status: int, code: str, message: str, **extra) -> AuthError:
    return AuthError(status, code, message, **extra)


def _day(when: datetime) -> str:
    """A date as the app writes it ("Nov 4, 2026")."""
    return f"{when:%b} {when.day}, {when.year}"


def _not_found() -> AuthError:
    return _error(404, "not_found", "Not found.")


def _patient_of(user: User) -> str:
    if not can(user, Permission.SELF_HCP_CONNECT) or not user.patient_id:
        raise _error(403, "forbidden", "Not permitted.")
    return user.patient_id


def _hcp_of(user: User) -> str:
    if not can(user, Permission.SELF_PATIENT_CONNECTIONS) or not user.hcp_id:
        raise _error(403, "forbidden", "Not permitted.")
    return user.hcp_id


def _lock(db: Session, patient_id: str) -> None:
    """One connection change per patient at a time (PostgreSQL advisory lock; SQLite takes its
    write lock at the first insert)."""
    ratelimit.lock(db, "hcp_connection", patient_id)


def _audit(db, user: User, action: str, c: HcpConnection, **detail) -> None:
    audit.record(
        db, action, "hcp_connection", c.id, actor=user.username if user else "system",
        actor_role=user.role if user else "system",
        detail={"hcp": c.hcp_id, "patient": c.patient_id, "source": c.source, **detail},
    )  # fmt: skip


def status_of(c: HcpConnection) -> str:
    """The current status without changing anything: a pending connection past its deadline
    reads as expired (reads never write; `_refresh` persists it)."""
    if c.status == PENDING and c.expires_at is not None and _now() >= c.expires_at:
        return ConnectionStatus.EXPIRED
    return c.status


def _refresh(db: Session, c: HcpConnection) -> str:
    if status_of(c) == ConnectionStatus.EXPIRED and c.status == PENDING:
        c.status, c.ended_at = ConnectionStatus.EXPIRED, _now()
        action = "referral_expired" if c.source == REFERRAL else "hcp_connection_expired"
        _audit(db, None, action, c)
    return c.status


def hcp_active(db: Session, hcp_id: str) -> bool:
    """An HCP who can take part: an active portal account with the HCP role."""
    return (
        db.scalar(
            select(User.id).where(
                User.hcp_id == hcp_id,
                User.status == AccountStatus.ACTIVE,
                User.role == Role.HCP,
            )
        )
        is not None
    )


def _hcp_out(db: Session, h: Hcp) -> dict:
    """What a patient sees of an HCP: enough to recognise them, nothing private or commercial
    (no NPI, prescribing volume, segment or value score)."""
    country = h.country or ("US" if h.origin == "synthetic" and h.state else None)
    return {
        "hcp_id": h.hcp_id,
        "name": out.hcp_name(h),
        "specialties": [s["label"] for s in hcp_records.specialty_out(db, h.hcp_id)],
        "organization": h.organization,
        "location": out.hcp_location_label(h),
        "country": country,
        "country_label": jurisdiction.label(country, None) if country else None,
        "accepts_requests": bool(h.accepts_patient_requests),
    }


# --- Sharing (per HCP) --------------------------------------------------------------------


PROGRESS, READINGS = ConsentPurpose.PROVIDER_SHARING, ConsentPurpose.PROVIDER_SHARING_READINGS
SHARING_SCOPES = {"progress": PROGRESS, "readings": READINGS}


def sharing_granted(db: Session, patient_id: str, hcp_id: str, purpose: str = PROGRESS) -> bool:
    today = clock.get_today(db)
    return (
        db.scalar(
            select(Consent.id).where(
                Consent.patient_id == patient_id,
                Consent.purpose == purpose,
                Consent.hcp_id == hcp_id,
                Consent.granted,
                Consent.effective_from <= today,
                or_(Consent.effective_to.is_(None), Consent.effective_to > today),
            )
        )
        is not None
    )


def _current_sharing(
    db: Session, patient_id: str, hcp_id: str, purpose: str = PROGRESS
) -> Consent | None:
    today = clock.get_today(db)
    return db.scalar(
        select(Consent)
        .where(
            Consent.patient_id == patient_id,
            Consent.purpose == purpose,
            Consent.hcp_id == hcp_id,
            Consent.effective_from <= today,
            or_(Consent.effective_to.is_(None), Consent.effective_to > today),
        )
        .order_by(Consent.effective_from.desc(), Consent.id.desc())
    )


def record_sharing(
    db: Session, actor: User | None, patient_id: str, hcp_id: str, granted: bool, source: str,
    purpose: str = PROGRESS,
) -> bool:  # fmt: skip
    """Opens a new consent record from today (history kept, as for every consent). Returns
    whether anything changed. Withdrawing medication-progress sharing also withdraws readings
    sharing with that HCP: readings are never shared without it."""
    today = clock.get_today(db)
    changed = False
    if purpose == PROGRESS and not granted:
        changed = record_sharing(db, actor, patient_id, hcp_id, False, source, READINGS)
    existing = _current_sharing(db, patient_id, hcp_id, purpose)
    if (existing.granted if existing else False) == granted:
        return changed
    if existing:
        existing.effective_to = today
    db.add(
        Consent(
            patient_id=patient_id, purpose=purpose, channel=None,
            hcp_id=hcp_id, granted=granted, effective_from=today, source=source,
        )
    )  # fmt: skip
    activity.touch(db, patient_id)
    audit.record(
        db, "consent_granted" if granted else "consent_withdrawn", "patient", patient_id,
        actor=actor.username if actor else "system", actor_role=actor.role if actor else "system",
        consent_ok=granted,
        detail={"purpose": purpose, "hcp": hcp_id, "source": source},
    )  # fmt: skip
    return True


def set_sharing(
    db: Session, user: User, hcp_id: str, granted: bool, scope: str = "progress"
) -> None:
    """The patient's decision for one HCP. Granting needs the HCP on the care team (connected,
    or added by the care team); withdrawing is always possible and takes effect at once.
    Scope "readings" is Health Plan readings, which need medication-progress sharing with the
    same HCP first."""
    purpose = SHARING_SCOPES[scope]
    pid = _patient_of(user)
    on_team = db.get(PatientHcp, (pid, hcp_id)) is not None
    if granted and not on_team:
        raise _error(409, "not_on_care_team", "Connect with this HCP before sharing with them.")
    if granted and purpose == READINGS and not sharing_granted(db, pid, hcp_id):
        raise _error(
            409, "share_progress_first",
            "Share your medication progress with this HCP before sharing readings.",
        )  # fmt: skip
    if not granted and not on_team and _current_sharing(db, pid, hcp_id, purpose) is None:
        raise _not_found()
    record_sharing(db, user, pid, hcp_id, granted, "patient_portal", purpose)


# --- Patient side -------------------------------------------------------------------------


def directory(db: Session, user: User, q: str) -> dict:
    """HCPs a patient may connect with, found by name or practice: search only (no browsing),
    at least three characters, at most ten results, the patient's country first. Only HCPs with
    an active account; each shows whether they take requests."""
    pid = _patient_of(user)
    ratelimit.consume(db, "hcp_directory", f"user:{user.id}")
    q = " ".join((q or "").split())[:64]
    if len(q) < 3:
        raise _error(422, "query_too_short", "Type at least three letters of the name.")
    active = select(User.hcp_id).where(
        User.hcp_id.is_not(None), User.status == AccountStatus.ACTIVE, User.role == Role.HCP
    )
    query = select(Hcp).where(Hcp.hcp_id.in_(active))
    for word in q.split()[:3]:
        like = f"%{word.lower()}%"
        query = query.where(
            or_(
                func.lower(Hcp.first_name).like(like),
                func.lower(Hcp.last_name).like(like),
                func.lower(func.coalesce(Hcp.organization, "")).like(like),
            )
        )
    patient = db.get(Patient, pid)
    country = func.coalesce(Hcp.country, "US")
    same = (country == (patient.country if patient else None)).desc()
    rows = db.scalars(query.order_by(same, Hcp.last_name, Hcp.first_name, Hcp.hcp_id).limit(10))
    relation = _relations(db, pid)
    return {
        "items": [_hcp_out(db, h) | {"relation": relation.get(h.hcp_id)} for h in rows],
        "quota": quota(db, pid),
    }


def _relations(db: Session, pid: str) -> dict[str, str]:
    """This patient's open connection status per HCP, and HCPs still in a decline cooldown."""
    result = {}
    cooldown_from = _now() - timedelta(days=get_settings().connection_decline_cooldown_days)
    for c in db.scalars(
        select(HcpConnection)
        .where(HcpConnection.patient_id == pid)
        .order_by(HcpConnection.created_at, HcpConnection.id)
    ):
        state = status_of(c)
        if state in OPEN_CONNECTION:
            result[c.hcp_id] = f"{c.source}:{state}"
        elif (
            state == ConnectionStatus.DECLINED
            and c.source == REQUEST
            and c.decided_at
            and c.decided_at > cooldown_from
        ):
            result.setdefault(c.hcp_id, "cooldown")
    return result


def quota(db: Session, pid: str) -> dict:
    """The patient's request capacity, for the screen (the server checks again on each request)."""
    s = get_settings()
    now = _now()
    mine = list(
        db.scalars(
            select(HcpConnection).where(
                HcpConnection.patient_id == pid, HcpConnection.source == REQUEST
            )
        )
    )
    pending = [c for c in mine if status_of(c) == PENDING]
    week = sorted(c.created_at for c in mine if c.created_at > now - WEEK)
    next_slot = week[0] + WEEK if len(week) >= s.connection_weekly_requests else None
    return {
        "pending": len(pending),
        "pending_max": s.connection_max_pending,
        "this_week": len(week),
        "weekly_max": s.connection_weekly_requests,
        "next_weekly_slot_at": next_slot,
    }


def _throttled_until(db: Session, pid: str) -> datetime | None:
    """Abuse signal: repeated cancellations (create/cancel churn) or declines within a week
    pause new requests for `connection_throttle_hours` after the latest one."""
    s = get_settings()
    since = _now() - WEEK
    rows = list(
        db.scalars(
            select(HcpConnection).where(
                HcpConnection.patient_id == pid,
                HcpConnection.source == REQUEST,
                HcpConnection.status.in_((ConnectionStatus.CANCELLED, ConnectionStatus.DECLINED)),
                func.coalesce(HcpConnection.ended_at, HcpConnection.decided_at) > since,
            )
        )
    )
    cancels = sorted(c.ended_at for c in rows if c.status == ConnectionStatus.CANCELLED)
    declines = sorted(c.decided_at for c in rows if c.status == ConnectionStatus.DECLINED)
    pause = timedelta(hours=s.connection_throttle_hours)
    until = None
    if len(cancels) >= s.connection_churn_threshold:
        until = cancels[-1] + pause
    if len(declines) >= s.connection_decline_threshold:
        until = max(until or declines[-1] + pause, declines[-1] + pause)
    return until if until and until > _now() else None


def _quota_refused(db: Session, user: User, pid: str, code: str, message: str, **extra):
    audit.record(
        db, "hcp_connection_limited", "patient", pid, actor=user.username, actor_role=user.role,
        detail={"limit": code},
    )  # fmt: skip
    db.commit()  # the refusal is a security event worth keeping
    return _error(409 if code != "paused" else 429, code, message, **extra)


def request(db: Session, user: User, hcp_id: str) -> HcpConnection:
    """A patient's request to connect with one HCP. Asking again while it is pending returns the
    same request (no quota used)."""
    pid = _patient_of(user)
    ratelimit.consume(db, "connection_request", f"user:{user.id}")
    _lock(db, pid)
    hcp = db.get(Hcp, hcp_id)
    if hcp is None or not hcp_active(db, hcp_id):
        raise _not_found()
    for c in db.scalars(
        select(HcpConnection).where(
            HcpConnection.patient_id == pid,
            HcpConnection.hcp_id == hcp_id,
            HcpConnection.status.in_(OPEN_CONNECTION),
        )
    ):
        state = _refresh(db, c)
        if state == ACCEPTED:
            raise _error(409, "already_connected", "You are already connected with this HCP.")
        if state == PENDING and c.source == REQUEST:
            return c
        if state == PENDING:
            raise _error(
                409, "referral_pending",
                "This HCP has already invited you to connect. Accept their invitation instead.",
            )  # fmt: skip
    if not hcp.accepts_patient_requests:
        raise _error(
            409, "not_accepting",
            "This HCP is not taking connection requests in the app. Ask them to invite you.",
        )  # fmt: skip
    s = get_settings()
    paused = _throttled_until(db, pid)
    if paused is not None:
        raise _quota_refused(
            db, user, pid, "paused",
            "You can't send new connection requests right now. Please try again later.",
            headers={"Retry-After": str(max(1, int((paused - _now()).total_seconds())))},
        )  # fmt: skip
    declined = db.scalar(
        select(func.max(HcpConnection.decided_at)).where(
            HcpConnection.patient_id == pid,
            HcpConnection.hcp_id == hcp_id,
            HcpConnection.source == REQUEST,
            HcpConnection.status == ConnectionStatus.DECLINED,
        )
    )
    if declined and declined > _now() - timedelta(days=s.connection_decline_cooldown_days):
        again = declined + timedelta(days=s.connection_decline_cooldown_days)
        raise _quota_refused(
            db, user, pid, "cooldown",
            f"This HCP could not accept your last request. You can ask again from "
            f"{_day(again)}.",
            available_from=again.isoformat(),
        )  # fmt: skip
    # Expire stale pending requests first, so they free their slot.
    for c in db.scalars(
        select(HcpConnection).where(
            HcpConnection.patient_id == pid, HcpConnection.status == PENDING
        )
    ):
        _refresh(db, c)
    now = _now()
    c = HcpConnection(
        patient_id=pid, hcp_id=hcp_id, source=REQUEST, status=PENDING,
        requested_by_user_id=user.id, created_at=now,
        expires_at=now + timedelta(days=s.connection_request_ttl_days),
    )  # fmt: skip
    db.add(c)
    try:
        db.flush()  # written before counting: concurrent requests cannot all pass the check
    except IntegrityError:
        db.rollback()
        raise _error(
            409, "already_requested", "You already have a request with this HCP."
        ) from None
    counts = quota(db, pid)
    if counts["pending"] > s.connection_max_pending:
        db.delete(c)
        db.flush()
        raise _quota_refused(
            db, user, pid, "pending_limit",
            f"You can have {s.connection_max_pending} requests waiting at a time. Wait for an "
            "answer, or withdraw one.",
        )  # fmt: skip
    if counts["this_week"] > s.connection_weekly_requests:
        db.delete(c)
        db.flush()
        nxt = quota(db, pid)["next_weekly_slot_at"]
        raise _quota_refused(
            db, user, pid, "weekly_limit",
            f"You can send {s.connection_weekly_requests} connection requests a week."
            + (f" You can send another from {_day(nxt)}." if nxt else ""),
            available_from=nxt.isoformat() if nxt else None,
        )  # fmt: skip
    _audit(db, user, "hcp_connection_requested", c)
    return c


def _participant(db: Session, user: User, connection_id: int) -> HcpConnection:
    """The connection, if this account is the patient or the HCP in it (else 404)."""
    c = db.get(HcpConnection, connection_id)
    if c is None:
        raise _not_found()
    is_patient = can(user, Permission.SELF_HCP_CONNECT) and user.patient_id == c.patient_id
    is_hcp = can(user, Permission.SELF_PATIENT_CONNECTIONS) and user.hcp_id == c.hcp_id
    if not (is_patient or is_hcp) or c.patient_id is None:
        raise _not_found()
    return c


def cancel(db: Session, user: User, connection_id: int) -> HcpConnection:
    """The patient withdraws their own pending request (weekly quota is not given back)."""
    c = _participant(db, user, connection_id)
    if user.patient_id != c.patient_id or c.source != REQUEST:
        raise _not_found()
    _lock(db, c.patient_id)
    if _refresh(db, c) != PENDING:
        raise _error(409, "not_pending", "This request is no longer pending.")
    c.status, c.ended_at, c.reason = ConnectionStatus.CANCELLED, _now(), "withdrawn"
    _audit(db, user, "hcp_connection_cancelled", c)
    return c


def respond(
    db: Session, user: User, connection_id: int, accept: bool, reason: str | None = None
) -> HcpConnection:
    """The side that did not ask decides: the HCP on a patient's request, the patient on a
    referral. Accepting adds the HCP to the care team; it shares nothing."""
    c = _participant(db, user, connection_id)
    decider_is_hcp = c.source == REQUEST
    if decider_is_hcp != (user.hcp_id == c.hcp_id and user.patient_id != c.patient_id):
        raise _error(403, "forbidden", "Only the person who was asked can answer.")
    _lock(db, c.patient_id)
    if _refresh(db, c) != PENDING:
        raise _error(409, "not_pending", "This request is no longer pending.")
    if accept and not hcp_active(db, c.hcp_id):
        raise _error(409, "hcp_unavailable", "This healthcare professional is not available.")
    if reason is not None and reason not in DECLINE_REASONS:
        raise _error(422, "invalid_reason", "Choose a reason from the list.")
    now = _now()
    c.decided_at, c.decided_by_user_id = now, user.id
    if c.source == REFERRAL:
        inv = db.get(Invitation, c.invitation_id) if c.invitation_id else None
        if inv is not None and inv.status == InvitationStatus.PENDING:
            # An existing account answered in the portal: the link is no longer needed.
            inv.status = InvitationStatus.ACCEPTED if accept else InvitationStatus.REVOKED
            inv.accepted_at = now if accept else None
            inv.revoked_at = None if accept else now
            inv.claimed_user_id = user.id if accept else inv.claimed_user_id
    if not accept:
        c.status, c.reason = ConnectionStatus.DECLINED, reason
        action = "referral_declined" if c.source == REFERRAL else "hcp_connection_declined"
        _audit(db, user, action, c, reason=reason)
        return c
    c.status = ACCEPTED
    _link(db, c.patient_id, c.hcp_id)
    action = "referral_accepted" if c.source == REFERRAL else "hcp_connection_accepted"
    _audit(db, user, action, c, care_team="added")
    return c


def _link(db: Session, patient_id: str, hcp_id: str) -> None:
    if db.get(PatientHcp, (patient_id, hcp_id)) is not None:
        return
    has_primary = db.scalar(
        select(PatientHcp.hcp_id).where(PatientHcp.patient_id == patient_id, PatientHcp.is_primary)
    )
    db.add(PatientHcp(patient_id=patient_id, hcp_id=hcp_id, is_primary=not has_primary))
    activity.touch(db, patient_id)
    db.flush()


def end(db: Session, user: User, connection_id: int) -> HcpConnection:
    """The patient ends one accepted connection. Sharing with that HCP is withdrawn and the HCP
    leaves the care team unless the care team's own work (a prescription, an open consultation,
    their advice) still ties them; other connections are untouched."""
    from app.clinical import care

    c = _participant(db, user, connection_id)
    if user.patient_id != c.patient_id:
        raise _not_found()
    _lock(db, c.patient_id)
    if c.status != ACCEPTED:
        raise _error(409, "not_connected", "This connection is not active.")
    c.status, c.ended_at, c.reason = ConnectionStatus.ENDED, _now(), "patient_ended"
    db.flush()
    record_sharing(db, user, c.patient_id, c.hcp_id, False, "connection_ended")
    care.release_care_team_link(db, c.patient_id, c.hcp_id)
    _audit(db, user, "hcp_connection_ended", c, reason=c.reason)
    return c


def tied_by_connection(db: Session, patient_id: str, hcp_id: str) -> bool:
    """An accepted connection keeps the HCP on the care team (care.release_care_team_link)."""
    return (
        db.scalar(
            select(HcpConnection.id).where(
                HcpConnection.patient_id == patient_id,
                HcpConnection.hcp_id == hcp_id,
                HcpConnection.status == ACCEPTED,
            )
        )
        is not None
    )


def mine(db: Session, user: User) -> dict:
    """The patient's connections (open and recently closed), sharing per HCP on the care team,
    and their request capacity."""
    pid = _patient_of(user)
    since = _now() - timedelta(days=90)
    rows = db.scalars(
        select(HcpConnection)
        .where(HcpConnection.patient_id == pid)
        .order_by(HcpConnection.created_at.desc(), HcpConnection.id.desc())
    ).all()
    items = []
    for c in rows:
        state = status_of(c)
        closed_at = c.ended_at or c.decided_at or c.created_at
        if state not in OPEN_CONNECTION and closed_at < since:
            continue
        h = db.get(Hcp, c.hcp_id)
        items.append(
            {
                "id": c.id,
                "source": c.source,
                "status": state,
                "created_at": c.created_at,
                "expires_at": c.expires_at if state == PENDING else None,
                "decided_at": c.decided_at,
                "ended_at": c.ended_at,
                "hcp": _hcp_out(db, h),
                "sharing": sharing_granted(db, pid, c.hcp_id) if state == ACCEPTED else False,
                "sharing_readings": (
                    sharing_granted(db, pid, c.hcp_id, READINGS) if state == ACCEPTED else False
                ),
                "can_accept": state == PENDING and c.source == REFERRAL,
                "can_cancel": state == PENDING and c.source == REQUEST,
                "can_end": state == ACCEPTED,
            }
        )
    # HCPs the care team added (routing, prescriber) are on the care team too: sharing with
    # them is the patient's choice as well.
    connected = {i["hcp"]["hcp_id"] for i in items if i["status"] == ACCEPTED}
    team = []
    for link in db.scalars(
        select(PatientHcp).where(PatientHcp.patient_id == pid).order_by(PatientHcp.hcp_id)
    ):
        if link.hcp_id in connected:
            continue
        h = db.get(Hcp, link.hcp_id)
        team.append(
            _hcp_out(db, h)
            | {
                "sharing": sharing_granted(db, pid, link.hcp_id),
                "sharing_readings": sharing_granted(db, pid, link.hcp_id, READINGS),
            }
        )
    return {
        "items": items,
        "care_team": team,
        "quota": quota(db, pid),
        "paused_until": _throttled_until(db, pid),
    }


# --- HCP side -----------------------------------------------------------------------------


def _patient_label(viewer: PatientViewer, p: Patient | None) -> str | None:
    """A patient's name as this HCP may see it (core/pii: unmasked for a patient who asked them
    to connect or is on their care team). Nothing clinical is shown here."""
    return viewer.name(p) if p else None


def _referral_state(c: HcpConnection) -> str:
    """What the referring HCP sees: pending, accepted, or closed. Whether the email had an
    account, or the person declined rather than let it lapse, is not shown."""
    state = status_of(c)
    if state in (PENDING, ACCEPTED, ConnectionStatus.ENDED):
        return "accepted" if state == ConnectionStatus.ENDED else state
    return "closed"


def for_hcp(db: Session, user: User) -> dict:
    hcp_id = _hcp_of(user)
    rows = db.scalars(
        select(HcpConnection)
        .where(HcpConnection.hcp_id == hcp_id)
        .order_by(HcpConnection.created_at.desc(), HcpConnection.id.desc())
    ).all()
    requests, referrals, active = [], [], []
    viewer = PatientViewer(db, user)
    since = _now() - timedelta(days=90)
    for c in rows:
        state = status_of(c)
        if c.source == REFERRAL:
            inv = db.get(Invitation, c.invitation_id) if c.invitation_id else None
            if _referral_state(c) == "closed" and (c.ended_at or c.created_at) < since:
                continue
            referrals.append(
                {
                    "id": c.id,
                    "email": inv.email if inv else None,
                    "status": _referral_state(c),
                    "created_at": c.created_at,
                    "expires_at": c.expires_at if state == PENDING else None,
                    "can_reissue": _referral_state(c) == "closed"
                    and state == ConnectionStatus.EXPIRED,
                    "can_revoke": state == PENDING,
                }
            )
        elif state == PENDING:
            p = db.get(Patient, c.patient_id)
            requests.append(
                {
                    "id": c.id,
                    "patient": _patient_label(viewer, p),
                    # Year of birth only (owner decision 2026-11-08, rule 88), so two
                    # requesters with the same name can be told apart; the patient is told
                    # on the request form. Never the full date.
                    "birth_year": p.birth_date.year if p and p.birth_date else None,
                    "created_at": c.created_at,
                    "expires_at": c.expires_at,
                }
            )
        if state == ACCEPTED:
            active.append(
                {
                    "id": c.id,
                    "source": c.source,
                    "patient": _patient_label(viewer, db.get(Patient, c.patient_id)),
                    "since": c.decided_at,
                    "sharing": sharing_granted(db, c.patient_id, hcp_id),
                    "sharing_readings": sharing_granted(db, c.patient_id, hcp_id, READINGS),
                }
            )
    hcp = db.get(Hcp, hcp_id)
    return {
        "accepts_patient_requests": bool(hcp.accepts_patient_requests),
        "requests": requests,
        "referrals": referrals,
        "connections": active,
        "decline_reasons": list(DECLINE_REASONS),
    }


def set_accepting(db: Session, user: User, accepting: bool) -> None:
    """Pause or resume patients' requests. Existing connections and referrals are unaffected."""
    hcp = db.get(Hcp, _hcp_of(user))
    if bool(hcp.accepts_patient_requests) == accepting:
        return
    hcp.accepts_patient_requests = accepting
    audit.record(
        db, "hcp_connection_settings_changed", "hcp", hcp.hcp_id, actor=user.username,
        actor_role=user.role, detail={"accepts_patient_requests": accepting},
    )  # fmt: skip


# --- Referrals ----------------------------------------------------------------------------


def refer(db: Session, user: User, email: str) -> tuple[HcpConnection, str | None]:
    """An HCP refers a patient they treat by email. The answer is the same whether or not the
    email has an account. A new person signs up through the link (record and care manager as in
    self sign-up) and then decides; an existing patient finds the referral in their portal."""
    from app.auth import invitations
    from app.auth.repository import SqlUserRepository
    from app.auth.service import validate_email

    hcp_id = _hcp_of(user)
    if not can(user, Permission.INVITE_PATIENT_REFERRAL) or not hcp_active(db, hcp_id):
        raise _error(403, "forbidden", "Not permitted.")
    ratelimit.consume(db, "invite_create", f"user:{user.id}")
    ratelimit.consume(db, "referral_create", f"user:{user.id}")
    email = validate_email(email)
    if email == (user.email or "").lower():
        raise _error(422, "invalid_email", "Enter your patient's email address.")
    # One open referral per HCP and email: asking again returns it (no second email).
    for c in db.scalars(
        select(HcpConnection)
        .join(Invitation, Invitation.id == HcpConnection.invitation_id)
        .where(
            HcpConnection.hcp_id == hcp_id,
            HcpConnection.source == REFERRAL,
            HcpConnection.status.in_(OPEN_CONNECTION),
            Invitation.email == email,
        )
    ):
        if _refresh(db, c) in OPEN_CONNECTION:
            return c, None
    inv, token = invitations.new_referral(db, user, email)
    existing = SqlUserRepository(db).get_by_email(email)
    patient_id = (
        existing.patient_id
        if existing is not None and existing.verified and existing.patient_id
        else None
    )
    c = HcpConnection(
        patient_id=patient_id, hcp_id=hcp_id, source=REFERRAL, status=PENDING,
        invitation_id=inv.id, requested_by_user_id=user.id, created_at=inv.created_at,
        expires_at=inv.expires_at,
    )  # fmt: skip
    if patient_id is not None and _open_between(db, patient_id, hcp_id):
        # Already connected or asked: nothing new for the patient, the same answer for the HCP.
        c.patient_id, c.status, c.reason = None, ConnectionStatus.CANCELLED, "duplicate"
        c.ended_at = _now()
    db.add(c)
    db.flush()
    dev_link = invitations.send_referral(db, inv, token)
    audit.record(
        db, "patient_referral_invited", "invitation", inv.id, actor=user.username,
        actor_role=user.role, detail={"hcp": hcp_id, "connection": c.id, "delivery": inv.delivery},
    )  # fmt: skip
    return c, dev_link


def _open_between(db: Session, patient_id: str, hcp_id: str) -> bool:
    return any(
        _refresh(db, c) in OPEN_CONNECTION
        for c in db.scalars(
            select(HcpConnection).where(
                HcpConnection.patient_id == patient_id,
                HcpConnection.hcp_id == hcp_id,
                HcpConnection.status.in_(OPEN_CONNECTION),
            )
        )
    )


def _own_referral(db: Session, user: User, connection_id: int) -> HcpConnection:
    hcp_id = _hcp_of(user)
    c = db.get(HcpConnection, connection_id)
    if c is None or c.hcp_id != hcp_id or c.source != REFERRAL:
        raise _not_found()  # another HCP's referral looks exactly like a missing one
    return c


def revoke_referral(db: Session, user: User, connection_id: int) -> HcpConnection:
    from app.auth import invitations

    c = _own_referral(db, user, connection_id)
    if c.patient_id:
        _lock(db, c.patient_id)
    if _refresh(db, c) != PENDING:
        raise _error(409, "not_pending", "Only a pending referral can be revoked.")
    c.status, c.ended_at, c.reason = ConnectionStatus.CANCELLED, _now(), "hcp_revoked"
    inv = db.get(Invitation, c.invitation_id) if c.invitation_id else None
    if inv is not None and invitations.refresh(db, inv) == InvitationStatus.PENDING:
        invitations.revoke_quietly(db, user, inv)
    _audit(db, user, "referral_revoked", c)
    return c


def reissue_referral(
    db: Session, user: User, connection_id: int
) -> tuple[HcpConnection, str | None]:
    """A new link for an expired referral. Counts against the HCP's referral limits like a new
    one, so reissuing cannot be used to send more."""
    from app.auth import invitations

    c = _own_referral(db, user, connection_id)
    if not can(user, Permission.INVITE_PATIENT_REFERRAL):
        raise _error(403, "forbidden", "Not permitted.")
    if _refresh(db, c) != ConnectionStatus.EXPIRED:
        raise _error(409, "not_expired", "Only an expired referral can be sent again.")
    old = db.get(Invitation, c.invitation_id)
    ratelimit.consume(db, "invite_create", f"user:{user.id}")
    ratelimit.consume(db, "referral_create", f"user:{user.id}")
    if c.patient_id and _open_between(db, c.patient_id, c.hcp_id):
        raise _error(409, "already_open", "This referral cannot be sent again.")
    inv, token = invitations.new_referral(db, user, old.email)
    old.replaced_by_id = inv.id
    c.invitation_id, c.expires_at = inv.id, inv.expires_at
    c.status, c.ended_at = PENDING, None
    dev_link = invitations.send_referral(db, inv, token)
    _audit(db, user, "referral_reissued", c, invitation=inv.id)
    return c, dev_link


def attach_referrals(db: Session, user: User) -> int:
    """When a patient account is verified (through a referral link or by signing up on their
    own), pending referrals to that email become theirs to decide. Returns how many."""
    if user.role != Role.PATIENT or not user.patient_id:
        return 0
    rows = db.scalars(
        select(HcpConnection)
        .join(Invitation, Invitation.id == HcpConnection.invitation_id)
        .where(
            HcpConnection.patient_id.is_(None),
            HcpConnection.source == REFERRAL,
            HcpConnection.status == PENDING,
            Invitation.email == user.email,
        )
        .order_by(HcpConnection.id)
    ).all()
    attached = 0
    ttl = timedelta(days=get_settings().connection_request_ttl_days)
    for c in rows:
        if _refresh(db, c) != PENDING:
            continue
        if _open_between(db, user.patient_id, c.hcp_id):
            c.status, c.ended_at, c.reason = ConnectionStatus.CANCELLED, _now(), "duplicate"
            continue
        c.patient_id = user.patient_id
        # A newly registered person gets time to decide after joining.
        c.expires_at = max(c.expires_at or _now(), _now() + ttl)
        db.flush()
        _audit(db, user, "referral_received", c)
        attached += 1
    return attached


def end_for_hcp(db: Session, actor: User, hcp_id: str) -> int:
    """A disabled HCP's connections end and their pending ones close (history kept). Reactivating
    the account restores nothing."""
    now = _now()
    count = 0
    for c in db.scalars(
        select(HcpConnection).where(
            HcpConnection.hcp_id == hcp_id, HcpConnection.status.in_(OPEN_CONNECTION)
        )
    ):
        was = c.status
        c.status = ConnectionStatus.ENDED if was == ACCEPTED else ConnectionStatus.CANCELLED
        c.ended_at, c.reason = now, "hcp_unavailable"
        _audit(db, actor, "hcp_connection_ended", c, reason="hcp_disabled")
        count += 1
    return count


def unseen_by_care_manager(db: Session, user: User) -> set[str]:
    """Patients on this care manager's panel with an accepted HCP connection they have not
    opened the patient since (2026-11-08). Care managers only; nothing for other roles."""
    from app.models import CareManagerPatient

    if not can(user, Permission.PATIENT_CARE_MANAGE):
        return set()
    return set(
        db.scalars(
            select(HcpConnection.patient_id)
            .join(CareManagerPatient, CareManagerPatient.patient_id == HcpConnection.patient_id)
            .where(
                CareManagerPatient.care_manager_user_id == user.id,
                HcpConnection.status == ACCEPTED,
                HcpConnection.care_manager_seen_at.is_(None),
            )
        )
    )


def mark_seen_by_care_manager(db: Session, user: User, patient_id: str) -> int:
    """The care manager opened the patient: their new connections are seen."""
    if patient_id not in unseen_by_care_manager(db, user):
        return 0
    rows = db.scalars(
        select(HcpConnection).where(
            HcpConnection.patient_id == patient_id,
            HcpConnection.status == ACCEPTED,
            HcpConnection.care_manager_seen_at.is_(None),
        )
    ).all()
    for c in rows:
        c.care_manager_seen_at = _now()
    return len(rows)


def counts(db: Session, user: User) -> dict:
    """Attention counts: referrals waiting for a patient; requests waiting for an HCP."""
    if can(user, Permission.SELF_HCP_CONNECT) and user.patient_id:
        n = sum(
            1
            for c in db.scalars(
                select(HcpConnection).where(
                    HcpConnection.patient_id == user.patient_id,
                    HcpConnection.source == REFERRAL,
                    HcpConnection.status == PENDING,
                )
            )
            if status_of(c) == PENDING
        )
        return {"connection_invites": n}
    if can(user, Permission.PATIENT_CARE_MANAGE):
        return {"new_connections": len(unseen_by_care_manager(db, user))}
    if can(user, Permission.SELF_PATIENT_CONNECTIONS) and user.hcp_id:
        n = sum(
            1
            for c in db.scalars(
                select(HcpConnection).where(
                    HcpConnection.hcp_id == user.hcp_id,
                    HcpConnection.source == REQUEST,
                    HcpConnection.status == PENDING,
                )
            )
            if status_of(c) == PENDING
        )
        return {"connection_requests": n}
    return {}
