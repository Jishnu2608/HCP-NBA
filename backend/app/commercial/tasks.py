"""Commercial work a representative owes an HCP: the HCP's own request, a follow-up, a meeting.

Visibility follows the assignment (`rep_hcp`): every representative currently assigned to the
HCP sees its open work, and the owner is re-resolved whenever the assignment changes, so nothing
stays with a representative who was moved, disabled or deleted. Completing a meeting or a call
records an interaction, which then counts for the contact limits and for learning like any other.

The HCP sees the meetings booked with them, accepts or declines each, and can save one to their
calendar (BIZ-01). A decline cancels the meeting (with a note, the representative gets a
follow-up to offer another time); moving a meeting asks the HCP again; an opt-out cancels the
future meetings on that channel.
"""

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException, status
from sqlalchemy import Select, and_, func, or_, select
from sqlalchemy.orm import Session

from app import audit
from app.core import clock, rbac
from app.core.permissions import ROLE_PERMISSIONS, Permission, can
from app.models import Content, Hcp, HcpTask, Interaction, RepHcp, User
from app.models.enums import AccountStatus, Channel, Outcome, TargetType
from app.models.tables import utcnow
from app.nba import gates

KINDS = ("hcp_request", "follow_up", "meeting")
# Roles that work an assigned HCP panel (from the permission map, never a role name).
REP_ROLES = [r for r, perms in ROLE_PERMISSIONS.items() if Permission.HCP_READ_ASSIGNED in perms]
OPEN = ("open", "scheduled")
INTENTS = {
    "interested": "Interested",
    "request_meeting": "Requests a meeting",
    "need_info": "Needs more information",
    "need_evidence": "Needs supporting evidence",
    "not_now": "Not now",
    "decline": "Not interested",
}
OUTCOME_REASONS = {
    "interested": "Interested",
    "need_info": "Needs more information",
    "another_meeting": "Wants another meeting",
    "follow_up": "Follow-up required",
    "not_now": "Not now",
}
# Reasons that leave work to do.
FOLLOW_UP_REASONS = ("interested", "need_info", "another_meeting", "follow_up", "not_now")
MODES = {"in_person": Channel.REP_VISIT, "phone": "phone", "video": Channel.REP_VISIT}
MODE_LABELS = {"in_person": "In person", "phone": "Phone call", "video": "Video call"}
# How far back an HCP's meeting history goes.
HCP_MEETING_HISTORY_DAYS = 90
# A meeting's length (BIZ-01): chosen when booking; the default for older meetings.
CALENDAR_MINUTES = 30
DURATIONS = (15, 30, 45, 60, 90, 120)
NOT_NOW_DAYS = 30
# How long an open HCP meeting request can exempt a meeting from the contact limits.
REQUEST_EXEMPT_DAYS = 30


def error(code: str, message: str, http: int = status.HTTP_409_CONFLICT, **extra):
    return HTTPException(http, {"code": code, "message": message, **extra})


# --- Ownership -------------------------------------------------------------------------


def assigned_reps(db: Session, hcp_id: str) -> list[int]:
    """Active representatives currently assigned to the HCP, in a stable order."""
    return list(
        db.scalars(
            select(RepHcp.rep_user_id)
            .join(User, User.id == RepHcp.rep_user_id)
            .where(
                RepHcp.hcp_id == hcp_id,
                User.status == AccountStatus.ACTIVE,
                User.role.in_(REP_ROLES),
            )
            .order_by(RepHcp.rep_user_id)
        )
    )


def owner_for(db: Session, hcp_id: str, preferred: int | None) -> int | None:
    reps = assigned_reps(db, hcp_id)
    if preferred in reps:
        return preferred
    return reps[0] if reps else None


def reassign_open_work(db: Session, hcp_ids: list[str] | None = None) -> int:
    """Re-resolve owners of open work, e.g. after an assignment or account change."""
    query = select(HcpTask).where(HcpTask.status.in_(OPEN))
    if hcp_ids is not None:
        query = query.where(HcpTask.hcp_id.in_(hcp_ids))
    moved = 0
    for task in db.scalars(query):
        owner = owner_for(db, task.hcp_id, task.owner_user_id)
        if owner != task.owner_user_id:
            previous, task.owner_user_id = task.owner_user_id, owner
            moved += 1
            audit.record(
                db,
                "hcp_task_reassigned",
                "hcp_task",
                task.id,
                detail={"hcp_id": task.hcp_id, "from_user": previous, "to_user": owner},
            )
    return moved


def visible(user: User) -> Select:
    """Tasks a representative may see: those for HCPs currently assigned to them."""
    query = select(HcpTask)
    if can(user, Permission.HCP_READ_ALL):
        return query
    from app.commercial.territories import authorised_hcp_ids

    # An authorised external representative sees only their own work for that HCP (BIZ-11).
    return query.where(
        or_(
            HcpTask.hcp_id.in_(rbac.assigned_hcp_ids(user)),
            and_(
                HcpTask.hcp_id.in_(authorised_hcp_ids(user)),
                HcpTask.created_by_user_id == user.id,
            ),
        )
    )


def assigned_hcp(db: Session, user: User, hcp_id: str) -> Hcp:
    """An HCP this account may engage commercially (F-02): the representative's assigned HCPs
    and those they are authorised to engage from another territory. Reading every HCP
    (`hcp:read:all`, the administrator) never makes an HCP engageable; without
    `hcp:contact:propose` nothing is."""
    from app.commercial.territories import authorised_hcp_ids

    if not can(user, Permission.HCP_CONTACT_PROPOSE):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            {"code": "forbidden", "message": "Only the HCP's representative engages them."},
        )
    engageable = or_(
        Hcp.hcp_id.in_(rbac.assigned_hcp_ids(user)), Hcp.hcp_id.in_(authorised_hcp_ids(user))
    )
    hcp = db.scalar(select(Hcp).where(Hcp.hcp_id == hcp_id, engageable))
    if hcp is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "HCP not found")
    return hcp


def _audit(db: Session, user: User | None, action: str, task: HcpTask, **detail):
    audit.record(
        db,
        action,
        "hcp_task",
        task.id,
        actor=user.username if user else "system",
        actor_role=user.role if user else "system",
        reason=detail.pop("reason", None),
        detail={"hcp_id": task.hcp_id, "kind": task.kind, "status": task.status, **detail},
    )


def _content(db: Session, content_id: str | None) -> Content | None:
    if not content_id:
        return None
    c = db.get(Content, content_id)
    if c is None or c.audience != TargetType.HCP:
        raise error("invalid_field", "Unknown HCP content.", 422)
    return c


# --- HCP intent ------------------------------------------------------------------------


def from_intent(
    db: Session, hcp_user: User, interaction: Interaction, intent: str, note: str | None
):
    """The HCP's stated intent on a delivered item: recorded on the delivery and turned into
    work for the assigned representative."""
    if intent not in INTENTS:
        raise error("invalid_field", "Choose one of the offered answers.", 422)
    interaction.intent = intent
    interaction.note = (note or "").strip()[:500] or None
    _supersede_earlier_answer(db, hcp_user, interaction, intent)
    owner = owner_for(db, interaction.target_id, interaction.actor_user_id)
    today = clock.get_today(db)
    if intent == "decline":
        task = None
    else:
        task = HcpTask(
            hcp_id=interaction.target_id,
            kind="follow_up" if intent == "not_now" else "hcp_request",
            status="open",
            intent=intent,
            reason=INTENTS[intent],
            note=interaction.note,
            content_id=interaction.content_id,
            interaction_id=interaction.id,
            nba_id=interaction.nba_id,
            owner_user_id=owner,
            created_by_user_id=hcp_user.id,
            created_by_role=hcp_user.role,
            due_date=today + timedelta(days=NOT_NOW_DAYS) if intent == "not_now" else today,
            requested_by_hcp=intent == "request_meeting",
        )
        db.add(task)
        db.flush()
        _audit(db, hcp_user, "hcp_intent_received", task, intent=intent)
    return task


def _supersede_earlier_answer(db: Session, hcp_user: User, interaction: Interaction, intent: str):
    """A changed answer withdraws what the earlier one asked for: its open request or
    follow-up is cancelled, and a meeting already booked from a meeting request no longer
    counts as asked for by the HCP (so moving it respects the contact limits)."""
    for task in db.scalars(
        select(HcpTask).where(HcpTask.interaction_id == interaction.id, HcpTask.status.in_(OPEN))
    ):
        if task.kind in ("hcp_request", "follow_up") and task.created_by_user_id == hcp_user.id:
            task.status, task.outcome, task.completed_at = "cancelled", "superseded", utcnow()
            _audit(db, hcp_user, "hcp_task_cancelled", task, superseded_by=intent)
        elif task.kind == "meeting" and task.requested_by_hcp and intent != "request_meeting":
            task.requested_by_hcp = False
            _audit(db, hcp_user, "hcp_meeting_request_withdrawn", task, intent=intent)


def _exempting_request(source: HcpTask | None) -> bool:
    """Only an HCP's own meeting request, still open (unanswered) and at most
    `REQUEST_EXEMPT_DAYS` old, lets one meeting skip the contact limits."""
    return (
        source is not None
        and source.kind == "hcp_request"
        and source.status in OPEN
        and (source.requested_by_hcp or source.intent == "request_meeting")
        and source.created_at is not None
        and source.created_at >= utcnow() - timedelta(days=REQUEST_EXEMPT_DAYS)
    )


def _contact_gap(day_allowed: date):
    return error(
        "contact_gap",
        "Too soon for another contact: meetings you propose can be from "
        f"{clock.day_label(day_allowed)}.",
        next_allowed=day_allowed.isoformat(),
    )


# --- Representative actions --------------------------------------------------------------


def _parse_when(when: str, tz: str) -> tuple[datetime, str]:
    from app.core import jurisdiction

    tz = jurisdiction.canonical_zone((tz or "UTC").strip())
    try:
        zone = ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise error("invalid_field", "Unknown time zone.", 422) from exc
    try:
        local = datetime.fromisoformat(when)
    except ValueError as exc:
        raise error("invalid_field", "Give the date and time of the meeting.", 422) from exc
    if local.tzinfo is None:
        local = local.replace(tzinfo=zone)
    return local.astimezone(UTC).replace(tzinfo=None), tz


def create(db: Session, user: User, body: dict) -> HcpTask:
    """A follow-up, a meeting or a call the representative records."""
    from app.commercial import hcp_contact
    from app.commercial.contact import meeting_window

    hcp = assigned_hcp(db, user, body.get("hcp_id") or "")
    kind = body.get("kind")
    if kind not in ("follow_up", "meeting"):
        raise error("invalid_field", "Choose a follow-up or a meeting.", 422)
    content = _content(db, body.get("content_id"))
    reason = (body.get("reason") or "").strip()[:500]
    if not reason:
        raise error("invalid_field", "Say what the follow-up or meeting is for.", 422)
    task = HcpTask(
        hcp_id=hcp.hcp_id,
        kind=kind,
        reason=reason,
        note=(body.get("note") or "").strip()[:500] or None,
        content_id=content.content_id if content else None,
        owner_user_id=owner_for(db, hcp.hcp_id, user.id),
        created_by_user_id=user.id,
        created_by_role=user.role,
    )
    source = db.get(HcpTask, body["source_task_id"]) if body.get("source_task_id") else None
    if source is not None and source.hcp_id != hcp.hcp_id:
        source = None
    today = clock.get_today(db)
    if kind == "follow_up":
        try:
            due = date.fromisoformat(body.get("due_date") or "")
        except ValueError as exc:
            raise error("invalid_field", "Give the date the follow-up is due.", 422) from exc
        if due < today:
            raise error("invalid_field", "A follow-up cannot be due in the past.", 422)
        task.status, task.due_date = "open", due
    else:
        at, tz = _parse_when(body.get("scheduled_at") or "", body.get("timezone") or "UTC")
        if at <= utcnow():
            raise error("invalid_field", "A meeting must be in the future.", 422)
        mode = body.get("mode") or "in_person"
        if mode not in MODES:
            raise error("invalid_field", "Choose in person, phone or video.", 422)
        requested = _exempting_request(source)
        # An opted-out HCP is not approached. A meeting they asked for is theirs, unless they
        # opted out after asking: the latest choice wins.
        out_since = hcp_contact.opted_out_since(db, hcp, MODES[mode])
        if out_since is not None and not (requested and source.created_at > out_since):
            raise error("hcp_opted_out", gates.GATE_TEXT[gates.HCP_OPTED_OUT] + ".")
        if not requested:
            ok, first = meeting_window(db, hcp, at.date())
            if not ok:
                raise _contact_gap(first)
        duration = body.get("duration_minutes") or CALENDAR_MINUTES
        if duration not in DURATIONS:
            raise error("invalid_field", "Choose a meeting length from the list.", 422)
        task.status, task.scheduled_at, task.timezone, task.mode = "scheduled", at, tz, mode
        task.duration_minutes = duration
        task.requested_by_hcp = requested
        if body.get("pitch_content_id"):
            task.pitch_content_id = _pitch(db, hcp, body["pitch_content_id"], mode)
        task.due_date = at.date()
    if source is not None:
        task.answers_task_id = source.id
        task.interaction_id, task.nba_id = source.interaction_id, source.nba_id
        task.intent = source.intent
        task.content_id = task.content_id or source.content_id
    db.add(task)
    db.flush()
    _audit(db, user, f"hcp_{kind}_created", task, source_task_id=source.id if source else None)
    if source is not None and source.status in OPEN:
        # Answering an HCP's request with a meeting or a follow-up settles the request.
        source.status, source.completed_at = "done", utcnow()
        source.outcome = "answered"
        _audit(db, user, "hcp_task_completed", source, answered_by=task.id)
    return task


def _pitch(db: Session, hcp: Hcp, content_id: str, mode: str) -> str:
    """The approved pitch for a meeting: material that may be shown to this HCP now (approved,
    in date, cleared for the meeting's channel and the HCP's country, its product approved
    there). Re-checked whenever the HCP opens it."""
    from app.content import attachments

    c = db.get(Content, content_id)
    if c is None or c.audience != TargetType.HCP:
        raise error("invalid_field", "Unknown HCP content.", 422)
    failures = attachments.pitch_failures(db, hcp.hcp_id, c, MODES[mode])
    if failures:
        raise error(
            "pitch_not_allowed",
            f"This material cannot be presented in this meeting: {gates.describe(failures)}.",
            failures=failures,
        )
    return c.content_id


def meeting_options(db: Session, user: User, hcp_id: str, mode: str) -> dict:
    """What the meeting form offers for this HCP: the HCP's own time zone as the default and the
    canonical zones to choose from (F-06), and the approved HCP material that may be presented
    in this mode, with why the rest may not (F-05). The same checks run again at booking and
    whenever the HCP opens the files."""
    from app.content import attachments
    from app.core import jurisdiction

    if mode not in MODES:
        raise error("invalid_field", "Choose in person, phone or video.", 422)
    hcp = assigned_hcp(db, user, hcp_id)
    library = db.scalars(
        select(Content)
        .where(Content.audience == TargetType.HCP, Content.mlr_status == "approved")
        .order_by(Content.title)
    ).all()
    allowed, refused = [], []
    for c in library:
        failures = attachments.pitch_failures(db, hcp.hcp_id, c, MODES[mode])
        row = {
            "content_id": c.content_id,
            "version": c.version,
            "title": c.title,
            "classification": c.classification,
        }
        if failures:
            refused.append({**row, "failures": failures, "reason": gates.describe(failures)})
        else:
            allowed.append(row)
    return {
        "mode": mode,
        "hcp_time_zone": jurisdiction.time_zone(*jurisdiction.place_of(hcp)),
        "time_zones": jurisdiction.meeting_zones(),
        "allowed": allowed,
        "not_allowed": refused,
    }


def update(db: Session, user: User, task: HcpTask, body: dict) -> HcpTask:
    """Complete, reschedule or cancel."""
    action = body.get("action")
    # The HCP may be answering the same meeting: one decision at a time.
    db.refresh(task, with_for_update=True)
    if task.status not in OPEN:
        raise error("not_open", "This item is already closed.")
    if action == "cancel":
        reason = (body.get("note") or "").strip()
        if not reason:
            raise error("invalid_field", "Say why it is cancelled.", 422)
        task.status, task.note, task.completed_at = "cancelled", reason[:500], utcnow()
        task.outcome = "cancelled"
        _audit(db, user, "hcp_task_cancelled", task, reason=reason)
        return task
    if action == "reschedule":
        if task.kind == "meeting":
            at, tz = _parse_when(
                body.get("scheduled_at") or "", body.get("timezone") or task.timezone or "UTC"
            )
            if at <= utcnow():
                raise error("invalid_field", "A meeting must be in the future.", 422)
            from app.commercial import hcp_contact

            hcp = db.get(Hcp, task.hcp_id)
            out_since = hcp_contact.opted_out_since(db, hcp, MODES[task.mode or "in_person"])
            if out_since is not None and not (
                task.requested_by_hcp and task.created_at > out_since
            ):
                raise error("hcp_opted_out", gates.GATE_TEXT[gates.HCP_OPTED_OUT] + ".")
            if not task.requested_by_hcp:
                from app.commercial.contact import meeting_window

                ok, first = meeting_window(
                    db, db.get(Hcp, task.hcp_id), at.date(), exclude_task_id=task.id
                )
                if not ok:
                    raise _contact_gap(first)
            previous = task.scheduled_at
            task.scheduled_at, task.timezone, task.due_date = at, tz, at.date()
            # A new time is a new question for the HCP.
            task.hcp_response = task.hcp_responded_at = task.hcp_response_note = None
            _audit(db, user, "hcp_task_rescheduled", task, previous=str(previous), new=str(at))
        else:
            try:
                due = date.fromisoformat(body.get("due_date") or "")
            except ValueError as exc:
                raise error("invalid_field", "Give the new due date.", 422) from exc
            if due < clock.get_today(db):
                raise error("invalid_field", "A follow-up cannot be due in the past.", 422)
            previous, task.due_date = task.due_date, due
            _audit(db, user, "hcp_task_rescheduled", task, previous=str(previous), new=str(due))
        return task
    if action != "complete":
        raise error("invalid_field", "Unknown action.", 422)
    outcome = body.get("outcome") or "completed"
    if outcome not in (Outcome.COMPLETED, Outcome.NO_RESPONSE, Outcome.DECLINED, "answered"):
        raise error("invalid_field", "Unknown outcome.", 422)
    reason = body.get("outcome_reason") or None
    if reason is not None and reason not in OUTCOME_REASONS:
        raise error("invalid_field", "Unknown outcome reason.", 422)
    note = (body.get("note") or "").strip()[:500] or None
    task.status, task.completed_at = "done", utcnow()
    task.outcome, task.outcome_reason = outcome, reason
    if note:
        task.note = note
    if task.kind == "meeting":
        from app.engagement.delivery import now_on

        # A meeting or call held is a contact: it counts for the limits and for learning.
        interaction = Interaction(
            target_type=TargetType.HCP,
            target_id=task.hcp_id,
            channel=MODES.get(task.mode or "in_person", Channel.REP_VISIT),
            int_ts=now_on(db),
            type="call" if task.mode == "phone" else "rep_visit",
            outcome=outcome if outcome != "answered" else Outcome.COMPLETED,
            outcome_ts=now_on(db),
            content_id=task.content_id,
            source="rep",
            actor_user_id=user.id,
            outcome_reason=reason,
            note=note,
        )
        db.add(interaction)
        db.flush()
        task.interaction_id = interaction.id
    _audit(db, user, "hcp_task_completed", task, outcome=outcome, outcome_reason=reason)
    return task


def cancel_for_opt_out(db: Session, user: User, hcp: Hcp, channel: str | None) -> int:
    """Future meetings on a channel the HCP just opted out of (None: all promotional contact)
    are cancelled, asked-for ones included: the latest choice wins (owner decision
    2026-10-31). A meeting already past stays for its outcome."""
    cancelled = 0
    for task in db.scalars(
        select(HcpTask).where(
            HcpTask.hcp_id == hcp.hcp_id,
            HcpTask.kind == "meeting",
            HcpTask.status == "scheduled",
            HcpTask.scheduled_at > utcnow(),
        )
    ):
        if channel is not None and MODES.get(task.mode or "in_person") != channel:
            continue
        task.status, task.outcome, task.completed_at = "cancelled", "hcp_opted_out", utcnow()
        _audit(db, user, "hcp_meeting_cancelled_opt_out", task, channel=channel)
        cancelled += 1
    return cancelled


# --- The HCP's side of a meeting -------------------------------------------------------------


def hcp_meetings(db: Session, hcp_user: User) -> list[HcpTask]:
    """Meetings booked with this HCP: every open one, and the last
    `HCP_MEETING_HISTORY_DAYS` days of the rest."""
    since = utcnow() - timedelta(days=HCP_MEETING_HISTORY_DAYS)
    return list(
        db.scalars(
            select(HcpTask)
            .where(
                HcpTask.hcp_id == hcp_user.hcp_id,
                HcpTask.kind == "meeting",
                or_(HcpTask.status.in_(OPEN), HcpTask.scheduled_at >= since),
            )
            .order_by(HcpTask.scheduled_at, HcpTask.id)
        )
    )


def meetings_waiting(db: Session, hcp_id: str) -> int:
    """Upcoming meetings the HCP has not answered yet."""
    return db.scalar(
        select(func.count())
        .select_from(HcpTask)
        .where(
            HcpTask.hcp_id == hcp_id,
            HcpTask.kind == "meeting",
            HcpTask.status == "scheduled",
            HcpTask.scheduled_at > utcnow(),
            HcpTask.hcp_response.is_(None),
        )
    )


def own_meeting(db: Session, hcp_user: User, task_id: int) -> HcpTask:
    task = db.get(HcpTask, task_id)
    if task is None or task.kind != "meeting" or task.hcp_id != hcp_user.hcp_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Meeting not found")
    return task


def respond(db: Session, hcp_user: User, task: HcpTask, response: str, note: str | None) -> HcpTask:
    """The HCP accepts or declines an upcoming meeting. A decline cancels it; with a note (a
    reason or a better time) the representative gets a follow-up to offer another time."""
    if response not in ("accept", "decline"):
        raise error("invalid_field", "Accept or decline the meeting.", 422)
    # The representative may be moving or cancelling it: one decision at a time.
    db.refresh(task, with_for_update=True)
    if task.status != "scheduled":
        raise error("not_open", "This meeting is no longer scheduled.")
    if task.scheduled_at <= utcnow():
        raise error("meeting_started", "This meeting has already started.")
    note = (note or "").strip()[:500] or None
    task.hcp_response = "accepted" if response == "accept" else "declined"
    task.hcp_responded_at, task.hcp_response_note = utcnow(), note
    if response == "accept":
        _audit(db, hcp_user, "hcp_meeting_accepted", task, note_given=note is not None)
        return task
    task.status, task.outcome, task.completed_at = "cancelled", "declined_by_hcp", utcnow()
    follow_up = None
    if note:
        follow_up = HcpTask(
            hcp_id=task.hcp_id,
            kind="follow_up",
            status="open",
            reason="Declined a meeting: offer another time",
            note=note,
            content_id=task.content_id,
            interaction_id=task.interaction_id,
            nba_id=task.nba_id,
            owner_user_id=owner_for(db, task.hcp_id, task.owner_user_id),
            created_by_user_id=hcp_user.id,
            created_by_role=hcp_user.role,
            due_date=clock.get_today(db),
        )
        db.add(follow_up)
        db.flush()
    _audit(
        db,
        hcp_user,
        "hcp_meeting_declined",
        task,
        note_given=note is not None,
        follow_up_task_id=follow_up.id if follow_up else None,
    )
    return task


def _hcp_state(t: HcpTask) -> str:
    if t.status == "done":
        return "held"
    if t.status == "cancelled":
        return {"declined_by_hcp": "declined", "hcp_opted_out": "cancelled_opt_out"}.get(
            t.outcome or "", "cancelled"
        )
    if t.scheduled_at is not None and t.scheduled_at <= utcnow():
        return "past"
    return t.hcp_response or "waiting"


def hcp_meeting_out(db: Session, t: HcpTask) -> dict:
    """A meeting as the HCP sees it: when, how, with whom, about what, and where it stands.
    The representative's own reason and notes stay with the representative."""
    owner = db.get(User, t.owner_user_id) if t.owner_user_id else None
    content = db.get(Content, t.content_id) if t.content_id else None
    state = _hcp_state(t)
    return {
        "id": t.id,
        "scheduled_at": t.scheduled_at,
        "timezone": t.timezone,
        "mode": t.mode,
        "mode_label": MODE_LABELS.get(t.mode or "in_person"),
        "duration_minutes": (t.duration_minutes or CALENDAR_MINUTES)
        if t.kind == "meeting"
        else None,
        "representative": owner.display_name if owner else None,
        "content": {"content_id": content.content_id, "title": content.title} if content else None,
        "requested_by_hcp": t.requested_by_hcp,
        "state": state,
        "response": t.hcp_response,
        "responded_at": t.hcp_responded_at,
        "response_note": t.hcp_response_note,
        "can_respond": state in ("waiting", "accepted"),
        "pitch": _hcp_pitch(db, t),
    }


def _pitch_out(db: Session, content_id: str | None) -> dict | None:
    if not content_id:
        return None
    c = db.get(Content, content_id)
    return {"content_id": c.content_id, "title": c.title, "version": c.version} if c else None


def _hcp_pitch(db: Session, t: HcpTask) -> dict | None:
    """What the HCP sees of the pitch: its title and files while it stays open for them;
    otherwise only that it is no longer available. Never the internal purpose or targeting."""
    if not t.pitch_content_id or t.status == "cancelled":
        return None
    from app.content import attachments

    c = db.get(Content, t.pitch_content_id)
    files = attachments.hcp_files(db, t.hcp_id, c, MODES.get(t.mode or "in_person"))
    if files is None:
        return {"available": False, "title": None, "files": []}
    return {"available": True, "title": c.title, "files": files}


def _ics_text(value: str) -> str:
    return value.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def calendar_file(t: HcpTask, summary: str, description: str) -> str:
    """One meeting as an iCalendar (RFC 5545) file, in UTC. Nothing is sent: the person saves
    it to their own calendar."""
    if t.kind != "meeting" or t.status != "scheduled" or t.scheduled_at is None:
        raise error("not_open", "Only a scheduled meeting can be saved to a calendar.")
    stamp = "%Y%m%dT%H%M%SZ"
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//MedevraView//HCP meetings//EN",
        "METHOD:PUBLISH",
        "BEGIN:VEVENT",
        f"UID:hcp-task-{t.id}@nba-poc",
        f"DTSTAMP:{utcnow().strftime(stamp)}",
        f"DTSTART:{t.scheduled_at.strftime(stamp)}",
        f"DURATION:PT{t.duration_minutes or CALENDAR_MINUTES}M",
        f"SUMMARY:{_ics_text(summary)}",
        f"DESCRIPTION:{_ics_text(description)}",
        f"LOCATION:{_ics_text(MODE_LABELS.get(t.mode or 'in_person', ''))}",
        "END:VEVENT",
        "END:VCALENDAR",
    ]
    return "\r\n".join(lines) + "\r\n"


def hcp_calendar(db: Session, t: HcpTask) -> str:
    owner = db.get(User, t.owner_user_id) if t.owner_user_id else None
    rep = owner.display_name if owner else "your medical representative"
    return calendar_file(
        t,
        f"Meeting with {rep}",
        f"{MODE_LABELS.get(t.mode or 'in_person')} with your medical representative, {rep}. "
        f"Booked in the {t.timezone or 'UTC'} time zone.",
    )


def rep_calendar(db: Session, t: HcpTask) -> str:
    name = _hcp_name(db.get(Hcp, t.hcp_id)) or t.hcp_id
    return calendar_file(
        t,
        f"Meeting with {name}",
        f"{MODE_LABELS.get(t.mode or 'in_person')}. {t.reason or ''}".strip(),
    )


def task_out(db: Session, user: User, t: HcpTask, names: dict[int, str] | None = None) -> dict:
    hcp = db.get(Hcp, t.hcp_id)
    content = db.get(Content, t.content_id) if t.content_id else None
    owner = db.get(User, t.owner_user_id) if t.owner_user_id else None
    today = clock.get_today(db)
    overdue = t.status in OPEN and t.due_date is not None and t.due_date < today
    return {
        "id": t.id,
        "hcp_id": t.hcp_id,
        "hcp_name": _hcp_name(hcp),
        "kind": t.kind,
        "status": t.status,
        "intent": t.intent,
        "intent_label": INTENTS.get(t.intent) if t.intent else None,
        "reason": t.reason,
        "note": t.note,
        "content": None
        if content is None
        else {
            "content_id": content.content_id,
            "version": content.version,
            "title": content.title,
            "product": content.product,
            "status": content.mlr_status,
        },
        "owner": "You" if t.owner_user_id == user.id else (owner.display_name if owner else None),
        "yours": t.owner_user_id == user.id,
        "from_hcp": t.created_by_role == "hcp",
        "due_date": t.due_date,
        "scheduled_at": t.scheduled_at,
        "timezone": t.timezone,
        "mode": t.mode,
        "mode_label": MODE_LABELS.get(t.mode) if t.mode else None,
        "duration_minutes": (t.duration_minutes or CALENDAR_MINUTES)
        if t.kind == "meeting"
        else None,
        "answers_task_id": t.answers_task_id,
        "requested_by_hcp": t.requested_by_hcp,
        "pitch": _pitch_out(db, t.pitch_content_id),
        "hcp_response": t.hcp_response,
        "hcp_responded_at": t.hcp_responded_at,
        "hcp_response_note": t.hcp_response_note,
        "overdue": overdue,
        "due_today": t.status in OPEN and t.due_date == today,
        "outcome": t.outcome,
        "outcome_reason": t.outcome_reason,
        "completed_at": t.completed_at,
        "created_at": t.created_at,
        "nba_id": t.nba_id,
        "interaction_id": t.interaction_id,
    }


def _hcp_name(hcp: Hcp | None) -> str | None:
    if hcp is None:
        return None
    from app.services.serializers import hcp_name

    return hcp_name(hcp)
