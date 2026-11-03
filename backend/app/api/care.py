"""Care management endpoints for care managers.

Every route needs `patient:care:manage` and works only on patients on the caller's panel
(`rbac.patient_filter`); anything else looks exactly like a missing row. Writes are allowed
on real patients' records only (self-registered or clinic); generated demo records are
read-only here.
"""

from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, not_found, require_permission
from app.api.schemas import StrictBody
from app.auth import invitations
from app.auth.errors import AuthError
from app.clinical import care, vocabulary
from app.core import rbac
from app.core.db import get_db
from app.core.permissions import Permission, can_any
from app.core.pii import PatientViewer
from app.models import (
    CareRequest,
    MedicationFill,
    Patient,
    PatientCondition,
    PatientTherapy,
    User,
)
from app.models.enums import FillSource
from app.services import care_requests
from app.services import serializers as out

router = APIRouter(prefix="/api/care", tags=["care"])

manager = require_permission(Permission.PATIENT_CARE_MANAGE)


class ClinicPatientBody(StrictBody):
    name: str = Field(max_length=128)
    date_of_birth: str = Field(max_length=10)
    country: str = Field(max_length=2)
    region: str | None = Field(default=None, max_length=3)


class ConditionBody(StrictBody):
    condition: str = Field(max_length=32)
    other_text: str | None = Field(default=None, max_length=120)


class ConditionStatusBody(StrictBody):
    status: Literal["confirmed", "resolved", "dismissed"]
    # Required when dismissing: shown to the patient ("Not added: ...").
    reason: str | None = Field(default=None, max_length=300)


class ConfirmBody(StrictBody):
    measure: str | None = Field(default=None, max_length=32)
    days_supply: int
    copay: float = 0.0
    prescriber_hcp_id: str | None = Field(default=None, max_length=16)
    # When the patient last collected a supply, if known: recorded as a fill.
    last_refill_date: str | None = Field(default=None, max_length=10)


class MedicationBody(ConfirmBody):
    name: str = Field(max_length=64)
    dose_instructions: str | None = Field(default=None, max_length=300)
    schedule: str | None = Field(default=None, max_length=64)
    start_date: str = Field(max_length=10)
    end_date: str | None = Field(default=None, max_length=10)
    # Explicit: true = still being taken (no end date); false = an end date is required.
    ongoing: bool


class MedicationEditBody(StrictBody):
    """A confirmed medication's details; the medicine itself is not changed here."""

    dose_instructions: str | None = Field(default=None, max_length=300)
    schedule: str | None = Field(default=None, max_length=64)
    days_supply: int
    start_date: str = Field(max_length=10)
    end_date: str | None = Field(default=None, max_length=10)
    ongoing: bool


class ConditionTextBody(StrictBody):
    other_text: str = Field(max_length=120)


class FillBody(StrictBody):
    fill_date: str | None = Field(default=None, max_length=10)


class NoteBody(StrictBody):
    kind: Literal["hcp_instruction", "follow_up"]
    text: str = Field(max_length=1000)
    hcp_id: str | None = Field(default=None, max_length=16)
    visible_to_patient: bool = True
    # An instruction can say which request it answers; a follow-up needs a due date.
    request_id: int | None = None
    due_date: str | None = Field(default=None, max_length=10)


class DismissBody(StrictBody):
    reason: str = Field(max_length=300)


class HcpResponseBody(StrictBody):
    """The response of an HCP who does not use the app, recorded by the care manager."""

    response: Literal["advice", "decline"]
    message: str | None = Field(default=None, max_length=1000)
    note_to_care_team: str | None = Field(default=None, max_length=1000)


class AssignHcpBody(StrictBody):
    hcp_id: str = Field(max_length=16)
    condition_id: int | None = None
    request_id: int | None = None
    # Ask an HCP who already declined this consultation again, knowingly.
    allow_declined: bool = False


class RequestUpdateBody(StrictBody):
    status: Literal["open", "in_progress", "closed"]
    resolution: str | None = Field(default=None, max_length=500)


class InviteBody(StrictBody):
    email: str = Field(max_length=254)


def _patient(db: Session, user: User, patient_id: str) -> Patient:
    patient = db.scalar(
        select(Patient).where(
            Patient.patient_id == patient_id, rbac.patient_filter(user, Patient.patient_id)
        )
    )
    if patient is None:
        raise not_found("Patient not found")
    return patient


def _owned(db: Session, user: User, model, row_id: int):
    """A row that belongs to a patient on the caller's panel, or 404."""
    row = db.get(model, row_id)
    if row is None:
        raise not_found()
    _patient(db, user, row.patient_id)
    return row


def _record(db: Session, patient: Patient, user: User | None = None) -> dict:
    viewer = PatientViewer(db, user)
    portal = care.portal_access(db, patient)
    if portal.get("email"):
        portal["email"] = viewer.email(patient.patient_id, portal["email"])
    return care.health_record(db, patient, for_patient=False, viewer=viewer) | {
        # Likely duplicate records, for the care manager to review (care audit F-16).
        "possible_duplicates": care.possible_duplicates(db, user, patient) if user else [],
        "portal": portal,
        "location": out.location_label(patient),
        "country": patient.country,
    }


@router.get("/vocabulary")
def vocabulary_options(user: User = Depends(get_current_user)) -> dict:
    """The condition and medication lists used by the patient and care-manager forms."""
    if not can_any(user, Permission.PATIENT_CARE_MANAGE, Permission.SELF_HEALTH_MANAGE):
        raise AuthError(403, "forbidden", "Your account cannot use this.")
    return {
        "conditions": vocabulary.condition_options(),
        "medications": vocabulary.medication_options(),
        "measures": list(vocabulary.DRUGS),
        "days_supply": list(vocabulary.DAYS_SUPPLY_CHOICES),
    }


@router.get("/specialties")
def specialty_options(_: User = Depends(get_current_user)) -> list[dict]:
    """The controlled list of HCP specialties (codes and labels)."""
    return vocabulary.specialty_options()


RequestStatus = Literal["open", "in_progress", "awaiting_hcp", "hcp_responded", "closed", "active"]


@router.get("/requests")
def list_requests(
    status: RequestStatus | None = None,
    type: Literal["condition_review", "medication_review", "consultation", "follow_up"]  # noqa: A002
    | None = None,
    user: User = Depends(manager),
    db: Session = Depends(get_db),
) -> dict:
    # Counts per status, the same figures as the menu count (clinical.workload: what needs the
    # care manager now, follow-ups scheduled for later, consultations with the HCP) and the
    # requests themselves, most urgent first (services/care_requests.py).
    queue = care_requests.care_queue(db, user, status=status, type_=type)
    return {"counts": queue.counts, "work": queue.work, "items": queue.items}


@router.patch("/requests/{request_id}")
def update_request(
    request_id: int,
    body: RequestUpdateBody,
    user: User = Depends(manager),
    db: Session = Depends(get_db),
) -> dict:
    request = _owned(db, user, CareRequest, request_id)
    care.update_request(db, user, request, body.status, body.resolution)
    db.commit()
    # The care record comes back with it, like every other care action.
    return {
        "request": care.request_out(db, request, viewer=PatientViewer(db, user)),
        "record": _record(db, db.get(Patient, request.patient_id), user),
    }


@router.post("/requests/{request_id}/hcp-response")
def record_hcp_response(
    request_id: int,
    body: HcpResponseBody,
    user: User = Depends(manager),
    db: Session = Depends(get_db),
) -> dict:
    """For an HCP who answers outside the app: the care manager records their response."""
    request = _owned(db, user, CareRequest, request_id)
    care.respond_consultation(
        db, user, request, response=body.response, message=body.message,
        note_to_care_team=body.note_to_care_team,
    )  # fmt: skip
    db.commit()
    return _record(db, db.get(Patient, request.patient_id), user)


@router.post("/patients", status_code=201)
def create_clinic_patient(
    body: ClinicPatientBody, user: User = Depends(manager), db: Session = Depends(get_db)
) -> dict:
    """A clinic patient's record, set up by the care manager who is then responsible."""
    patient = care.create_clinic_patient(
        db, user, name=body.name, date_of_birth=body.date_of_birth, country=body.country,
        region=body.region,
    )  # fmt: skip
    db.commit()
    return _record(db, patient, user)


@router.get("/patients/{patient_id}")
def patient_record(
    patient_id: str, user: User = Depends(manager), db: Session = Depends(get_db)
) -> dict:
    return _record(db, _patient(db, user, patient_id), user)


@router.post("/patients/{patient_id}/conditions", status_code=201)
def add_condition(
    patient_id: str,
    body: ConditionBody,
    user: User = Depends(manager),
    db: Session = Depends(get_db),
) -> dict:
    patient = _patient(db, user, patient_id)
    care.add_condition(db, user, patient, body.condition, body.other_text)
    db.commit()
    return _record(db, patient, user)


@router.post("/conditions/{condition_id}/status")
def set_condition_status(
    condition_id: int,
    body: ConditionStatusBody,
    user: User = Depends(manager),
    db: Session = Depends(get_db),
) -> dict:
    condition = _owned(db, user, PatientCondition, condition_id)
    care.set_condition_status(db, user, condition, body.status, body.reason)
    db.commit()
    return _record(db, db.get(Patient, condition.patient_id), user)


@router.post("/patients/{patient_id}/medications", status_code=201)
def add_medication(
    patient_id: str,
    body: MedicationBody,
    user: User = Depends(manager),
    db: Session = Depends(get_db),
) -> dict:
    patient = _patient(db, user, patient_id)
    care.add_medication(db, user, patient, **body.model_dump())
    db.commit()
    return _record(db, patient, user)


@router.post("/medications/{therapy_id}/confirm")
def confirm_medication(
    therapy_id: int, body: ConfirmBody, user: User = Depends(manager), db: Session = Depends(get_db)
) -> dict:
    therapy = _owned(db, user, PatientTherapy, therapy_id)
    care.confirm_medication(db, user, therapy, **body.model_dump())
    db.commit()
    return _record(db, db.get(Patient, therapy.patient_id), user)


@router.post("/medications/{therapy_id}/stop")
def stop_medication(
    therapy_id: int, user: User = Depends(manager), db: Session = Depends(get_db)
) -> dict:
    therapy = _owned(db, user, PatientTherapy, therapy_id)
    care.stop_medication(db, user, therapy)
    db.commit()
    return _record(db, db.get(Patient, therapy.patient_id), user)


@router.post("/medications/{therapy_id}/dismiss")
def dismiss_medication(
    therapy_id: int, body: DismissBody, user: User = Depends(manager), db: Session = Depends(get_db)
) -> dict:
    therapy = _owned(db, user, PatientTherapy, therapy_id)
    care.dismiss_medication(db, user, therapy, body.reason)
    db.commit()
    return _record(db, db.get(Patient, therapy.patient_id), user)


@router.patch("/medications/{therapy_id}")
def edit_medication(
    therapy_id: int,
    body: MedicationEditBody,
    user: User = Depends(manager),
    db: Session = Depends(get_db),
) -> dict:
    """Corrects a confirmed medication's dose, schedule, supply or dates (audited; adherence
    recalculated when supply or dates change)."""
    therapy = _owned(db, user, PatientTherapy, therapy_id)
    care.edit_medication(db, user, therapy, **body.model_dump())
    db.commit()
    return _record(db, db.get(Patient, therapy.patient_id), user)


@router.patch("/conditions/{condition_id}")
def edit_condition(
    condition_id: int,
    body: ConditionTextBody,
    user: User = Depends(manager),
    db: Session = Depends(get_db),
) -> dict:
    """Corrects the wording of an "Other" condition."""
    condition = _owned(db, user, PatientCondition, condition_id)
    care.edit_condition_text(db, user, condition, body.other_text)
    db.commit()
    return _record(db, db.get(Patient, condition.patient_id), user)


@router.post("/medications/{therapy_id}/fills", status_code=201)
def log_fill(
    therapy_id: int, body: FillBody, user: User = Depends(manager), db: Session = Depends(get_db)
) -> dict:
    therapy = _owned(db, user, PatientTherapy, therapy_id)
    care.require_real(db.get(Patient, therapy.patient_id))
    care.require_new_refill(
        care.log_refill(db, user, therapy, body.fill_date, FillSource.CARE_MANAGER)
    )
    db.commit()
    return _record(db, db.get(Patient, therapy.patient_id), user)


@router.post("/fills/{fill_id}/confirm")
def confirm_fill(
    fill_id: int, user: User = Depends(manager), db: Session = Depends(get_db)
) -> dict:
    """Confirm a refill the patient reported, so it counts as dispensing (care audit F-05)."""
    fill = _owned(db, user, MedicationFill, fill_id)
    care.confirm_reported_fill(db, user, fill)
    db.commit()
    return _record(db, db.get(Patient, fill.patient_id), user)


@router.post("/patients/{patient_id}/notes", status_code=201)
def add_note(
    patient_id: str, body: NoteBody, user: User = Depends(manager), db: Session = Depends(get_db)
) -> dict:
    patient = _patient(db, user, patient_id)
    care.add_note(db, user, patient, **body.model_dump())
    db.commit()
    return _record(db, patient, user)


@router.get("/patients/{patient_id}/hcp-options")
def hcp_options(
    patient_id: str,
    condition_id: int | None = Query(None),
    request_id: int | None = Query(None),
    user: User = Depends(manager),
    db: Session = Depends(get_db),
) -> dict:
    return care.hcp_options(db, _patient(db, user, patient_id), condition_id, request_id=request_id)


@router.put("/patients/{patient_id}/hcp")
def assign_hcp(
    patient_id: str,
    body: AssignHcpBody,
    user: User = Depends(manager),
    db: Session = Depends(get_db),
) -> dict:
    patient = _patient(db, user, patient_id)
    care.assign_hcp(
        db, user, patient, body.hcp_id, condition_id=body.condition_id,
        request_id=body.request_id, allow_declined=body.allow_declined,
    )  # fmt: skip
    db.commit()
    return _record(db, patient, user)


@router.post("/patients/{patient_id}/invite", status_code=201)
def invite_patient(
    patient_id: str, body: InviteBody, user: User = Depends(manager), db: Session = Depends(get_db)
) -> dict:
    """Invite the clinic patient to the portal. The invitation is bound to this record."""
    patient = _patient(db, user, patient_id)
    inv, dev_link = care.invite(db, user, patient, body.email)
    db.commit()
    result = {"invitation": invitations.out(db, inv, user), "record": _record(db, patient, user)}
    if dev_link:
        result["dev_link"] = dev_link  # local run without a mail server only
    return result
