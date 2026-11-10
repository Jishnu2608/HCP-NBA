"""A representative's commercial work: proposed contacts, HCP requests, follow-ups, meetings,
and the day's view of it. Scope is the HCPs currently assigned to the account."""

from datetime import datetime, time, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import not_found, require_permission
from app.api.schemas import StrictBody
from app.commercial import contact, hcp_contact, tasks
from app.core import clock, rbac
from app.core.db import get_db
from app.core.permissions import Permission, can
from app.models import Content, Hcp, HcpTask, Interaction, Nba, RepHcp, User
from app.models.enums import TargetType
from app.services import hcps as hcps_service
from app.services import serializers as out

router = APIRouter(prefix="/api", tags=["commercial"])
# A representative's commercial work: originating outreach, meetings and follow-ups for HCPs
# assigned to them or authorised from another territory (F-02). Never the administrator.
reps = require_permission(Permission.HCP_CONTACT_PROPOSE)


class ContactBody(StrictBody):
    content_id: str = Field(max_length=16)
    channel: Literal["email", "portal", "rep_visit"]


class ContactPreferenceBody(StrictBody):
    # None: all promotional contact.
    channel: Literal["email", "sms", "phone", "portal", "rep_visit"] | None = None
    granted: bool
    # The HCP's own words, or the reference of their written request.
    statement: str | None = Field(default=None, max_length=500)


class TaskBody(StrictBody):
    hcp_id: str = Field(max_length=16)
    kind: Literal["follow_up", "meeting"]
    reason: str = Field(max_length=500)
    note: str | None = Field(default=None, max_length=500)
    content_id: str | None = Field(default=None, max_length=16)
    due_date: str | None = None
    scheduled_at: str | None = None
    timezone: str | None = Field(default=None, max_length=64)
    mode: Literal["in_person", "phone", "video"] | None = None
    # A meeting's length in minutes (BIZ-01); default 30.
    duration_minutes: int | None = Field(default=None, ge=15, le=120)
    # The HCP request (or earlier follow-up) this answers.
    source_task_id: int | None = None
    # A meeting's approved pitch: approved content the representative will present (BIZ-02).
    pitch_content_id: str | None = Field(default=None, max_length=16)


class TaskUpdate(StrictBody):
    action: Literal["complete", "reschedule", "cancel"]
    outcome: Literal["completed", "no_response", "declined", "answered"] | None = None
    outcome_reason: str | None = Field(default=None, max_length=24)
    note: str | None = Field(default=None, max_length=500)
    due_date: str | None = None
    scheduled_at: str | None = None
    timezone: str | None = Field(default=None, max_length=64)


@router.get("/hcps/{hcp_id}/contact-options")
def contact_options(hcp_id: str, user: User = Depends(reps), db: Session = Depends(get_db)) -> dict:
    hcp = tasks.assigned_hcp(db, user, hcp_id)
    return contact.contact_options(db, hcp)


@router.get("/hcps/{hcp_id}/meeting-options")
def meeting_options(
    hcp_id: str,
    mode: Literal["in_person", "phone", "video"] = Query("in_person"),
    user: User = Depends(reps),
    db: Session = Depends(get_db),
) -> dict:
    """The HCP's time zone and the zones to choose from (F-06); approved material that may be
    presented in a meeting with this HCP in this mode, and why the rest may not (F-05)."""
    return tasks.meeting_options(db, user, hcp_id, mode)


@router.post("/hcps/{hcp_id}/contact", status_code=201)
def propose_contact(
    hcp_id: str, body: ContactBody, user: User = Depends(reps), db: Session = Depends(get_db)
) -> dict:
    """The representative chooses approved content and a channel for an assigned HCP. Every
    gate runs as for the engine; the result is a recommendation to review and send."""
    hcp = tasks.assigned_hcp(db, user, hcp_id)
    nba = contact.propose(db, user, hcp, body.content_id, body.channel)
    db.commit()
    return out.nba_detail(db, nba, clock.get_today(db))


recorders = require_permission(Permission.HCP_CONTACT_RECORD)


@router.get("/hcps/{hcp_id}/contact-preferences")
def contact_preferences(
    hcp_id: str, user: User = Depends(recorders), db: Session = Depends(get_db)
) -> dict:
    return hcp_contact.view(db, hcps_service.scoped_hcp(db, user, hcp_id))


@router.post("/hcps/{hcp_id}/contact-preferences")
def record_contact_preference(
    hcp_id: str,
    body: ContactPreferenceBody,
    user: User = Depends(recorders),
    db: Session = Depends(get_db),
) -> dict:
    """A representative records what the HCP told them; an administrator records a written
    request. An opt-in needs the HCP's statement; an opt-out stops contact at once."""
    hcp = hcps_service.scoped_hcp(db, user, hcp_id)
    if not can(user, Permission.HCP_READ_ALL) and db.get(RepHcp, (user.id, hcp_id)) is None:
        # Only the HCP's own representative records what the HCP said (BIZ-11): a
        # representative authorised from another territory does not.
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            {"code": "not_owner", "message": "Only the HCP's own representative records this."},
        )
    result = hcp_contact.record(db, user, hcp, **body.model_dump(), on_behalf=True)
    db.commit()
    return result


def _rows(db: Session, user: User, query) -> list[dict]:
    return [tasks.task_out(db, user, t) for t in db.scalars(query)]


@router.get("/hcp-work")
def work(
    view: Literal["today", "requests", "follow_ups", "meetings", "overdue", "done_today"] = Query(
        "today"
    ),
    user: User = Depends(reps),
    db: Session = Depends(get_db),
) -> dict:
    today = clock.get_today(db)
    base = tasks.visible(user)
    open_ = base.where(HcpTask.status.in_(tasks.OPEN))
    start = datetime.combine(today, time.min)
    end = start + timedelta(days=1)
    queries = {
        "requests": open_.where(HcpTask.kind == "hcp_request"),
        "follow_ups": open_.where(HcpTask.kind == "follow_up"),
        "meetings": open_.where(HcpTask.kind == "meeting"),
        "overdue": open_.where(HcpTask.due_date < today),
        "today": open_.where(HcpTask.due_date <= today),
        "done_today": base.where(
            HcpTask.status.in_(("done", "cancelled")), HcpTask.completed_at >= start
        ),
    }
    items = _rows(db, user, queries[view].order_by(HcpTask.due_date, HcpTask.id))
    counts = {k: len(list(db.scalars(q))) for k, q in queries.items()}
    # What I did today with my HCPs: sends, visits, calls and meetings, with their outcome.
    mine = rbac.assigned_hcp_ids(user)
    done = list(
        db.scalars(
            select(Interaction)
            .where(
                Interaction.target_type == TargetType.HCP,
                Interaction.target_id.in_(mine),
                Interaction.actor_user_id == user.id,
                Interaction.int_ts >= start,
                Interaction.int_ts < end,
            )
            .order_by(Interaction.int_ts.desc())
        )
    )
    contents = {c.content_id: c for c in db.scalars(select(Content))}
    engagements = []
    for i in done:
        row = out.interaction_out(i, contents)
        hcp = db.get(Hcp, i.target_id)
        row["hcp_id"], row["hcp_name"] = i.target_id, out.hcp_name(hcp) if hcp else i.target_id
        engagements.append(row)
    waiting = db.scalar(
        select(Nba.id).where(
            Nba.target_type == TargetType.HCP,
            Nba.target_id.in_(mine),
            Nba.status.in_(("ready_for_review", "approved")),
        )
    )
    return {
        "view": view,
        "items": items,
        "counts": counts,
        "engagements_today": engagements,
        "recommendations_open": waiting is not None,
    }


@router.post("/hcp-work", status_code=201)
def create_task(body: TaskBody, user: User = Depends(reps), db: Session = Depends(get_db)) -> dict:
    task = tasks.create(db, user, body.model_dump())
    db.commit()
    return tasks.task_out(db, user, task)


@router.patch("/hcp-work/{task_id}")
def update_task(
    task_id: int, body: TaskUpdate, user: User = Depends(reps), db: Session = Depends(get_db)
) -> dict:
    task = db.scalar(tasks.visible(user).where(HcpTask.id == task_id))
    if task is None:
        raise not_found("Not found")
    tasks.update(db, user, task, body.model_dump())
    db.commit()
    return tasks.task_out(db, user, task)


@router.get("/hcp-work/{task_id}/calendar")
def task_calendar(task_id: int, user: User = Depends(reps), db: Session = Depends(get_db)):
    """A scheduled meeting as a calendar file for the representative's own calendar."""
    task = db.scalar(tasks.visible(user).where(HcpTask.id == task_id))
    if task is None:
        raise not_found("Not found")
    return Response(
        tasks.rep_calendar(db, task),
        media_type="text/calendar; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="meeting-{task_id}.ics"'},
    )
