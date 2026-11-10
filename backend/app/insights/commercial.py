"""Commercial measurement for the pharma domain (BIZ-09, owner decisions 2026-10-31).

Built only from records the platform already keeps: HCP deliveries (`interaction`, source
"nba"), the HCP's stated intent on them, HCP work (`hcp_task`: requests, follow-ups, meetings),
logged visits and calls (`interaction`, source "rep"), content versions and MLR reviews. No
prescribing or sales figure is used or implied. Every figure covers one date range
[since, until] (UTC days) and one scope: a representative's own work, or every representative
for an administrator. Administrator bulk sends are never counted as a representative's work.

Engagement measures (definitions approved 2026-10-31; each record counted once). A
"delivery" is one HCP message a representative sent from a recommendation; a "linked meeting"
is one booked from that delivery's HCP request, found by the recommendation id it carries
(it survives completion) or the delivery id. A meeting links to at most one delivery; a meeting
with no delivery is "rep-initiated". Every percentage needs a denominator of at least
`MIN_DENOMINATOR`; below it the rate is None with status "too_few", and the numerator and
denominator are always returned.

- Meeting conversion: eligible = deliveries in the range sent at least `CONVERSION_DAYS` ago;
  converted = eligible deliveries with a linked meeting booked (created) after the delivery and
  within `CONVERSION_DAYS` of it, not cancelled (by the representative, the HCP declining, or an
  opt-out). Waiting, accepted, held, no-show and time-passed meetings count. Deliveries still
  in their window and rep-initiated meetings are reported, not rated.
- Meeting request conversion: "request a meeting" requests created in the range. Resolved
  (answered or closed by the representative) is the denominator; pending ones and ones the HCP
  withdrew (changed their answer) are reported apart. Converted = resolved requests with a
  meeting on the same recommendation, booked after the request, not cancelled now.
- Engagement funnel (all channels): each delivery in the range at its furthest stage: no
  answer, answered (not now / not interested), positive answer, meeting booked (active), meeting
  held. A declined or cancelled meeting never moves a delivery up; those are counted apart.
  Quality = eligible portal deliveries (at least `QUALITY_DAYS` old) with a positive answer or a
  held linked meeting / eligible portal deliveries.
- Meeting completion: meetings created in the range (linked and rep-initiated), each in one
  state; completion = held / (held + no-show + time passed without an outcome). A rescheduled
  meeting is the same row, judged by its current time.
- Follow-up closure: follow-ups due in the range and not cancelled; closure = done / due, on
  time = done by the due date / due.

MR time saved (an estimate, never a measured result or a benchmark): six activities, a manual
and a with-platform minute value each (`mr_time_saved_minutes`, engine settings, initial
illustrative values approved 2026-10-31; a value changed from the default is shown as
customer-measured). Saved = sum of (manual - with platform) x volume, volumes counted from
records in the range, each record in one activity only (Business_Reverse_KT.md section 9). MLR
turnaround is elapsed time and is reported apart; it is never added to MR time saved.
"""

from datetime import date, datetime, time, timedelta

from sqlalchemy import Select, and_, func, or_, select
from sqlalchemy.orm import Session

from app.core import clock, engine_config, rbac
from app.core.permissions import Permission, can
from app.insights import typical
from app.models import Content, ContentReview, Hcp, HcpTask, Interaction, User
from app.models.enums import Role, TargetType
from app.models.tables import utcnow

POSITIVE = ("interested", "request_meeting", "need_info", "need_evidence")
DEFAULT_DAYS, MAX_DAYS = 90, 366
# Owner decisions 2026-10-31 (BIZ-09 refinement).
CONVERSION_DAYS = 30
QUALITY_DAYS = 14
MIN_DENOMINATOR = 10
QUALITY_CHANNELS = ("portal",)
STAGES = (
    ("delivered", "Delivered, no answer"),
    ("answered", "Answered (not now, not interested)"),
    ("positive", "Positive answer"),
    ("meeting_scheduled", "Meeting booked (active)"),
    ("meeting_held", "Meeting held"),
)
MEETING_STATES = (
    ("waiting", "Waiting for the HCP's answer"),
    ("accepted", "Accepted by the HCP"),
    ("declined", "Declined by the HCP"),
    ("cancelled", "Cancelled by the representative"),
    ("cancelled_opt_out", "Cancelled: HCP opted out"),
    ("held", "Held"),
    ("no_show", "No-show"),
    ("no_outcome", "Time passed, no outcome logged"),
)
ACTIVITIES = (
    ("find_hcps", "Finding and prioritising suitable HCPs", "per distinct HCP engaged"),
    ("prepare_proposal", "Preparing a new proposal and its material", "per new content proposal"),
    ("find_material", "Finding the current approved material", "per send"),
    ("mlr_effort", "Obtaining MLR approval (the representative's own effort)", "per new proposal"),
    ("coordinate_meeting", "Coordinating a meeting and its follow-up", "per meeting"),
    ("record_outcome", "Recording the outcome and reporting it", "per logged outcome"),
)
DECISIONS = ("approve", "confirm_minor", "request_changes", "reject")


class RangeError(ValueError):
    pass


def date_range(since: date | None, until: date | None, today: date) -> tuple[date, date]:
    until = until or today
    since = since or until - timedelta(days=DEFAULT_DAYS - 1)
    if since > until:
        raise RangeError("The start date must not be after the end date.")
    if (until - since).days >= MAX_DAYS:
        raise RangeError(f"The range may cover at most {MAX_DAYS} days.")
    return since, until


def _bounds(since: date, until: date) -> tuple[datetime, datetime]:
    return datetime.combine(since, time.min), datetime.combine(until + timedelta(days=1), time.min)


def _rate(n: int, d: int) -> float | None:
    return round(n / d, 4) if d else None


def measure(numerator: int, denominator: int) -> dict:
    """A rate with its counts, or "too_few" below the minimum denominator."""
    enough = denominator >= MIN_DENOMINATOR
    return {
        "numerator": numerator,
        "denominator": denominator,
        "rate": _rate(numerator, denominator) if enough else None,
        "status": "rated" if enough else "too_few",
    }


def _reps(db: Session, user: User) -> list[int]:
    """Whose work is measured: the representative themself, or every representative."""
    if can(user, Permission.HCP_READ_ALL):
        return list(db.scalars(select(User.id).where(User.role == Role.MEDICAL_REP)))
    return [user.id]


def _hcp_scope(user: User, column):
    return rbac.hcp_filter(user, column)


def _deliveries(user: User, reps: list[int], start: datetime, end: datetime) -> Select:
    return select(Interaction).where(
        Interaction.target_type == TargetType.HCP,
        Interaction.source == "nba",
        Interaction.actor_user_id.in_(reps),
        Interaction.int_ts >= start,
        Interaction.int_ts < end,
        _hcp_scope(user, Interaction.target_id),
    )


def _tasks(user: User, kind: str) -> Select:
    return select(HcpTask).where(HcpTask.kind == kind, _hcp_scope(user, HcpTask.hcp_id))


def meeting_state(t: HcpTask, now: datetime) -> str:
    if t.status == "cancelled":
        return {"declined_by_hcp": "declined", "hcp_opted_out": "cancelled_opt_out"}.get(
            t.outcome or "", "cancelled"
        )
    if t.status == "done":
        return "no_show" if t.outcome == "no_response" else "held"
    if t.scheduled_at is not None and t.scheduled_at <= now:
        return "no_outcome"
    return t.hcp_response or "waiting"


def _linked_meetings(db: Session, deliveries: list[Interaction]) -> dict[int, list[HcpTask]]:
    """delivery id -> meetings booked from it, each meeting assigned to one delivery only."""
    by_nba = {d.nba_id: d.id for d in deliveries if d.nba_id}
    ids = {d.id for d in deliveries}
    out: dict[int, list[HcpTask]] = {}
    if not deliveries:
        return out
    for m in db.scalars(
        select(HcpTask).where(
            HcpTask.kind == "meeting",
            or_(HcpTask.nba_id.in_(list(by_nba)), HcpTask.interaction_id.in_(list(ids))),
        )
    ):
        delivery = by_nba.get(m.nba_id) if m.nba_id in by_nba else m.interaction_id
        if delivery in ids:
            out.setdefault(delivery, []).append(m)
    return out


def _active(m: HcpTask) -> bool:
    """Booked and not cancelled (by the representative, the HCP declining, or an opt-out)."""
    return m.status != "cancelled"


def _held(m: HcpTask, now: datetime) -> bool:
    return meeting_state(m, now) == "held"


def engagement(db: Session, user: User, since: date, until: date) -> dict:
    start, end = _bounds(since, until)
    now = utcnow()
    reps = _reps(db, user)
    deliveries = db.scalars(_deliveries(user, reps, start, end)).all()
    linked = _linked_meetings(db, deliveries)
    linked_ids = {m.id for ms in linked.values() for m in ms}

    # Meeting conversion: deliveries old enough for their whole window.
    window = timedelta(days=CONVERSION_DAYS)
    eligible = [d for d in deliveries if d.int_ts <= now - window]
    converted = [
        d
        for d in eligible
        if any(
            _active(m) and d.int_ts <= m.created_at <= d.int_ts + window
            for m in linked.get(d.id, [])
        )
    ]

    # Meetings created in the range: linked to a delivery, or rep-initiated.
    meetings = db.scalars(
        _tasks(user, "meeting").where(
            HcpTask.created_at >= start,
            HcpTask.created_at < end,
            HcpTask.created_by_user_id.in_(reps),
        )
    ).all()
    linked_any = {
        m.id
        for m in db.scalars(
            select(HcpTask).where(
                HcpTask.id.in_([m.id for m in meetings]),
                or_(
                    HcpTask.nba_id.is_not(None),
                    HcpTask.interaction_id.in_(
                        select(Interaction.id).where(Interaction.source == "nba")
                    ),
                ),
            )
        )
    } | linked_ids
    rep_initiated = [m for m in meetings if m.id not in linked_any]

    def states_of(rows: list[HcpTask]) -> dict[str, int]:
        counts = dict.fromkeys((k for k, _ in MEETING_STATES), 0)
        for m in rows:
            counts[meeting_state(m, now)] += 1
        return counts

    states = states_of(meetings)
    due = states["held"] + states["no_show"] + states["no_outcome"]

    # Meeting request conversion.
    requests = db.scalars(
        _tasks(user, "hcp_request").where(
            HcpTask.intent == "request_meeting",
            HcpTask.created_at >= start,
            HcpTask.created_at < end,
            HcpTask.owner_user_id.in_(reps),
        )
    ).all()
    pending = [r for r in requests if r.status == "open"]
    withdrawn = [r for r in requests if r.status == "cancelled" and r.outcome == "superseded"]
    resolved = [r for r in requests if r not in pending and r not in withdrawn]
    # BIZ-09: a meeting booked from a request names it (`answers_task_id`); meetings booked
    # before that link existed are matched by recommendation, as before.
    by_request: dict[int, list[HcpTask]] = {}
    answering: dict[int, list[HcpTask]] = {}
    if resolved:
        for m in db.scalars(
            select(HcpTask).where(
                HcpTask.kind == "meeting",
                or_(
                    HcpTask.answers_task_id.in_([r.id for r in resolved]),
                    HcpTask.nba_id.in_([r.nba_id for r in resolved if r.nba_id]),
                ),
            )
        ):
            if m.answers_task_id is not None:
                by_request.setdefault(m.answers_task_id, []).append(m)
            elif m.nba_id is not None:
                answering.setdefault(m.nba_id, []).append(m)

    def request_answered(r: HcpTask) -> bool:
        if r.id in by_request:
            return any(_active(m) for m in by_request[r.id])
        return any(_active(m) and m.created_at >= r.created_at for m in answering.get(r.nba_id, []))

    request_converted = [r for r in resolved if request_answered(r)]

    # Engagement funnel (all channels) and quality (eligible portal deliveries).
    stages = dict.fromkeys((k for k, _ in STAGES), 0)
    lost_meetings = 0
    for d in deliveries:
        ms = linked.get(d.id, [])
        if any(_held(m, now) for m in ms):
            stage = "meeting_held"
        elif any(_active(m) for m in ms):
            stage = "meeting_scheduled"
        elif d.intent in POSITIVE:
            stage = "positive"
        elif d.intent:
            stage = "answered"
        else:
            stage = "delivered"
        lost_meetings += bool(ms) and not any(_active(m) for m in ms)
        stages[stage] += 1
    quality_window = timedelta(days=QUALITY_DAYS)
    quality_eligible = [
        d for d in deliveries if d.channel in QUALITY_CHANNELS and d.int_ts <= now - quality_window
    ]
    quality_good = [
        d
        for d in quality_eligible
        if d.intent in POSITIVE or any(_held(m, now) for m in linked.get(d.id, []))
    ]

    follow_ups = db.scalars(
        _tasks(user, "follow_up").where(
            HcpTask.due_date >= since,
            HcpTask.due_date <= until,
            HcpTask.status != "cancelled",
            or_(HcpTask.owner_user_id.in_(reps), HcpTask.created_by_user_id.in_(reps)),
        )
    ).all()
    done = [f for f in follow_ups if f.status == "done"]
    on_time = [f for f in done if f.completed_at and f.completed_at.date() <= f.due_date]

    def state_list(counts: dict[str, int]) -> list[dict]:
        return [{"key": k, "label": label, "value": counts[k]} for k, label in MEETING_STATES]

    return {
        "min_denominator": MIN_DENOMINATOR,
        "meeting_conversion": {
            **measure(len(converted), len(eligible)),
            "window_days": CONVERSION_DAYS,
            "deliveries": len(deliveries),
            "in_window": len(deliveries) - len(eligible),
        },
        "request_conversion": {
            **measure(len(request_converted), len(resolved)),
            "requests": len(requests),
            "pending": len(pending),
            "withdrawn": len(withdrawn),
        },
        "meetings": {
            "scheduled": len(meetings),
            "linked": len(meetings) - len(rep_initiated),
            "rep_initiated": len(rep_initiated),
            "states": state_list(states),
            "rep_initiated_states": state_list(states_of(rep_initiated)),
            "completion": measure(states["held"], due),
        },
        "follow_ups": {
            "closure": measure(len(done), len(follow_ups)),
            "on_time": measure(len(on_time), len(follow_ups)),
        },
        "quality": {
            "deliveries": len(deliveries),
            "stages": [{"key": k, "label": label, "value": stages[k]} for k, label in STAGES],
            "cancelled_or_declined_meetings": lost_meetings,
            "window_days": QUALITY_DAYS,
            "channels": list(QUALITY_CHANNELS),
            **measure(len(quality_good), len(quality_eligible)),
        },
    }


def _volumes(db: Session, user: User, since: date, until: date) -> dict[str, int]:
    start, end = _bounds(since, until)
    reps = _reps(db, user)
    sends = db.scalars(_deliveries(user, reps, start, end)).all()
    # New proposals: lineages whose first submission by these representatives is in range.
    first = (
        select(Content.lineage_id, func.min(Content.submitted_at).label("first"))
        .where(
            Content.origin == "submitted",
            Content.author_user_id.in_(reps),
            Content.submitted_at.is_not(None),
        )
        .group_by(Content.lineage_id)
        .subquery()
    )
    lineages = list(
        db.scalars(select(first.c.lineage_id).where(first.c.first >= start, first.c.first < end))
    )
    decided = db.scalar(
        select(func.count(func.distinct(Content.lineage_id)))
        .join(ContentReview, ContentReview.content_id == Content.content_id)
        .where(
            Content.lineage_id.in_(lineages),
            ContentReview.decision.in_(DECISIONS),
            ContentReview.ts < end,
        )
    )
    meetings = db.scalar(
        select(func.count())
        .select_from(HcpTask)
        .where(
            HcpTask.kind == "meeting",
            HcpTask.created_by_user_id.in_(reps),
            HcpTask.created_at >= start,
            HcpTask.created_at < end,
            _hcp_scope(user, HcpTask.hcp_id),
        )
    )
    outcomes = db.scalar(
        select(func.count())
        .select_from(Interaction)
        .where(
            Interaction.target_type == TargetType.HCP,
            Interaction.source == "rep",
            Interaction.actor_user_id.in_(reps),
            Interaction.outcome_ts >= start,
            Interaction.outcome_ts < end,
            _hcp_scope(user, Interaction.target_id),
        )
    )
    return {
        "find_hcps": len({s.target_id for s in sends}),
        "prepare_proposal": len(lineages),
        "find_material": len(sends),
        "mlr_effort": decided or 0,
        "coordinate_meeting": meetings or 0,
        "record_outcome": outcomes or 0,
    }


def time_saved(db: Session, user: User, since: date, until: date) -> dict:
    values = engine_config.get_config(db, "mr_time_saved_minutes")
    defaults = engine_config.DEFAULTS["mr_time_saved_minutes"]
    volumes = _volumes(db, user, since, until)
    rows, total = [], 0
    replaced = 0
    for key, label, unit in ACTIVITIES:
        v, d = values[key], defaults[key]
        sources = {
            part: ("customer_measured" if v[part] != d[part] else "default_estimate")
            for part in ("manual", "platform")
        }
        replaced += sum(1 for s in sources.values() if s == "customer_measured")
        saved = (v["manual"] - v["platform"]) * volumes[key]
        total += saved
        rows.append(
            {
                "key": key,
                "label": label,
                "unit": unit,
                "manual_minutes": v["manual"],
                "platform_minutes": v["platform"],
                "saved_per_unit": v["manual"] - v["platform"],
                "volume": volumes[key],
                "saved_minutes": saved,
                "saved_hours": round(saved / 60, 1),
                "sources": sources,
            }
        )
    hcp_ids = _engaged_hcps(db, user, since, until)
    synthetic = bool(hcp_ids) and all(
        origin == "synthetic"
        for origin in db.scalars(select(Hcp.origin).where(Hcp.hcp_id.in_(hcp_ids)))
    )
    return {
        "label": "Estimate",
        "activities": rows,
        "total_minutes": total,
        "total_hours": round(total / 60, 1),
        "values_total": 2 * len(ACTIVITIES),
        "values_customer_measured": replaced,
        "synthetic": synthetic,
        "note": (
            "Estimated time saved: initial illustrative per-unit values approved 2026-10-31, "
            "multiplied by platform activity in the range. Not a measured result and not an "
            "industry benchmark."
            + (" Based on synthetic activity: illustrative only." if synthetic else "")
        ),
    }


def _engaged_hcps(db: Session, user: User, since: date, until: date) -> set[str]:
    start, end = _bounds(since, until)
    reps = _reps(db, user)
    return set(
        db.scalars(
            select(Interaction.target_id).where(
                and_(
                    Interaction.target_type == TargetType.HCP,
                    Interaction.actor_user_id.in_(reps),
                    Interaction.int_ts >= start,
                    Interaction.int_ts < end,
                    _hcp_scope(user, Interaction.target_id),
                )
            )
        )
    )


def overview(db: Session, user: User, since: date | None, until: date | None) -> dict:
    since, until = date_range(since, until, clock.get_today(db))
    return {
        "since": since,
        "until": until,
        "scope": "all" if can(user, Permission.HCP_READ_ALL) else "own",
        "engagement": engagement(db, user, since, until),
        "time_saved": time_saved(db, user, since, until),
        # Elapsed time from submission to decision, all MLR work: never MR time saved.
        "mlr_turnaround": turnaround(db, since, until),
    }


def turnaround(db: Session, since: date, until: date) -> dict:
    """MLR elapsed days from submission to decision, for versions decided in the range."""
    start, end = _bounds(since, until)
    rows = db.scalars(
        select(Content).where(
            Content.submitted_at.is_not(None),
            Content.decided_at >= start,
            Content.decided_at < end,
        )
    ).all()
    days = [
        round((c.decided_at - c.submitted_at).total_seconds() / 86400, 1)
        for c in rows
        if c.decided_at >= c.submitted_at
    ]
    return {
        "label": "Elapsed time, not representative time",
        "decided": len(days),
        "summary": typical(days),
    }
