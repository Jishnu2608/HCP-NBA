"""Portal endpoints: what an HCP or a patient may see and change about themselves.

Nothing here takes an id from the request. The record is always the one bound to the
signed-in user, so there is no id to tamper with.
"""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response, status
from pydantic import Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import audit
from app.api.deps import get_current_user, require_permission
from app.api.schemas import StrictBody
from app.clinical import activity, care, records, specialties, vocabulary, workload
from app.clinical import hcps as hcp_records
from app.commercial import hcp_contact, tasks
from app.core import clock, ratelimit, rbac
from app.core.db import get_db
from app.core.permissions import Permission, can
from app.core.pii import PatientViewer
from app.engagement import delivery
from app.models import (
    CareRequest,
    Consent,
    Content,
    ContentMessage,
    Hcp,
    Interaction,
    Patient,
    PatientCondition,
    PatientHcp,
    PatientTherapy,
    PrivacyRequest,
    SpecialtyChangeRequest,
    User,
)
from app.models.enums import (
    CareRequestStatus,
    CareRequestType,
    Channel,
    ConsentPurpose,
    FillSource,
    MlrStatus,
    Outcome,
    ReviewStatus,
    TargetType,
)
from app.models.tables import utcnow
from app.services import consultations, health_report, self_service
from app.services import inbox as inbox_service
from app.services import serializers as out
from app.services.common import consent_out
from app.services.schemas import InboxItem

router = APIRouter(prefix="/api/me", tags=["portal"])

profile_readers = require_permission(Permission.SELF_PROFILE_READ)
consent_managers = require_permission(Permission.SELF_CONSENT_MANAGE)
panel_readers = require_permission(Permission.SELF_PATIENTS_READ)
portal_users = require_permission(Permission.SELF_INBOX)
health_managers = require_permission(Permission.SELF_HEALTH_MANAGE)
report_downloaders = require_permission(Permission.SELF_REPORT_DOWNLOAD)
specialty_requesters = require_permission(Permission.SELF_SPECIALTY_REQUEST)


def no_assignment() -> HTTPException:
    return HTTPException(
        status.HTTP_409_CONFLICT,
        {
            "code": "no_assignment",
            "message": "No record is linked to this account yet. Ask an administrator.",
        },
    )


def own_patient_id(user: User) -> str:
    if user.patient_id is None:
        raise no_assignment()
    return user.patient_id


def own_hcp_id(user: User) -> str:
    if user.hcp_id is None:
        raise no_assignment()
    return user.hcp_id


OUTREACH_CHANNELS = (Channel.SMS, Channel.EMAIL, Channel.PORTAL, Channel.PHONE)


class ConsentChange(StrictBody):
    granted: bool


class ContactPreferenceChange(StrictBody):
    # None: all promotional contact.
    channel: Literal["email", "sms", "phone", "portal", "rep_visit"] | None = None
    granted: bool


contact_managers = require_permission(Permission.SELF_CONTACT_PREFERENCES)


@router.get("/contact-preferences")
def my_contact_preferences(
    user: User = Depends(contact_managers), db: Session = Depends(get_db)
) -> dict:
    """An HCP's own contact preferences: each channel, and promotional contact as a whole."""
    if user.hcp_id is None:
        raise no_assignment()
    return hcp_contact.view(db, db.get(Hcp, user.hcp_id))


@router.put("/contact-preferences")
def set_my_contact_preference(
    body: ContactPreferenceChange,
    user: User = Depends(contact_managers),
    db: Session = Depends(get_db),
) -> dict:
    if user.hcp_id is None:
        raise no_assignment()
    result = hcp_contact.record(
        db, user, db.get(Hcp, user.hcp_id), channel=body.channel, granted=body.granted,
        statement=None, on_behalf=False,
    )  # fmt: skip
    db.commit()
    return result


meeting_holders = require_permission(Permission.SELF_MEETINGS)


class MeetingAnswer(StrictBody):
    response: Literal["accept", "decline"]
    # A reason, or a better time: with a decline it becomes a follow-up for the representative.
    note: str | None = Field(default=None, max_length=500)


def _calendar(text: str, task_id: int) -> Response:
    return Response(
        text,
        media_type="text/calendar; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="meeting-{task_id}.ics"'},
    )


@router.get("/meetings")
def my_meetings(user: User = Depends(meeting_holders), db: Session = Depends(get_db)) -> dict:
    """The meetings an HCP's representative booked with them (BIZ-01): upcoming, and recent."""
    if user.hcp_id is None:
        raise no_assignment()
    return {"items": [tasks.hcp_meeting_out(db, t) for t in tasks.hcp_meetings(db, user)]}


@router.post("/meetings/{task_id}/respond")
def answer_meeting(
    task_id: int,
    body: MeetingAnswer,
    user: User = Depends(meeting_holders),
    db: Session = Depends(get_db),
) -> dict:
    if user.hcp_id is None:
        raise no_assignment()
    task = tasks.respond(db, user, tasks.own_meeting(db, user, task_id), body.response, body.note)
    db.commit()
    return tasks.hcp_meeting_out(db, task)


@router.get("/meetings/{task_id}/calendar")
def meeting_calendar(
    task_id: int, user: User = Depends(meeting_holders), db: Session = Depends(get_db)
) -> Response:
    if user.hcp_id is None:
        raise no_assignment()
    return _calendar(tasks.hcp_calendar(db, tasks.own_meeting(db, user, task_id)), task_id)


@router.get("/profile")
def my_profile(user: User = Depends(profile_readers), db: Session = Depends(get_db)) -> dict:
    today = clock.get_today(db)
    if user.hcp_id is None and user.patient_id is None:
        raise no_assignment()
    if user.hcp_id is not None:
        h = db.get(Hcp, user.hcp_id)
        # Commercial fields (segment, value score, prescribing volume) are not shown to the HCP.
        return {
            "kind": "hcp",
            "hcp_id": h.hcp_id,
            "name": out.hcp_name(h),
            "npi": h.npi,
            # Set by an administrator; empty means "Specialty not configured".
            "specialties": hcp_records.specialty_out(db, h.hcp_id),
            "origin": h.origin,
            "organization": h.organization,
            "city": h.city,
            "state": h.state,
            "country": h.country,
            # From the practice (synthetic) or the residence the HCP gave when joining.
            "location": out.hcp_location_label(h),
            # Practice location and remote care, as routing reads them (F1, F5).
            "practice": specialties.location_out(h),
        }
    p = db.get(Patient, user.patient_id)
    therapies = db.scalars(
        select(PatientTherapy).where(
            PatientTherapy.patient_id == p.patient_id,
            PatientTherapy.review_status == ReviewStatus.CONFIRMED,
        )
    ).all()
    care_team = db.execute(
        select(Hcp, PatientHcp.is_primary)
        .join(PatientHcp, PatientHcp.hcp_id == Hcp.hcp_id)
        .where(PatientHcp.patient_id == p.patient_id)
    ).all()
    return {
        "kind": "patient",
        "patient_id": p.patient_id,
        "name": out.patient_name(p, PatientViewer(db, user)),
        "plan_type": p.plan_type,
        "preferred_channel": p.preferred_channel,
        **out.patient_brief(p),
        "as_of_date": today,
        # Internal risk scores and model outputs are not shown to the patient.
        "therapies": [out.therapy_out(db, t, today, with_risk=False) for t in therapies],
        "care_team": [
            {
                "name": out.hcp_name(h),
                "specialties": hcp_records.specialty_out(db, h.hcp_id),
                "is_primary": primary,
            }
            for h, primary in care_team
        ],
    }


def _current_consents(db: Session, patient_id: str, today) -> dict[tuple, Consent]:
    """The record in effect today for each (purpose, channel). Per-HCP provider sharing is kept
    apart (clinical/connections.py, "My doctors")."""
    current: dict[tuple, Consent] = {}
    for c in db.scalars(
        select(Consent)
        .where(Consent.patient_id == patient_id, Consent.hcp_id.is_(None))
        .order_by(Consent.effective_from, Consent.id)
    ):
        if c.effective_from <= today and (c.effective_to is None or today < c.effective_to):
            current[(c.purpose, c.channel)] = c
    return current


@router.get("/consents")
def my_consents(
    user: User = Depends(consent_managers), db: Session = Depends(get_db)
) -> list[dict]:
    today = clock.get_today(db)
    current = _current_consents(db, own_patient_id(user), today)
    # Sharing with doctors is decided per HCP on "My doctors" (GET /api/connections/mine).
    keys = [(ConsentPurpose.OUTREACH, ch) for ch in OUTREACH_CHANNELS]
    keys.append((ConsentPurpose.AGGREGATE_INSIGHTS, None))
    return [
        consent_out(current[k], today)
        if k in current
        else {"purpose": k[0], "channel": k[1], "granted": False, "in_effect": False}
        for k in keys
    ]


def _change_consent(db: Session, user: User, purpose: str, channel: str | None, granted: bool):
    today = clock.get_today(db)
    existing = _current_consents(db, own_patient_id(user), today).get((purpose, channel))
    if existing and existing.granted == granted:
        return consent_out(existing, today)
    # Consent history is kept: close the old record and open a new one from today. A record
    # that began today is closed today too (a zero-length period): it stays in the history.
    if existing:
        existing.effective_to = today
    record = Consent(
        patient_id=user.patient_id,
        purpose=purpose,
        channel=channel,
        granted=granted,
        effective_from=today,
        source="patient_portal",
    )
    db.add(record)
    activity.touch(db, user.patient_id)
    audit.record(
        db,
        "consent_granted" if granted else "consent_withdrawn",
        "patient",
        user.patient_id,
        actor=user.username,
        actor_role=user.role,
        consent_ok=granted,
        detail={"purpose": purpose, "channel": channel},
    )
    db.commit()
    return consent_out(record, today)


@router.put("/consents/outreach/{channel}")
def set_outreach_consent(
    channel: str,
    body: ConsentChange,
    user: User = Depends(consent_managers),
    db: Session = Depends(get_db),
) -> dict:
    if channel not in OUTREACH_CHANNELS:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown channel")
    return _change_consent(db, user, ConsentPurpose.OUTREACH, channel, body.granted)


@router.put("/consents/aggregate-insights")
def set_aggregate_consent(
    body: ConsentChange, user: User = Depends(consent_managers), db: Session = Depends(get_db)
) -> dict:
    """Opt in or out of de-identified aggregate statistics (panel_adherence). Off until the
    patient switches it on; it never shares anything about them as an individual."""
    return _change_consent(db, user, ConsentPurpose.AGGREGATE_INSIGHTS, None, body.granted)


@router.put("/consents/provider-sharing")
def set_sharing_consent(
    body: ConsentChange, user: User = Depends(consent_managers), db: Session = Depends(get_db)
) -> dict:
    """Stop sharing with every HCP at once. Sharing is granted per HCP only (Master_Build rule
    88, PUT /api/connections/sharing/{hcp_id}), never to all doctors in one step."""
    from app.clinical import connections

    if body.granted:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            {"code": "choose_hcp", "message": "Choose which HCP to share with on My doctors."},
        )
    pid = own_patient_id(user)
    stopped = [
        hcp_id
        for hcp_id in sorted(
            set(
                db.scalars(
                    select(Consent.hcp_id).where(
                        Consent.patient_id == pid,
                        Consent.purpose == ConsentPurpose.PROVIDER_SHARING,
                        Consent.hcp_id.is_not(None),
                    )
                )
            )
        )
        if connections.record_sharing(db, user, pid, hcp_id, False, "patient_portal")
    ]
    db.commit()
    return {"purpose": ConsentPurpose.PROVIDER_SHARING, "granted": False, "stopped": len(stopped)}


STAFF_ACCOUNT = require_permission(
    Permission.PATIENT_READ_ASSIGNED,
    Permission.HCP_READ_ASSIGNED,
    Permission.CONTENT_APPROVE,
    Permission.USER_MANAGE,
)


@router.get("/account")
def my_account(user: User = Depends(STAFF_ACCOUNT), db: Session = Depends(get_db)) -> dict:
    """A staff member's own account (2026-11-08): verification status and who brought them in,
    back to the administrator or the platform. Care managers, representatives, Compliance and
    administrators; an HCP has their Profile page, a patient their portal. Own record only,
    read from the session, never from the request."""
    from app.api.users import _lineage, account_state
    from app.auth import invitations
    from app.core import jurisdiction
    from app.core.permissions import ROLE_LABELS

    inviter = db.get(User, user.invited_by_user_id) if user.invited_by_user_id else None
    return {
        "name": user.display_name,
        "email": user.email,
        "role": user.role,
        "role_label": ROLE_LABELS.get(user.role, user.role),
        "account_state": account_state(user),
        "email_verified": user.verified,
        "professionally_verified": user.professionally_verified,
        "verification_source": user.verification_source,
        "professionally_verified_at": user.professionally_verified_at,
        "source": user.source,
        "location": jurisdiction.label(user.country, user.region),
        "invited_by": invitations.person(inviter),
        "lineage": _lineage(db, user),
        "created_at": user.created_at,
        "last_login_at": user.last_login_at,
    }


@router.get("/patients")
def my_patients(user: User = Depends(panel_readers), db: Session = Depends(get_db)) -> list[dict]:
    """Adherence summary of the patients whose care team this HCP is on (`patient_hcp`) and
    who currently consent to sharing with their doctors: every confirmed medication, whoever
    prescribed it. Being on the care team, not a prescriber field, is the relationship."""
    today = clock.get_today(db)
    result = []
    for pid in rbac.shared_patient_ids(db, own_hcp_id(user), today):
        p = db.get(Patient, pid)
        therapies = db.scalars(
            select(PatientTherapy).where(
                PatientTherapy.patient_id == pid,
                PatientTherapy.review_status == ReviewStatus.CONFIRMED,
            )
        ).all()
        result.append(
            {
                "patient_id": pid,
                "name": out.patient_name(p, PatientViewer(db, user)),
                "therapies": [
                    out.therapy_out(db, t, today, with_risk=False)
                    | {"prescribed_by_you": t.prescriber_hcp_id == user.hcp_id}
                    for t in therapies
                ],
                "readings_shared": rbac.readings_shared(db, user.hcp_id, pid, today),
            }
        )
    return result


@router.get("/patients/{patient_id}/readings")
def shared_readings(
    patient_id: str = Path(pattern=r"^PAT_\w{1,30}$"),
    user: User = Depends(panel_readers),
    db: Session = Depends(get_db),
) -> dict:
    """Read-only Health Plan readings of a patient who shares them with this HCP (owner
    decision 2026-11-08; `rbac.readings_shared`). Readings and their units only: no targets,
    notes, check-ins or rewards. Not shared, not on the care team, or no such patient: the same
    404. Every view is audited."""
    from app.clinical import plan

    today = clock.get_today(db)
    hcp_id = own_hcp_id(user)
    if not rbac.readings_shared(db, hcp_id, patient_id, today):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Patient not found.")
    measures = [
        {
            "key": m["key"],
            "label": m["label"],
            "components": m["components"],
            "readings": [
                {
                    "taken_at": r["taken_at"],
                    "values": r["values"],
                    "unit": r["canonical_unit"],
                    "entered_values": r["original_values"],
                    "entered_unit": r["unit"],
                }
                for r in m["readings"]
            ],
        }
        for m in plan.readings_series(db, patient_id, utcnow())
    ]
    audit.record(
        db, "hcp_readings_viewed", "patient", patient_id, actor=user.username,
        actor_role=user.role,
        detail={"hcp": hcp_id, "measures": len(measures),
                "readings": sum(len(m["readings"]) for m in measures)},
    )  # fmt: skip
    db.commit()
    return {
        "patient_id": patient_id,
        "name": out.patient_name(db.get(Patient, patient_id), PatientViewer(db, user)),
        "days": plan.READING_DAYS,
        "measures": measures,
    }


INBOX_CHANNELS = inbox_service.INBOX_CHANNELS


class InboxResponse(StrictBody):
    response: Literal["opened", "clicked", "refill"]


def _me(user: User) -> tuple[str, str]:
    """The single record this account is linked to. Never taken from the request."""
    if user.patient_id is not None:
        return TargetType.PATIENT, user.patient_id
    if user.hcp_id is not None and not can(user, Permission.SELF_COMMERCIAL_INBOX):
        # An HCP's delivered material is pharma data (BIZ-03).
        raise HTTPException(status.HTTP_403_FORBIDDEN, "The pharma business part is not enabled.")
    return TargetType.HCP, own_hcp_id(user)


def _inbox_item(db: Session, i: Interaction) -> dict:
    """One inbox item in the shape the portal reads (services/inbox.py); fields that apply
    only to an HCP's inbox are left out of a patient's."""
    return inbox_service.item(db, i).model_dump(exclude_unset=True)


@router.get("/inbox", response_model=list[InboxItem], response_model_exclude_unset=True)
def my_inbox(
    limit: int = Query(inbox_service.MAX_ITEMS, ge=1, le=inbox_service.MAX_ITEMS),
    before: int | None = Query(None, ge=1),
    user: User = Depends(portal_users),
    db: Session = Depends(get_db),
) -> list[InboxItem]:
    """Messages sent to me through the engine, newest first. At most `limit` (500); `before`
    (the id of the oldest item already shown) pages further back."""
    _me(user)
    return inbox_service.inbox(db, user, limit=limit, before=before)


@router.post("/inbox/read")
def mark_inbox_read(user: User = Depends(portal_users), db: Session = Depends(get_db)) -> dict:
    """Marks the replies about delivered material as read once the inbox has shown them (the
    page calls it). Reading the inbox itself changes nothing (F-13)."""
    _me(user)
    if not user.hcp_id:
        return {"marked": 0}
    from app.content import governance

    rows = list(db.scalars(select(ContentMessage).where(ContentMessage.hcp_id == user.hcp_id)))
    governance.mark_read(db, user, rows)
    db.commit()
    return {"marked": len(rows)}


class IntentBody(StrictBody):
    intent: Literal[
        "interested", "request_meeting", "need_info", "need_evidence", "not_now", "decline"
    ]
    note: str | None = Field(default=None, max_length=500)


@router.post("/inbox/{interaction_id}/intent")
def answer_content(
    interaction_id: int,
    body: IntentBody,
    user: User = Depends(require_permission(Permission.SELF_INBOX)),
    db: Session = Depends(get_db),
) -> dict:
    """An HCP's answer to material delivered to them. It reaches the representatives
    currently assigned to them as work (a request, or a follow-up for "not now"), and the
    engine reads it as a signal; declining stops that material being proposed again."""
    from app.commercial import tasks as hcp_tasks
    from app.engagement import delivery

    if not user.hcp_id or not can(user, Permission.SELF_COMMERCIAL_INBOX):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found")
    i = db.get(Interaction, interaction_id)
    if (
        i is None
        or i.target_type != TargetType.HCP
        or i.target_id != user.hcp_id
        or i.source != "nba"
        # Visits and calls are the representative's record, not inbox material.
        or i.channel not in INBOX_CHANNELS
    ):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found")
    if i.intent is not None and i.intent == body.intent:
        return _inbox_item(db, i)
    outcome = Outcome.DECLINED if body.intent == "decline" else Outcome.REPLIED
    delivery.capture_response(
        db,
        i,
        outcome,
        delivery.now_on(db),
        actor=user.username,
        actor_role=user.role,
        note=body.note,
    )
    hcp_tasks.from_intent(db, user, i, body.intent, body.note)
    db.commit()
    return _inbox_item(db, i)


class QuestionBody(StrictBody):
    body: str = Field(min_length=3, max_length=2000)


@router.post("/inbox/{interaction_id}/question", status_code=201)
def ask_about_content(
    interaction_id: int,
    body: QuestionBody,
    user: User = Depends(require_permission(Permission.SELF_INBOX)),
    db: Session = Depends(get_db),
) -> dict:
    """An HCP's question or concern about material delivered to them. It reaches the MLR
    reviewers (who see the HCP without identity) and the representative who sent it."""
    from app.content import governance

    if not user.hcp_id or not can(user, Permission.SELF_COMMERCIAL_INBOX):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found")
    i = db.get(Interaction, interaction_id)
    if (
        i is None
        or i.target_type != TargetType.HCP
        or i.target_id != user.hcp_id
        or i.source != "nba"
        or i.content_id is None
    ):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found")
    content = db.get(Content, i.content_id)
    governance.post_message(db, user, content, body.body, hcp_id=user.hcp_id, interaction_id=i.id)
    db.commit()
    return _inbox_item(db, i)


@router.post("/inbox/{interaction_id}/respond")
def respond(
    interaction_id: int,
    body: InboxResponse,
    user: User = Depends(portal_users),
    db: Session = Depends(get_db),
) -> dict:
    """The recipient's own reaction: the response signal the engine learns from."""
    target_type, target_id = _me(user)
    i = db.get(Interaction, interaction_id)
    if (
        i is None
        or (i.target_type, i.target_id) != (target_type, target_id)
        or i.source != "nba"
        or i.channel not in INBOX_CHANNELS
    ):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Message not found")
    when = delivery.now_on(db)
    if body.response == "refill":
        if target_type != TargetType.PATIENT or i.therapy_id is None:
            raise HTTPException(status.HTTP_409_CONFLICT, "This message has no refill action")
        if i.outcome in (Outcome.FILLED, Outcome.REPORTED_FILL):
            raise HTTPException(status.HTTP_409_CONFLICT, "Refill already recorded")
        # The same checks as "I refilled today": confirmed, active, once per day. A refill
        # already logged today answers the message without counting the supply twice. It is
        # the patient's report, not a dispensing record: kept as patient-reported, counted only
        # once the care team confirms it, and never a verified "filled" outcome (F-05, F-15).
        care.log_refill(db, user, db.get(PatientTherapy, i.therapy_id), None, FillSource.PATIENT)
        outcome = Outcome.REPORTED_FILL
    else:
        # A weaker signal never overwrites a stronger one already captured.
        order = [Outcome.PENDING, Outcome.NO_RESPONSE, Outcome.OPENED, Outcome.CLICKED]
        if i.outcome not in order or order.index(body.response) <= order.index(i.outcome):
            return _inbox_item(db, i)
        outcome = body.response
    delivery.capture_response(db, i, outcome, when, actor=user.username, actor_role=user.role)
    db.commit()
    return _inbox_item(db, i)


# --- The patient's own health profile ----------------------------------------------------


class ConditionReport(StrictBody):
    condition: str = Field(max_length=32)
    other_text: str | None = Field(default=None, max_length=120)


class MedicationReport(StrictBody):
    name: str = Field(max_length=64)
    dose_instructions: str | None = Field(default=None, max_length=300)
    schedule: str | None = Field(default=None, max_length=64)
    start_date: str = Field(max_length=10)
    end_date: str | None = Field(default=None, max_length=10)
    # Explicit: true = still being taken (no end date); false = an end date is required.
    ongoing: bool
    # When a supply was last collected, if known: the care team confirms it.
    last_refill_date: str | None = Field(default=None, max_length=10)


class RefillReport(StrictBody):
    fill_date: str | None = Field(default=None, max_length=10)


class ConsultationRequest(StrictBody):
    reason: str = Field(max_length=500)


def _own_patient(db: Session, user: User) -> Patient:
    return db.get(Patient, own_patient_id(user))


def _health(db: Session, user: User) -> dict:
    own_patient_id(user)
    return self_service.own_health(db, user)


@router.get("/health")
def my_health(user: User = Depends(health_managers), db: Session = Depends(get_db)) -> dict:
    """Conditions, medications, care requests, instructions and care team. Nothing here is
    inferred: every entry was made by the patient or their care team."""
    return _health(db, user)


@router.post("/report")
def download_report(
    user: User = Depends(report_downloaders), db: Session = Depends(get_db)
) -> Response:
    """The patient's own health report as a PDF, to share with any doctor. POST (with the CSRF
    header) because each download is audited and the account holder is emailed a notice."""
    ratelimit.consume(db, "health_report_account", str(user.id))
    data = health_report.build(db, user)
    pdf = health_report.render(data)
    audit.record(
        db, "health_report_downloaded", "patient", user.patient_id, actor=user.username,
        actor_role=user.role, detail={"period_days": health_report.PERIOD_DAYS},
    )  # fmt: skip
    db.commit()
    health_report.notify(user)
    return Response(
        pdf,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{health_report.filename(data)}"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/conditions", status_code=201)
def report_condition(
    body: ConditionReport, user: User = Depends(health_managers), db: Session = Depends(get_db)
) -> dict:
    care.report_condition(db, user, _own_patient(db, user), body.condition, body.other_text)
    db.commit()
    return _health(db, user)


@router.post("/medications", status_code=201)
def report_medication(
    body: MedicationReport, user: User = Depends(health_managers), db: Session = Depends(get_db)
) -> dict:
    care.report_medication(db, user, _own_patient(db, user), **body.model_dump())
    db.commit()
    return _health(db, user)


def _own_entry(db: Session, user: User, model, entry_id: int):
    entry = db.get(model, entry_id)
    if entry is None or entry.patient_id != own_patient_id(user):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found")
    return entry


@router.patch("/conditions/{condition_id}")
def correct_condition(
    condition_id: int,
    body: ConditionReport,
    user: User = Depends(health_managers),
    db: Session = Depends(get_db),
) -> dict:
    """The patient corrects a condition they reported, until their care team reviews it."""
    condition = _own_entry(db, user, PatientCondition, condition_id)
    care.correct_reported_condition(
        db, user, _own_patient(db, user), condition, body.condition, body.other_text
    )
    db.commit()
    return _health(db, user)


@router.post("/conditions/{condition_id}/withdraw")
def withdraw_condition(
    condition_id: int, user: User = Depends(health_managers), db: Session = Depends(get_db)
) -> dict:
    condition = _own_entry(db, user, PatientCondition, condition_id)
    care.withdraw_reported_condition(db, user, _own_patient(db, user), condition)
    db.commit()
    return _health(db, user)


@router.patch("/medications/{therapy_id}")
def correct_medication(
    therapy_id: int,
    body: MedicationReport,
    user: User = Depends(health_managers),
    db: Session = Depends(get_db),
) -> dict:
    """The patient corrects a medication they reported, until their care team reviews it."""
    therapy = _own_entry(db, user, PatientTherapy, therapy_id)
    care.correct_reported_medication(db, user, _own_patient(db, user), therapy, **body.model_dump())
    db.commit()
    return _health(db, user)


@router.post("/medications/{therapy_id}/withdraw")
def withdraw_medication(
    therapy_id: int, user: User = Depends(health_managers), db: Session = Depends(get_db)
) -> dict:
    therapy = _own_entry(db, user, PatientTherapy, therapy_id)
    care.withdraw_reported_medication(db, user, _own_patient(db, user), therapy)
    db.commit()
    return _health(db, user)


@router.post("/medications/{therapy_id}/refill", status_code=201)
def log_refill(
    therapy_id: int,
    body: RefillReport,
    user: User = Depends(health_managers),
    db: Session = Depends(get_db),
) -> dict:
    therapy = db.get(PatientTherapy, therapy_id)
    if therapy is None or therapy.patient_id != own_patient_id(user):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Medication not found")
    care.require_real(_own_patient(db, user))
    care.require_new_refill(care.log_refill(db, user, therapy, body.fill_date, FillSource.PATIENT))
    db.commit()
    return _health(db, user)


@router.post("/care-requests", status_code=201)
def request_consultation(
    body: ConsultationRequest, user: User = Depends(health_managers), db: Session = Depends(get_db)
) -> dict:
    """Consult an HCP: the request goes to the patient's care manager, who routes it."""
    care.request_consultation(db, user, _own_patient(db, user), body.reason)
    db.commit()
    return _health(db, user)


@router.post("/plan-requests", status_code=201)
def request_plan_help(
    body: ConsultationRequest, user: User = Depends(health_managers), db: Session = Depends(get_db)
) -> dict:
    """Ask the care manager for help with the health goal plan (care audit F-14). It goes to
    the care manager's requests, never to an HCP."""
    care.request_plan_help(db, user, _own_patient(db, user), body.reason)
    db.commit()
    return _health(db, user)


# --- An HCP's specialty change requests --------------------------------------------------


class SpecialtyRequest(StrictBody):
    action: Literal["add", "remove", "replace"]
    specialties: list[str] = Field(max_length=10)
    notes: str | None = Field(default=None, max_length=500)


class PracticeLocation(StrictBody):
    organization: str | None = Field(default=None, max_length=128)
    city: str | None = Field(default=None, max_length=64)
    country: str = Field(min_length=2, max_length=8)
    region: str | None = Field(default=None, max_length=8)
    remote_care: bool = False
    remote_countries: list[str] = Field(default_factory=list, max_length=20)


@router.put("/practice-location")
def set_practice_location(
    body: PracticeLocation, user: User = Depends(specialty_requesters),
    db: Session = Depends(get_db),
) -> dict:  # fmt: skip
    """The HCP's own practice location and the countries they serve remotely. Routing offers
    an HCP only to patients in their country or a remote-care country they name (F1)."""
    hcp = db.get(Hcp, own_hcp_id(user))
    specialties.set_location(
        db, user, hcp, organization=body.organization, city=body.city, country=body.country,
        region=body.region, remote_care=body.remote_care, remote_countries=body.remote_countries,
    )  # fmt: skip
    db.commit()
    return specialties.location_out(hcp)


@router.get("/specialty-requests")
def my_specialty_requests(
    user: User = Depends(specialty_requesters), db: Session = Depends(get_db)
) -> dict:
    """Current specialties (set by an administrator) and this HCP's requests."""
    rows = db.scalars(
        select(SpecialtyChangeRequest)
        .where(SpecialtyChangeRequest.requested_by_user_id == user.id)
        .order_by(SpecialtyChangeRequest.id.desc())
    ).all()
    # Decisions not yet seen are marked new; the page marks them seen with an explicit POST
    # (they then leave the menu count). Reading changes nothing (F-13).
    fresh = {r.id for r in rows if r.decided_at is not None and r.seen_at is None}
    return {
        "specialties": hcp_records.specialty_out(db, own_hcp_id(user)),
        "options": vocabulary.specialty_options(),
        "requests": [
            hcp_records.request_out(db, r) | {"new_decision": r.id in fresh} for r in rows
        ],
    }


@router.post("/specialty-requests/seen")
def mark_specialty_decisions_seen(
    user: User = Depends(specialty_requesters), db: Session = Depends(get_db)
) -> dict:
    """Marks this HCP's decided specialty requests as seen (after the page has shown them)."""
    rows = db.scalars(
        select(SpecialtyChangeRequest).where(
            SpecialtyChangeRequest.requested_by_user_id == user.id,
            SpecialtyChangeRequest.decided_at.is_not(None),
            SpecialtyChangeRequest.seen_at.is_(None),
        )
    ).all()
    for r in rows:
        r.seen_at = utcnow()
    db.commit()
    return {"marked": len(rows)}


@router.post("/specialty-requests", status_code=201)
def request_specialty_change(
    body: SpecialtyRequest,
    user: User = Depends(specialty_requesters),
    db: Session = Depends(get_db),
) -> dict:
    """Asks an administrator to change this HCP's specialties. Changes nothing by itself."""
    own_hcp_id(user)
    row = hcp_records.submit_request(db, user, body.action, body.specialties, body.notes)
    db.commit()
    return hcp_records.request_out(db, row)


# --- Consultations routed to an HCP ------------------------------------------------------


consultation_handlers = require_permission(Permission.SELF_CONSULTATIONS_MANAGE)


WITH_HCP = consultations.WITH_HCP


def _consultation_out(db: Session, r: CareRequest, hcp_id: str) -> dict:
    return consultations.consultation_out(db, r, hcp_id)


def _routed_to_me(db: Session, user: User, request_id: int) -> CareRequest:
    r = db.get(CareRequest, request_id)
    if (
        r is None
        or r.type != CareRequestType.CONSULTATION
        or r.assigned_hcp_id is None
        or r.assigned_hcp_id != own_hcp_id(user)
    ):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Consultation not found")
    return r


@router.get("/consultations")
def my_consultations(
    user: User = Depends(consultation_handlers), db: Session = Depends(get_db)
) -> dict:
    """Consultations care managers routed to this HCP, in three groups: waiting for them,
    answered and with the care manager, and history (closed, withdrawn or declined by them).
    Clinical details are included only for the first two (services/consultations.py)."""
    own_hcp_id(user)
    return consultations.hcp_consultations(db, user)


class ConsultationAnswer(StrictBody):
    response: Literal["advice", "decline"]
    # Advice for the patient (shown to them) or, when declining, the reason.
    message: str | None = Field(default=None, max_length=1000)
    note_to_care_team: str | None = Field(default=None, max_length=1000)


@router.post("/consultations/{request_id}/respond")
def answer_consultation(
    request_id: int,
    body: ConsultationAnswer,
    user: User = Depends(consultation_handlers),
    db: Session = Depends(get_db),
) -> dict:
    r = _routed_to_me(db, user, request_id)
    care.respond_consultation(
        db, user, r, response=body.response, message=body.message,
        note_to_care_team=body.note_to_care_team,
    )  # fmt: skip
    db.commit()
    return _consultation_out(db, r, own_hcp_id(user))


# --- What needs this person's attention ---------------------------------------------------


@router.get("/attention")
def attention(user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    """Counts for the menu: work waiting for this account, by what it may do. A role learns
    that something arrived without having to know which page to open."""

    counts: dict[str, int] = {}
    if can(user, Permission.PATIENT_CARE_MANAGE):
        # The same definitions the Care requests page and the queue show (clinical.workload).
        counts["care_requests"] = workload.care_requests(db, user)["needs_you"]
        counts["outreach"] = sum(workload.outreach(db, user).values())
    if can(user, Permission.SELF_SPECIALTY_REQUEST):
        # Decisions on this HCP's specialty requests they have not looked at yet.
        counts["specialty_decisions"] = db.scalar(
            select(func.count())
            .select_from(SpecialtyChangeRequest)
            .where(
                SpecialtyChangeRequest.requested_by_user_id == user.id,
                SpecialtyChangeRequest.decided_at.is_not(None),
                SpecialtyChangeRequest.seen_at.is_(None),
            )
        )
    if can(user, Permission.SELF_CONSULTATIONS_MANAGE) and user.hcp_id:
        counts["consultations"] = db.scalar(
            select(func.count())
            .select_from(CareRequest)
            .where(
                CareRequest.assigned_hcp_id == user.hcp_id,
                CareRequest.status == CareRequestStatus.AWAITING_HCP,
            )
        )
    # Referrals waiting for this patient; patients' requests waiting for this HCP (rule 88).
    from app.clinical import connections

    counts.update(connections.counts(db, user))
    commercial = user.hcp_id and can(user, Permission.SELF_COMMERCIAL_INBOX)
    if can(user, Permission.SELF_INBOX) and (user.patient_id or commercial):
        target_type, target_id = _me(user)
        # A patient's messages; for an HCP, what their representative delivered (the
        # "Medical representative" tab), kept apart from consultations (the inbox).
        key = (
            "rep_messages"
            if user.hcp_id and can(user, Permission.SELF_COMMERCIAL_INBOX)
            else "messages"
        )
        counts[key] = db.scalar(
            select(func.count())
            .select_from(Interaction)
            .where(
                Interaction.target_type == target_type,
                Interaction.target_id == target_id,
                Interaction.source == "nba",
                Interaction.channel.in_(INBOX_CHANNELS),
                Interaction.outcome.in_((Outcome.PENDING, Outcome.NO_RESPONSE)),
            )
        )
    if (
        can(user, Permission.CONTENT_APPROVE)
        or can(user, Permission.CONTENT_PROPOSE)
        or user.hcp_id
    ):
        from app.content import governance
        from app.models import ContentReview

        unread = db.scalar(select(func.count()).select_from(governance.unread(db, user).subquery()))
        if can(user, Permission.CONTENT_APPROVE):
            # Submissions waiting for a decision, and new messages from authors or HCPs.
            pending = db.scalar(
                select(func.count())
                .select_from(Content)
                .where(Content.mlr_status == MlrStatus.PENDING)
            )
            counts["content"] = pending + unread
        elif can(user, Permission.CONTENT_PROPOSE):
            # MLR decisions on my material I have not opened yet, and new messages.
            unseen = db.scalar(
                select(func.count())
                .select_from(ContentReview)
                .join(Content, Content.content_id == ContentReview.content_id)
                .where(
                    Content.author_user_id == user.id,
                    Content.origin == "submitted",
                    ContentReview.seen_by_author_at.is_(None),
                )
            )
            counts["content"] = unseen + unread
        elif user.hcp_id and "rep_messages" in counts:
            # Replies from MLR about delivered material belong with the representative tab.
            counts["rep_messages"] += unread
    if user.hcp_id and "rep_messages" in counts and can(user, Permission.SELF_MEETINGS):
        # Meetings waiting for the HCP's answer are shown on the representative tab too.
        counts["rep_messages"] += tasks.meetings_waiting(db, user.hcp_id)
    if can(user, Permission.NBA_REVIEW_HCP) and can(user, Permission.HCP_READ_ASSIGNED):
        # A representative: recommendations to review or send and visits awaiting an outcome
        # (the queue), and the HCP work owed (requests, follow-ups and meetings due).
        counts["outreach"] = sum(workload.hcp_outreach(db, user).values())
        from app.commercial import territories as terr

        # Plus representatives from other territories newly authorised for my HCPs (BIZ-11).
        counts["hcp_work"] = workload.hcp_work_due(db, user) + terr.unseen_notices(db, user)
    if can(user, Permission.USER_MANAGE):
        from app.auth import invitations

        # Professional invitations to an email with a patient account, not yet acknowledged.
        counts["invitation_conflicts"] = invitations.open_conflicts(db)
    if can(user, Permission.TERRITORY_AUTHORISE):
        from app.models import CrossTerritoryRequest

        counts["territory_requests"] = db.scalar(
            select(func.count())
            .select_from(CrossTerritoryRequest)
            .where(CrossTerritoryRequest.status == "pending")
        )
    if can(user, Permission.PRIVACY_MANAGE):
        counts["privacy_requests"] = db.scalar(
            select(func.count())
            .select_from(PrivacyRequest)
            .where(PrivacyRequest.status.in_(("submitted", "in_review")))
        )
    if can(user, Permission.USER_MANAGE):
        counts["specialty_requests"] = db.scalar(
            select(func.count())
            .select_from(SpecialtyChangeRequest)
            .where(SpecialtyChangeRequest.status == "pending")
        )
        counts["patients_without_care_manager"] = len(records.unassigned_real_patients(db))
    if can(user, Permission.ENGINE_OPERATE):
        # Forward simulation (F10 D2): projections whose retention reminder nobody answered.
        from app.simulation import retention

        counts["projection_retention"] = retention.open_reminders(db)
    return counts


@router.get("/materials/{attachment_id}")
def open_material(
    attachment_id: int,
    user: User = Depends(require_permission(Permission.SELF_COMMERCIAL_INBOX)),
    db: Session = Depends(get_db),
) -> Response:
    """A file of approved material delivered to the HCP or pitched in a meeting with them,
    only while it stays approved, in date, cleared for them and its product approved in their
    country (BIZ-02). Anything else looks missing."""
    from app.api.content import _file_response
    from app.content import attachments
    from app.models import ContentAttachment

    if user.hcp_id is None:
        raise no_assignment()
    a = db.get(ContentAttachment, attachment_id)
    c = attachments.hcp_route(db, user.hcp_id, a) if a is not None else None
    if c is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found")
    return _file_response(a, attachments.read(db, c, a, user))


class TerritoryAsk(StrictBody):
    territory_id: str = Field(max_length=16)
    details: str = Field(max_length=1000)


@router.get("/representative")
def my_representative(
    user: User = Depends(require_permission(Permission.SELF_COMMERCIAL_INBOX)),
    db: Session = Depends(get_db),
) -> dict:
    """The HCP's assigned representatives: name and territory, never contact details (BIZ-11).
    A representative authorised from another territory is not shown as theirs."""
    from app.commercial import territories as terr

    if user.hcp_id is None:
        raise no_assignment()
    hcp = db.get(Hcp, user.hcp_id)
    home = terr.hcp_territory(db, hcp) if hcp else None
    return {
        "assigned": terr.assigned_card(db, user.hcp_id),
        # Also allowed to engage them for now, from another territory (F-09).
        "authorised": terr.authorised_card(db, user.hcp_id),
        "your_territory": terr.territory_label(home) if home else None,
    }


@router.get("/territory-requests")
def my_territory_requests(
    user: User = Depends(require_permission(Permission.SELF_COMMERCIAL_INBOX)),
    db: Session = Depends(get_db),
) -> dict:
    from app.commercial import territories as terr
    from app.models import CrossTerritoryRequest

    if user.hcp_id is None:
        raise no_assignment()
    mine = db.scalars(
        select(CrossTerritoryRequest)
        .where(CrossTerritoryRequest.requested_by_user_id == user.id)
        .order_by(CrossTerritoryRequest.id.desc())
    )
    return {
        "requests": [
            {k: v for k, v in terr.request_out(db, r, user).items() if k in HCP_REQUEST_FIELDS}
            for r in mine
        ],
        "territories": [
            {"territory_id": t["territory_id"], "label": t["label"]} for t in terr.territories(db)
        ],
    }


# What an HCP sees of their own request: never internal notes about representatives.
HCP_REQUEST_FIELDS = (
    "id", "territory", "reason", "status", "created_at", "decided_at", "rep", "expires_at",
)  # fmt: skip


@router.post("/territory-requests", status_code=201)
def ask_other_territory(
    body: TerritoryAsk,
    user: User = Depends(require_permission(Permission.SELF_COMMERCIAL_INBOX)),
    db: Session = Depends(get_db),
) -> dict:
    """An HCP asks for engagement or information from another territory (BIZ-11)."""
    from app.commercial import territories as terr

    if user.hcp_id is None:
        raise no_assignment()
    req = terr.request_by_hcp(db, user, body.territory_id, body.details)
    db.commit()
    return {k: v for k, v in terr.request_out(db, req, user).items() if k in HCP_REQUEST_FIELDS}
