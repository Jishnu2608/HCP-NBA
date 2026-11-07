"""Privacy requests (data-subject requests).

A request is a ticket: submitting it records what was asked and by whom, and a person with
`privacy:manage` works it and records the outcome. Nothing is changed or deleted by
submitting. The one request answered automatically is a copy of your own data
(`export`), which is a download, not a ticket.
"""

from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import audit
from app.auth.errors import AuthError
from app.core import jurisdiction
from app.core.config import get_settings
from app.core.permissions import Permission, can
from app.models import PrivacyRequest, User
from app.models.tables import utcnow

TYPES: dict[str, str] = {
    "access": "Access my personal data",
    "rectification": "Correct my personal data",
    "erasure": "Delete my personal data / account",
    "restriction": "Restrict processing of my data",
    "portability": "Receive my data in a portable format",
    "objection": "Object to processing of my data",
    "consent_withdrawal": "Withdraw a consent",
    "other": "Other privacy question",
}
# The lifecycle (F8). A decision (approved / rejected) carries its reason; a correction or a
# restriction is carried out only once approved, and the request is then completed.
STATUSES = (
    "submitted", "in_review", "info_required", "approved", "rejected", "completed", "closed",
)  # fmt: skip
OPEN = ("submitted", "in_review", "info_required", "approved")
NEXT = {
    "submitted": {"in_review", "info_required", "rejected"},
    "in_review": {"info_required", "approved", "rejected", "completed"},
    "info_required": {"in_review", "rejected"},
    "approved": {"completed"},
    "rejected": {"closed"},
    "completed": {"closed"},
    "closed": set(),
}
# How the requester's identity was checked before a correction is applied.
IDENTITY_METHODS = {
    "id_document": "Identity document checked",
    "video_call": "Video call with identity document",
    "verified_account_and_dob": "Verified account email and current date of birth confirmed",
    "in_person": "In person at the clinic",
}
# What a correction may change: identity fields only, never clinical records.
RECTIFIABLE = ("first_name", "last_name", "birth_date")


def clean_changes(changes: dict | None) -> dict | None:
    """A requested correction of name or date of birth (F8)."""
    from datetime import date

    if not changes:
        return None
    out = {}
    for key, value in changes.items():
        if key not in RECTIFIABLE:
            raise AuthError(
                422, "invalid_change", "Only name and date of birth can be corrected here."
            )
        value = (str(value) if value is not None else "").strip()
        if key == "birth_date":
            try:
                day = date.fromisoformat(value)
            except ValueError:
                raise AuthError(
                    422, "invalid_change", "Give the date of birth as YYYY-MM-DD."
                ) from None
            if not date(1900, 1, 1) <= day <= utcnow().date():
                raise AuthError(422, "invalid_change", "The date of birth is not plausible.")
            out[key] = day.isoformat()
        else:
            if not 1 <= len(value) <= 64:
                raise AuthError(422, "invalid_change", "A name is 1 to 64 characters.")
            out[key] = value
    return out or None


def create_request(
    db: Session, user: User, type_: str, details: str | None, changes: dict | None = None
) -> PrivacyRequest:
    if type_ not in TYPES:
        raise AuthError(422, "invalid_request_type", "Choose a request type.")
    changes = clean_changes(changes) if type_ == "rectification" else None
    already = db.scalar(
        select(PrivacyRequest.id).where(
            PrivacyRequest.user_id == user.id,
            PrivacyRequest.type == type_,
            PrivacyRequest.status.in_(OPEN),
        )
    )
    if already is not None:
        raise AuthError(
            409, "request_open", "You already have an open request of this type. We will answer it."
        )
    days = get_settings().privacy_response_days
    now = utcnow()
    row = PrivacyRequest(
        user_id=user.id,
        type=type_,
        status="submitted",
        details=(details or "").strip()[:2000] or None,
        requested_changes=changes,
        jurisdiction=jurisdiction.code(user.country, user.region),
        created_at=now,
        updated_at=now,
        respond_by=(now + timedelta(days=days)).date() if days else None,
    )
    db.add(row)
    db.flush()
    # The request text can hold personal details: it is not copied into the audit log.
    audit.record(
        db, "privacy_request_submitted", "privacy_request", row.id, actor=user.username,
        actor_role=user.role, detail={"type": type_},
    )  # fmt: skip
    return row


def out(row: PrivacyRequest, *, with_requester: User | None = None) -> dict:
    data = {
        "id": row.id,
        "type": row.type,
        "type_label": TYPES.get(row.type, row.type),
        "status": row.status,
        "details": row.details,
        "resolution": row.resolution,
        "jurisdiction": row.jurisdiction,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
        "respond_by": row.respond_by,
        # Set once the requester's account was deleted (the request is kept as the record).
        "subject_label": row.subject_label,
        "decision": row.decision,
        "decision_reason": row.decision_reason,
        "completed_at": row.completed_at,
        "requested_changes": row.requested_changes,
        "next_statuses": sorted(NEXT.get(row.status, ())),
    }
    if with_requester is not None:
        # The handler's view (privacy:manage): the identity check and the correction applied.
        from app.core import pii as _pii
        from app.legal import restriction

        data["identity"] = {
            "method": row.identity_method,
            "method_label": IDENTITY_METHODS.get(row.identity_method or "", None),
            "verified_at": row.identity_verified_at,
        }
        data["previous_values"] = (
            {
                k: _pii.mask_name(v) if k != "birth_date" else "****-**-**"
                for k, v in row.previous_values.items()
            }
            if row.previous_values
            else None
        )
        data["applied_values"] = row.applied_values
        data["restriction"] = (
            restriction.out(restriction.active(_session(row), with_requester.patient_id))
            if with_requester.patient_id
            else None
        )
        from app.auth.erasure import deletion_reference
        from app.core import pii

        # A patient's privacy request is worked by id: their name and email stay masked for
        # the privacy managers (`core.pii`).
        patient = pii.is_patient_account(with_requester)
        name, email = with_requester.display_name, with_requester.email
        data["requester"] = {
            "id": with_requester.id,
            "name": pii.mask_name(name) if patient else name,
            "email": pii.mask_email(email) if patient else email,
            "role": with_requester.role,
            # Display hint: a patient account can be deleted from this request.
            "deletable": can(with_requester, Permission.SELF_HEALTH_MANAGE),
            "deletion_reference": deletion_reference(with_requester),
        }
    return data


def own(db: Session, user: User) -> list[dict]:
    rows = db.scalars(
        select(PrivacyRequest)
        .where(PrivacyRequest.user_id == user.id)
        .order_by(PrivacyRequest.id.desc())
    )
    return [out(r) for r in rows]


def _session(row: PrivacyRequest) -> Session:
    from sqlalchemy.orm import object_session

    return object_session(row)


def _get(db: Session, request_id: int) -> PrivacyRequest:
    row = db.get(PrivacyRequest, request_id)
    if row is None:
        raise AuthError(404, "request_not_found", "Request not found.")
    return row


def update(db: Session, handler: User, request_id: int, status: str, resolution: str | None):
    row = _get(db, request_id)
    if status not in STATUSES:
        raise AuthError(422, "invalid_status", "Choose a valid status.")
    if row.status in ("completed", "rejected", "closed") and status != "closed":
        raise AuthError(409, "request_closed", "This request is already closed.")
    if status in ("completed", "rejected", "approved") and not (resolution or "").strip():
        raise AuthError(422, "resolution_required", "Record the reason or what was done.")
    if status not in NEXT.get(row.status, ()):
        raise AuthError(
            409,
            "invalid_transition",
            f"A {row.status.replace('_', ' ')} request cannot become {status.replace('_', ' ')}.",
        )
    if (
        status == "completed"
        and row.type == "rectification"
        and row.requested_changes
        and not row.applied_values
    ):
        raise AuthError(409, "not_applied", "Apply the approved correction; it then completes.")
    previous = row.status
    row.status = status
    row.resolution = (resolution or "").strip()[:2000] or row.resolution
    if status in ("approved", "rejected"):
        row.decision, row.decision_reason = status, (resolution or "").strip()[:2000]
    if status == "completed":
        row.completed_at = utcnow()
    row.handled_by_user_id = handler.id
    row.updated_at = utcnow()
    audit.record(
        db, "privacy_request_updated", "privacy_request", row.id, actor=handler.username,
        actor_role=handler.role, detail={"previous": previous, "new": status},
    )  # fmt: skip
    db.flush()
    return row


def verify_identity(db: Session, handler: User, request_id: int, method: str) -> PrivacyRequest:
    """Records how the requester's identity was checked before a correction (F8)."""
    row = _get(db, request_id)
    if method not in IDENTITY_METHODS:
        raise AuthError(422, "invalid_method", "Choose how the identity was checked.")
    if row.status not in OPEN:
        raise AuthError(409, "request_closed", "This request is already closed.")
    row.identity_method, row.identity_verified_at = method, utcnow()
    row.identity_verified_by_user_id = handler.id
    audit.record(
        db, "privacy_identity_verified", "privacy_request", row.id, actor=handler.username,
        actor_role=handler.role, detail={"method": method},
    )  # fmt: skip
    return row


def apply_rectification(db: Session, handler: User, request_id: int) -> PrivacyRequest:
    """Applies an approved, identity-checked correction of name or date of birth to the
    requester's patient record and account. Clinical records are not touched. The values
    before and after stay on the request; the audit names the fields only."""
    from datetime import date

    from app.models import Patient

    row = _get(db, request_id)
    if row.type != "rectification" or not row.requested_changes:
        raise AuthError(409, "nothing_to_apply", "This request asks for no correction.")
    if row.status != "approved":
        raise AuthError(409, "not_approved", "Approve the request before applying it.")
    if row.identity_verified_at is None:
        raise AuthError(409, "identity_not_verified", "Record the identity check first.")
    requester = db.get(User, row.user_id) if row.user_id else None
    patient = db.get(Patient, requester.patient_id) if requester and requester.patient_id else None
    if requester is None:
        raise AuthError(409, "no_requester", "The requester's account no longer exists.")
    previous, applied = {}, {}
    for key, value in row.requested_changes.items():
        if key == "birth_date":
            new = date.fromisoformat(value)
            previous[key] = (
                (patient.birth_date if patient else requester.date_of_birth).isoformat()
                if (patient or requester.date_of_birth)
                else None
            )
            if patient is not None:
                patient.birth_date = new
            requester.date_of_birth = new
        elif patient is not None:
            previous[key] = getattr(patient, key)
            setattr(patient, key, value)
        else:
            previous[key] = None
        applied[key] = value
    if patient is not None and ({"first_name", "last_name"} & set(applied)):
        requester.display_name = f"{patient.first_name} {patient.last_name}".strip()
    row.previous_values, row.applied_values = previous, applied
    row.status, row.completed_at, row.handled_by_user_id = "completed", utcnow(), handler.id
    row.resolution = row.resolution or "Correction applied."
    audit.record(
        db, "privacy_rectification_applied", "privacy_request", row.id, actor=handler.username,
        actor_role=handler.role, detail={"fields": sorted(applied)},
    )  # fmt: skip
    db.flush()
    return row


def apply_restriction(db: Session, handler: User, request_id: int, reason: str) -> PrivacyRequest:
    """Starts restriction of processing for the requester's patient record (F8)."""
    from app.legal import restriction

    row = _get(db, request_id)
    if row.type != "restriction":
        raise AuthError(409, "wrong_type", "This is not a restriction request.")
    if row.status != "approved":
        raise AuthError(409, "not_approved", "Approve the request before applying it.")
    requester = db.get(User, row.user_id) if row.user_id else None
    if requester is None or not requester.patient_id:
        raise AuthError(409, "no_patient_record", "Restriction applies to a patient record.")
    restriction.start(db, handler, requester.patient_id, reason, request_id=row.id)
    row.status, row.completed_at, row.handled_by_user_id = "completed", utcnow(), handler.id
    row.resolution = (reason or "").strip()[:2000]
    db.flush()
    return row
