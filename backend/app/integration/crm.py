"""The hand-off to a CRM or marketing-automation system: a governed, read-only feed.

The engine sits on top of a client's CRM (field guide §08, §09): it decides and explains, a
person approves, and the downstream system executes and records. This module is that boundary
in its first form, with no connection to a real CRM: one record per recommendation that a
person approved (and, once delivered, its delivery and outcome), exported as JSON or CSV.

What crosses the boundary is fixed by `FIELDS` (the documented field map) and nothing else:

- Stable identifiers (`record_id` = "NBA-<id>", content id and version, cycle id), status,
  scheduled, approval, delivery and outcome times (UTC, ISO 8601), action, channel, origin.
- HCP records add the HCP id and NPI (a public registry number) and the content title.
- Patient records carry only the internal pseudonymous patient id. Never a name, date of
  birth, contact detail, condition, medicine name, adherence figure, delivered wording or
  rationale text: those stay inside the engine.
- `synthetic` says whether the record belongs to the synthetic demo population.
- HCP records also carry what happened next (BIZ-07): the HCP's stated intent on the delivery,
  whether they asked for a meeting, and the meeting and follow-up started from it (status,
  time, mode, the HCP's answer), with `related_work` pointing at the HCP-work records.

A second feed, `hcp_work` (`HCP_WORK_FIELDS`), carries the commercial work itself: HCP requests,
follow-ups and meetings (`hcp_task`), including meetings a representative booked without a
recommendation. Codes, dates and statuses only: never the representative's purpose or notes,
the HCP's free-text note, or a cancellation reason, which stay inside the engine. A value the
engine does not hold is left empty, never guessed.

Scope is the reader's own recommendation scope (`core/rbac.nba_filter`); every export is
audited with its parameters and row count. Recommendations nobody approved (generated, ready,
blocked, rejected, expired) are never handed off.
"""

import csv
import io
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core import rbac
from app.models import Content, Hcp, HcpTask, Interaction, Nba, Patient, User
from app.models.enums import NbaStatus, PatientOrigin, TargetType
from app.nba.rationale import ACTION_LABEL

HANDED_OFF = (NbaStatus.APPROVED, NbaStatus.SENT, NbaStatus.RESPONDED)
FEEDS = ("recommendations", "hcp_work")
HCP_WORK_STATUSES = ("open", "scheduled", "done", "cancelled")
MAX_ROWS = 5000
MAX_RANGE_DAYS = 366
DEFAULT_RANGE_DAYS = 30


@dataclass(frozen=True)
class Field:
    name: str
    type: str
    description: str
    crm_use: str
    hcp_only: bool = False


FIELDS: tuple[Field, ...] = (
    Field(
        "record_id",
        "string",
        "Stable id of this hand-off record (NBA-<id>)",
        "External id / upsert key",
    ),
    Field(
        "recommendation_id",
        "integer",
        "Recommendation id in the engine",
        "Reference back to the engine",
    ),
    Field("cycle_id", "integer", "Engine cycle that produced it", "Batch reference"),
    Field(
        "origin",
        "string",
        "engine, or rep (proposed by a representative)",
        "Source of the suggestion",
    ),
    Field("target_type", "string", "HCP or PATIENT", "Which object the record attaches to"),
    Field(
        "target_id",
        "string",
        "Internal id (HCP_..., or a pseudonymous PAT_... id)",
        "Account / contact match key",
    ),
    Field(
        "hcp_npi",
        "string",
        "NPI of the HCP (public registry number)",
        "Account match key",
        hcp_only=True,
    ),
    Field(
        "action",
        "string",
        "Action code (refill_nudge, share_study, ...)",
        "Suggestion or task type",
    ),
    Field("action_label", "string", "Action in words", "Suggestion title"),
    Field("channel", "string", "email, sms, portal, phone or rep_visit", "Channel / activity type"),
    Field("content_id", "string", "MLR-approved content id", "Approved document reference"),
    Field(
        "content_classification",
        "string",
        "promotional (names a catalogue product) or educational",
        "Promotional / non-promotional flag",
    ),
    Field(
        "product_code",
        "string",
        "Catalogue product code (PRD_...) of promotional content; empty for educational",
        "Product reference",
        hcp_only=True,
    ),
    Field("content_version", "integer", "Version of that content", "Approved document version"),
    Field(
        "content_title", "string", "Title of the approved content", "Document name", hcp_only=True
    ),
    Field("status", "string", "approved, sent or responded", "Suggestion / task status"),
    Field("scheduled_for", "date", "Day the action is due (never before it)", "Due date"),
    Field("approved_at", "datetime", "When a person approved it (UTC)", "Accepted date"),
    Field("approved_by_role", "string", "Role of the approver, never their identity", "Owner role"),
    Field("sent_at", "datetime", "When it was delivered (UTC), if delivered", "Activity date"),
    Field(
        "outcome",
        "string",
        "Captured response, if any. HCP: as captured (opened, clicked, replied, ...). "
        "Patient: engaged, no_response or declined only",
        "Activity outcome",
    ),
    Field("outcome_at", "datetime", "When the response was captured (UTC)", "Outcome date"),
    Field(
        "hcp_intent",
        "string",
        "The HCP's stated intent on the delivery: interested, request_meeting, need_info, "
        "need_evidence, not_now or decline. Empty when they gave none",
        "Response detail / lead status",
        hcp_only=True,
    ),
    Field("hcp_intent_label", "string", "That intent in words", "Response detail", hcp_only=True),
    Field(
        "meeting_requested",
        "boolean",
        "True when the HCP asked for a meeting on this delivery",
        "Meeting request flag",
        hcp_only=True,
    ),
    Field(
        "meeting_status",
        "string",
        "Latest meeting started from this delivery: scheduled, done or cancelled",
        "Event status",
        hcp_only=True,
    ),
    Field("meeting_at", "datetime", "When that meeting is (UTC)", "Event start", hcp_only=True),
    Field(
        "meeting_timezone",
        "string",
        "Time zone the meeting was booked in",
        "Event time zone",
        hcp_only=True,
    ),
    Field("meeting_mode", "string", "in_person, phone or video", "Event type", hcp_only=True),
    Field(
        "meeting_hcp_response",
        "string",
        "The HCP's answer to the meeting: accepted or declined. Empty when none recorded",
        "Attendee response",
        hcp_only=True,
    ),
    Field(
        "follow_up_status",
        "string",
        "Latest follow-up started from this delivery: open, done or cancelled",
        "Task status",
        hcp_only=True,
    ),
    Field("follow_up_due", "date", "When that follow-up is due", "Task due date", hcp_only=True),
    Field(
        "related_work",
        "string",
        "HCP-work records started from this delivery (TASK-<id>, separated by ';')",
        "Link to the hcp_work feed",
        hcp_only=True,
    ),
    Field("synthetic", "boolean", "True for the synthetic demo population", "Test-data flag"),
)
FIELD_NAMES = [f.name for f in FIELDS]

HCP_WORK_FIELDS: tuple[Field, ...] = (
    Field(
        "record_id", "string", "Stable id of this record (TASK-<id>)", "External id / upsert key"
    ),
    Field("task_id", "integer", "HCP-work id in the engine", "Reference back to the engine"),
    Field("hcp_id", "string", "Internal HCP id (HCP_...)", "Account match key"),
    Field("hcp_npi", "string", "NPI of the HCP (public registry number)", "Account match key"),
    Field("kind", "string", "hcp_request, follow_up or meeting", "Activity type"),
    Field("status", "string", "open, scheduled, done or cancelled", "Activity status"),
    Field("created_by", "string", "hcp (the HCP's own request) or rep", "Activity source"),
    Field(
        "hcp_intent",
        "string",
        "The HCP intent it came from (interested, request_meeting, ...), if any",
        "Lead status",
    ),
    Field("hcp_intent_label", "string", "That intent in words", "Lead status"),
    Field(
        "requested_by_hcp",
        "boolean",
        "True for a meeting the HCP asked for",
        "Meeting request flag",
    ),
    Field(
        "recommendation_record",
        "string",
        "The recommendation record it follows (NBA-<id>), if any",
        "Link to the recommendations feed",
    ),
    Field("content_id", "string", "MLR-approved content it is about, if any", "Document reference"),
    Field("content_version", "integer", "Version of that content", "Document version"),
    Field("due_date", "date", "Due date (a meeting: its day)", "Due date"),
    Field("meeting_at", "datetime", "Meeting time (UTC)", "Event start"),
    Field("meeting_timezone", "string", "Time zone the meeting was booked in", "Event time zone"),
    Field("meeting_mode", "string", "in_person, phone or video", "Event type"),
    Field(
        "hcp_response",
        "string",
        "The HCP's answer to a meeting: accepted or declined. Empty when none recorded",
        "Attendee response",
    ),
    Field("hcp_responded_at", "datetime", "When the HCP answered (UTC)", "Response date"),
    Field(
        "outcome",
        "string",
        "How it ended: completed, no_response, declined, answered, cancelled, "
        "declined_by_hcp, hcp_opted_out or superseded",
        "Activity outcome",
    ),
    Field("outcome_reason", "string", "Reason code recorded with the outcome", "Outcome reason"),
    Field("created_at", "datetime", "When it was created (UTC)", "Created date"),
    Field("updated_at", "datetime", "Last change (UTC)", "Modified date / sync cursor"),
    Field("completed_at", "datetime", "When it was closed (UTC)", "Closed date"),
    Field("synthetic", "boolean", "True for the synthetic demo population", "Test-data flag"),
)
HCP_WORK_FIELD_NAMES = [f.name for f in HCP_WORK_FIELDS]


class ExportError(ValueError):
    pass


@dataclass(frozen=True)
class ExportParams:
    target_type: str | None
    status: str | None
    since: date
    until: date
    limit: int
    feed: str = "recommendations"


def validate(
    target_type: str | None,
    status: str | None,
    since: date | None,
    until: date | None,
    limit: int,
    today: date,
    feed: str = "recommendations",
) -> ExportParams:
    if feed not in FEEDS:
        raise ExportError("feed must be recommendations or hcp_work.")
    if feed == "hcp_work":
        if target_type not in (None, TargetType.HCP):
            raise ExportError("The hcp_work feed holds HCP records only.")
        if status not in (None, *HCP_WORK_STATUSES):
            raise ExportError("status must be open, scheduled, done or cancelled.")
    elif target_type not in (None, TargetType.HCP, TargetType.PATIENT):
        raise ExportError("target_type must be HCP or PATIENT.")
    elif status not in (None, *HANDED_OFF):
        raise ExportError("status must be approved, sent or responded.")
    until = until or today
    since = since or until - timedelta(days=DEFAULT_RANGE_DAYS)
    if since > until:
        raise ExportError("since must not be after until.")
    if (until - since).days > MAX_RANGE_DAYS:
        raise ExportError(f"The date range may cover at most {MAX_RANGE_DAYS} days.")
    if not 1 <= limit <= MAX_ROWS:
        raise ExportError(f"limit must be between 1 and {MAX_ROWS}.")
    return ExportParams(target_type, status, since, until, limit, feed)


def _iso(value) -> str | None:
    return value.isoformat() if value is not None else None


def records(db: Session, user: User, params: ExportParams) -> list[dict]:
    """Approved recommendations in the reader's scope, approved within the date range."""
    approved_at = func.coalesce(Nba.reviewed_ts, Nba.created_ts)
    query = (
        select(Nba)
        .where(
            Nba.status.in_([params.status] if params.status else HANDED_OFF),
            rbac.nba_filter(user),
            approved_at >= datetime.combine(params.since, time.min),
            approved_at < datetime.combine(params.until + timedelta(days=1), time.min),
        )
        .order_by(Nba.id)
        .limit(params.limit)
    )
    if params.target_type:
        query = query.where(Nba.target_type == params.target_type)
    rows = db.scalars(query).all()
    if not rows:
        return []
    ids = [n.id for n in rows]
    deliveries = {
        i.nba_id: i
        for i in db.scalars(
            select(Interaction).where(Interaction.nba_id.in_(ids)).order_by(Interaction.id)
        )
    }
    contents = {
        c.content_id: c
        for c in db.scalars(
            select(Content).where(Content.content_id.in_({n.content_id for n in rows}))
        )
    }
    hcps = {
        h.hcp_id: h
        for h in db.scalars(
            select(Hcp).where(
                Hcp.hcp_id.in_({n.target_id for n in rows if n.target_type == TargetType.HCP})
            )
        )
    }
    patient_origin = dict(
        db.execute(
            select(Patient.patient_id, Patient.origin).where(
                Patient.patient_id.in_(
                    {n.target_id for n in rows if n.target_type == TargetType.PATIENT}
                )
            )
        ).all()
    )
    roles = dict(
        db.execute(
            select(User.id, User.role).where(
                User.id.in_({n.reviewed_by_user_id for n in rows if n.reviewed_by_user_id})
            )
        ).all()
    )
    work = _work_by_recommendation(db, rows, deliveries)
    out = []
    for n in rows:
        hcp_side = n.target_type == TargetType.HCP
        content = contents.get(n.content_id)
        delivery = deliveries.get(n.id)
        hcp = hcps.get(n.target_id) if hcp_side else None
        synthetic = (
            (hcp is not None and hcp.origin == "synthetic")
            if hcp_side
            else patient_origin.get(n.target_id) == PatientOrigin.SYNTHETIC
        )
        delivered = delivery is not None
        out.append(
            {
                "record_id": f"NBA-{n.id}",
                "recommendation_id": n.id,
                "cycle_id": n.cycle_id,
                "origin": n.origin,
                "target_type": n.target_type,
                "target_id": n.target_id,
                "hcp_npi": hcp.npi if hcp else None,
                "action": n.action,
                "action_label": ACTION_LABEL.get(n.action, n.action),
                "channel": n.channel,
                "content_id": n.content_id,
                "content_classification": (content.classification or "educational")
                if content
                else None,
                "product_code": content.product_id if (content and hcp_side) else None,
                "content_version": content.version if content else None,
                "content_title": content.title if (content and hcp_side) else None,
                "status": n.status,
                "scheduled_for": _iso(n.scheduled_for),
                "approved_at": _iso(n.reviewed_ts or n.created_ts),
                "approved_by_role": roles.get(n.reviewed_by_user_id),
                "sent_at": _iso(delivery.int_ts) if delivered else None,
                "outcome": _outcome(delivery, hcp_side) if delivered else None,
                "outcome_at": _iso(delivery.outcome_ts) if delivered else None,
                **_engagement(delivery if hcp_side else None, work.get(n.id, [])),
                "synthetic": synthetic,
            }
        )
    return out


def _work_by_recommendation(
    db: Session, rows: list[Nba], deliveries: dict[int, Interaction]
) -> dict[int, list[HcpTask]]:
    """HCP work started from each HCP recommendation: by the recommendation it follows, or by
    its delivery (a request made from the HCP's answer)."""
    hcp_ids = [n.id for n in rows if n.target_type == TargetType.HCP]
    if not hcp_ids:
        return {}
    by_delivery = {deliveries[i].id: i for i in hcp_ids if i in deliveries}
    found: dict[int, list[HcpTask]] = {}
    for t in db.scalars(
        select(HcpTask)
        .where((HcpTask.nba_id.in_(hcp_ids)) | (HcpTask.interaction_id.in_(list(by_delivery))))
        .order_by(HcpTask.id)
    ):
        nba_id = t.nba_id if t.nba_id in hcp_ids else by_delivery.get(t.interaction_id)
        if nba_id is not None:
            found.setdefault(nba_id, []).append(t)
    return found


def _engagement(delivery: Interaction | None, work: list[HcpTask]) -> dict:
    """What happened after an HCP delivery. Empty for patients and for what is not recorded."""
    from app.commercial.tasks import INTENTS

    intent = delivery.intent if delivery is not None else None
    meeting = next((t for t in reversed(work) if t.kind == "meeting"), None)
    follow_up = next((t for t in reversed(work) if t.kind == "follow_up"), None)
    return {
        "hcp_intent": intent,
        "hcp_intent_label": INTENTS.get(intent) if intent else None,
        "meeting_requested": (intent == "request_meeting") if delivery is not None else None,
        "meeting_status": meeting.status if meeting else None,
        "meeting_at": _iso(meeting.scheduled_at) if meeting else None,
        "meeting_timezone": meeting.timezone if meeting else None,
        "meeting_mode": meeting.mode if meeting else None,
        "meeting_hcp_response": meeting.hcp_response if meeting else None,
        "follow_up_status": follow_up.status if follow_up else None,
        "follow_up_due": _iso(follow_up.due_date) if follow_up else None,
        "related_work": ";".join(f"TASK-{t.id}" for t in work) or None,
    }


def hcp_work_records(db: Session, user: User, params: ExportParams) -> list[dict]:
    """HCP requests, follow-ups and meetings in the reader's scope (the HCPs assigned to them,
    or all for an administrator), changed within the date range."""
    from app.commercial import tasks

    query = (
        tasks.visible(user)
        .where(
            HcpTask.updated_at >= datetime.combine(params.since, time.min),
            HcpTask.updated_at < datetime.combine(params.until + timedelta(days=1), time.min),
        )
        .order_by(HcpTask.id)
        .limit(params.limit)
    )
    if params.status:
        query = query.where(HcpTask.status == params.status)
    rows = db.scalars(query).all()
    if not rows:
        return []
    hcps = {
        h.hcp_id: h for h in db.scalars(select(Hcp).where(Hcp.hcp_id.in_({t.hcp_id for t in rows})))
    }
    contents = {
        c.content_id: c
        for c in db.scalars(
            select(Content).where(Content.content_id.in_({t.content_id for t in rows}))
        )
    }
    out = []
    for t in rows:
        hcp = hcps.get(t.hcp_id)
        content = contents.get(t.content_id) if t.content_id else None
        out.append(
            {
                "record_id": f"TASK-{t.id}",
                "task_id": t.id,
                "hcp_id": t.hcp_id,
                "hcp_npi": hcp.npi if hcp else None,
                "kind": t.kind,
                "status": t.status,
                "created_by": "hcp" if t.created_by_role == "hcp" else "rep",
                "hcp_intent": t.intent,
                "hcp_intent_label": tasks.INTENTS.get(t.intent) if t.intent else None,
                "requested_by_hcp": t.requested_by_hcp,
                "recommendation_record": f"NBA-{t.nba_id}" if t.nba_id else None,
                "content_id": t.content_id,
                "content_version": content.version if content else None,
                "due_date": _iso(t.due_date),
                "meeting_at": _iso(t.scheduled_at),
                "meeting_timezone": t.timezone,
                "meeting_mode": t.mode,
                "hcp_response": t.hcp_response,
                "hcp_responded_at": _iso(t.hcp_responded_at),
                "outcome": t.outcome,
                "outcome_reason": t.outcome_reason,
                "created_at": _iso(t.created_at),
                "updated_at": _iso(t.updated_at),
                "completed_at": _iso(t.completed_at),
                "synthetic": hcp is not None and hcp.origin == "synthetic",
            }
        )
    return out


def _outcome(delivery: Interaction, hcp_side: bool) -> str | None:
    """HCP responses as captured. A patient's response is generalised to engaged / no
    response / declined: whether they refilled a medicine is health information and stays in
    the engine."""
    if delivery.outcome == "pending":
        return None
    if hcp_side or delivery.outcome in ("no_response", "declined"):
        return delivery.outcome
    return "engaged"


# A cell starting with one of these could run as a formula when the file is opened in a
# spreadsheet: it is prefixed with an apostrophe.
FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def _cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    text = str(value)
    return "'" + text if text.startswith(FORMULA_START) else text


def to_csv(rows: list[dict], names: list[str] = FIELD_NAMES) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(names)
    for row in rows:
        writer.writerow([_cell(row[name]) for name in names])
    return buffer.getvalue()


def field_map(fields: tuple[Field, ...] = FIELDS) -> list[dict]:
    return [
        {
            "name": f.name,
            "type": f.type,
            "description": f.description,
            "crm_use": f.crm_use,
            "hcp_only": f.hcp_only,
        }
        for f in fields
    ]
