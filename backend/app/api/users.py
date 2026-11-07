"""Account administration: view accounts, change status, change assignments, and
permanently delete patient accounts.

There is deliberately no endpoint that changes a role. Assignments (data scope) and status
are editable; permissions follow only from the role the account was created with.
"""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import Field
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app import audit
from app.api.deps import not_found, require_permission
from app.api.schemas import StrictBody
from app.auth import erasure, invitations
from app.auth.errors import AuthError
from app.auth.provisioning import HCPS, OWN_HCP, OWN_PATIENT, PATIENTS, assignments
from app.auth.service import seeded_reviewer
from app.auth.sessions import sessions
from app.clinical import activity, care, records, specialties
from app.clinical import hcps as hcp_records
from app.content import qualifications
from app.core import age, jurisdiction, pii, ratelimit, search
from app.core.db import get_db
from app.core.permissions import Permission, can, permissions_for
from app.models import (
    CareRequest,
    Hcp,
    Patient,
    PatientHcp,
    RepHcp,
    SpecialtyChangeRequest,
    User,
)
from app.models.enums import AccountSource, AccountStatus, CareRequestStatus
from app.services import serializers as out

router = APIRouter(prefix="/api/admin/users", tags=["users"])

manager = require_permission(Permission.USER_MANAGE)
qualifier = require_permission(Permission.MLR_QUALIFICATION_MANAGE)
location_verifiers = require_permission(Permission.SPECIALTY_MANAGE)
deleter = require_permission(Permission.USER_DELETE)


class StatusBody(StrictBody):
    status: Literal["active", "disabled"]
    # Disabling a representative: another active representative who takes the HCPs that would
    # otherwise have none (admin audit ADM-14). Without it they stay assigned to the disabled
    # account, and only the administrator works them.
    reassign_hcps_to: int | None = None


class DeleteBody(StrictBody):
    """The account's deletion reference (its patient id, or ACCOUNT-<number>), typed by the
    administrator to confirm, and optionally the erasure request this deletion carries out."""

    confirm: str = Field(max_length=32)
    privacy_request_id: int | None = None


class SpecialtiesBody(StrictBody):
    specialties: list[Annotated[str, Field(max_length=64)]] = Field(max_length=10)


class DecisionBody(StrictBody):
    notes: str | None = Field(default=None, max_length=500)


class AssignmentBody(StrictBody):
    patient_ids: list[Annotated[str, Field(max_length=16)]] | None = Field(None, max_length=500)
    hcp_ids: list[Annotated[str, Field(max_length=16)]] | None = Field(None, max_length=500)
    patient_id: str | None = Field(None, max_length=16)
    hcp_id: str | None = Field(None, max_length=16)


def account_state(user: User) -> str:
    if user.status == AccountStatus.DISABLED:
        return "disabled"
    if not user.verified:
        return "pending_registration"
    return "verified"


def _pending_registration(user: User) -> None:
    if account_state(user) != "pending_registration":
        raise AuthError(409, "not_pending", "This account is not waiting for email verification.")


def _summary(db: Session, user: User) -> dict:
    """Account administration never shows patient PII: a patient's account is listed with a
    masked name and email (`core.pii`); administrators act on it by id."""
    inviter = db.get(User, user.invited_by_user_id) if user.invited_by_user_id else None
    patient = pii.is_patient_account(user)
    return {
        "id": user.id,
        "name": pii.mask_name(user.display_name) if patient else user.display_name,
        "email": pii.mask_email(user.email) if patient else user.email,
        "role": user.role,
        "status": user.status,
        # F8: pending registration (registered, code not entered), verified, disabled. A
        # pending invitation has no account yet: it is listed with invitations.
        "account_state": account_state(user),
        "verified": user.verified,
        "email_verified": user.verified,
        "professionally_verified": user.professionally_verified,
        "verification_source": user.verification_source,
        # Never the date of birth itself: only whether the holder is a minor.
        "age_band": age.age_band(user),
        # Country of residence as the person gave it (never a demo record's city).
        "location": jurisdiction.label(user.country, user.region),
        "country": user.country,
        "invited_by": invitations.person(inviter),
        "source": user.source,
        "created_at": user.created_at,
        "last_login_at": user.last_login_at,
        "assignment": assignments.summary(db, user),
        # Typed to confirm a patient account's deletion (auth/erasure.deletion_reference).
        "deletion_reference": erasure.deletion_reference(user) if patient else None,
    }


def _lineage(db: Session, user: User) -> list[dict]:
    """Who brought this account in, back to the administrator or the platform."""
    chain, seen, current = [], set(), user
    while current is not None and current.id not in seen:
        seen.add(current.id)
        chain.append(invitations.person(current))
        current = db.get(User, current.invited_by_user_id) if current.invited_by_user_id else None
    return list(reversed(chain))


def _detail(db: Session, user: User) -> dict:
    result = _summary(db, user)
    result["lineage"] = _lineage(db, user)
    result["professionally_verified_at"] = user.professionally_verified_at
    result["permissions"] = sorted(permissions_for(user.role))
    if user.hcp_id is not None:
        h = db.get(Hcp, user.hcp_id)
        if h is not None:
            result["practice"] = specialties.location_out(h)
    if can(user, Permission.CONTENT_APPROVE):
        # MLR disciplines this reviewer may sign off (rule 78).
        result["mlr_disciplines"] = qualifications.disciplines_of(db, user.id)
    kind = result["assignment"]["kind"]
    if kind == PATIENTS:
        ids = assignments.patient_ids(db, user)
        rows = (
            db.scalars(
                select(Patient)
                .where(Patient.patient_id.in_(ids))
                .order_by(*activity.patient_order())
            )
            if ids
            else []
        )
        result["patients"] = [
            {
                "patient_id": p.patient_id,
                "name": out.patient_name(p),
                "risk_segment": p.risk_segment,
            }
            for p in rows
        ]
    elif kind == HCPS:
        ids = assignments.hcp_ids(db, user)
        rows = db.scalars(select(Hcp).where(Hcp.hcp_id.in_(ids))) if ids else []
        result["hcps"] = [
            {
                "hcp_id": h.hcp_id,
                "name": out.hcp_name(h),
                "specialties": hcp_records.specialty_out(db, h.hcp_id),
            }
            for h in rows
        ]
    elif kind == OWN_PATIENT and user.patient_id:
        p = db.get(Patient, user.patient_id)
        result["patient"] = {"patient_id": p.patient_id, "name": out.patient_name(p)}
    elif kind == OWN_HCP and user.hcp_id:
        h = db.get(Hcp, user.hcp_id)
        result["hcp"] = {
            "hcp_id": h.hcp_id,
            "name": out.hcp_name(h),
            "origin": h.origin,
            "specialties": hcp_records.specialty_out(db, h.hcp_id),
            "pending_request": hcp_records.pending_for(db, h.hcp_id),
        }
    return result


def _get(db: Session, user_id: int) -> User:
    user = db.get(User, user_id)
    if user is None:
        raise not_found("Account not found")
    return user


@router.get("")
def list_users(
    role: str | None = None,
    status: str | None = None,
    source: str | None = None,
    q: str | None = None,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    _: User = Depends(manager),
    db: Session = Depends(get_db),
) -> dict:
    where = []
    if role:
        where.append(User.role == role)
    if status:
        where.append(User.status == status)
    if source:
        where.append(User.source == source)
    if q:
        like = search.contains_pattern(q)
        # Patient accounts never match a name or email search here: one masked hit for a typed
        # name would reveal whose account it is.
        where.append(
            and_(
                or_(
                    User.display_name.ilike(like, escape=search.ESCAPE),
                    User.email.ilike(like, escape=search.ESCAPE),
                ),
                User.patient_id.is_(None),
                User.role.not_in(pii.PATIENT_ROLES),
            )
        )
    total = db.scalar(select(func.count()).select_from(User).where(*where))
    by_role = dict(db.execute(select(User.role, func.count()).group_by(User.role)).all())
    # Registered accounts first, newest first: those are the ones an admin acts on.
    rows = db.scalars(
        select(User)
        .where(*where)
        .order_by(
            User.source.in_((AccountSource.SIGNUP, AccountSource.INVITATION)).desc(),
            User.created_at.desc(),
            User.id,
        )
        .limit(limit)
        .offset(offset)
    ).all()
    return {"total": total, "by_role": by_role, "items": [_summary(db, u) for u in rows]}


@router.get("/{user_id}")
def get_user(user_id: int, _: User = Depends(manager), db: Session = Depends(get_db)) -> dict:
    return _detail(db, _get(db, user_id))


def _active_reps(db: Session, exclude: int) -> list[User]:
    """Active accounts that work assigned HCPs (representatives), other than `exclude`."""
    rows = db.scalars(
        select(User)
        .where(User.status == AccountStatus.ACTIVE, User.id != exclude)
        .order_by(User.id)
    )
    return [u for u in rows if can(u, Permission.HCP_READ_ASSIGNED)]


def _hcps_left_without_rep(db: Session, rep: User) -> list[str]:
    """The representative's HCPs that no other active representative is assigned to."""
    others = {u.id for u in _active_reps(db, rep.id)}
    mine = list(db.scalars(select(RepHcp.hcp_id).where(RepHcp.rep_user_id == rep.id)))
    covered = set(
        db.scalars(
            select(RepHcp.hcp_id).where(RepHcp.hcp_id.in_(mine), RepHcp.rep_user_id.in_(others))
        )
    )
    return sorted(h for h in mine if h not in covered)


@router.patch("/{user_id}/status")
def set_status(
    user_id: int, body: StatusBody, admin: User = Depends(manager), db: Session = Depends(get_db)
) -> dict:
    user = _get(db, user_id)
    if user.id == admin.id:
        raise AuthError(409, "cannot_change_self", "You cannot change your own account status.")
    if user.source == AccountSource.SYSTEM:
        raise AuthError(409, "system_account", "The system administrator cannot be disabled.")
    if body.status == AccountStatus.ACTIVE and not user.verified:
        raise AuthError(409, "not_verified", "This account has not verified its email yet.")
    if body.status == AccountStatus.ACTIVE and seeded_reviewer(user):
        raise AuthError(
            409,
            "reviewer_by_invitation_only",
            "MLR reviewers exist only by invitation. Invite this person instead.",
        )
    previous = user.status
    moved = returned = links_ended = hcps_moved = 0
    target = None
    if body.reassign_hcps_to is not None:
        target = db.get(User, body.reassign_hcps_to)
        if (
            body.status != AccountStatus.DISABLED
            or not can(user, Permission.HCP_READ_ASSIGNED)
            or target is None
            or target.id == user.id
            or target.status != AccountStatus.ACTIVE
            or not can(target, Permission.HCP_READ_ASSIGNED)
        ):
            raise AuthError(
                422,
                "invalid_reassignment",
                "Choose another active representative to take this representative's HCPs.",
            )
    if body.status == AccountStatus.DISABLED and can(user, Permission.PATIENT_CARE_MANAGE):
        # A care manager's real patients are never left without one: refuse when nobody
        # could take them, otherwise move them (with their open work) before disabling.
        impact = records.transfer_impact(db, user)
        if impact["real_patients"] and impact["to"] is None:
            raise AuthError(
                409,
                "no_other_care_manager",
                "No other active care manager could take over this care manager's patients.",
            )
    user.status = body.status
    revoked = 0
    if body.status == AccountStatus.DISABLED:
        sessions.revoke_all(db, user)  # signs the account out everywhere, immediately
        # Invitations it sent can no longer be accepted: its authority has ended.
        revoked = invitations.revoke_from(db, user, admin)
        if can(user, Permission.PATIENT_CARE_MANAGE):
            moved = records.transfer_patients(db, user, admin)
        if user.hcp_id:
            # Consultations waiting for this HCP go back to their care managers.
            returned = care.return_consultations(db, admin, user.hcp_id)
            # And they leave every care team: no current patient data stays reachable.
            # Reactivation does not bring the links back.
            links_ended = care.end_care_team(db, admin, user.hcp_id)
        if can(user, Permission.HCP_READ_ASSIGNED):
            if target is not None:
                # HCPs nobody else covers go to the chosen representative first, so their open
                # work follows them below.
                for hcp_id in _hcps_left_without_rep(db, user):
                    db.add(RepHcp(rep_user_id=target.id, hcp_id=hcp_id))
                    hcps_moved += 1
                db.flush()
            # Its open HCP work goes to another representative assigned to the same HCP.
            from app.commercial import tasks as hcp_tasks

            hcp_tasks.reassign_open_work(db)
    elif can(user, Permission.PATIENT_CARE_MANAGE):
        records.adopt_unassigned(db, admin.username, admin.role)
    audit.record(
        db,
        "account_status_changed",
        "user",
        user.id,
        actor=admin.username,
        actor_role=admin.role,
        detail={
            "account": user.email,
            "previous": previous,
            "new": body.status,
            "invitations_revoked": revoked,
            "patients_moved": moved,
            "consultations_returned": returned,
            "care_team_links_ended": links_ended,
            "hcps_reassigned": hcps_moved,
            "hcps_reassigned_to": target.id if target is not None else None,
        },
    )
    db.commit()
    return _detail(db, user) | {"care_team_links_ended": links_ended, "hcps_reassigned": hcps_moved}


@router.get("/{user_id}/impact")
def disable_impact(user_id: int, _: User = Depends(manager), db: Session = Depends(get_db)) -> dict:
    """What disabling this account would change, shown before the administrator confirms."""
    user = _get(db, user_id)
    result: dict = {
        "real_patients": 0, "open_requests": 0, "to": None, "consultations": 0,
        "care_team_patients": 0, "hcps_without_rep": [], "reps_available": [],
    }  # fmt: skip
    if can(user, Permission.HCP_READ_ASSIGNED):
        # HCPs that would have no active representative, and who could take them (ADM-14).
        left = _hcps_left_without_rep(db, user)
        result["hcps_without_rep"] = [
            {"hcp_id": h.hcp_id, "name": out.hcp_name(h)}
            for h in db.scalars(select(Hcp).where(Hcp.hcp_id.in_(left)).order_by(Hcp.hcp_id))
        ]
        result["reps_available"] = [
            {"id": u.id, "name": u.display_name} for u in _active_reps(db, user.id)
        ]
    if can(user, Permission.PATIENT_CARE_MANAGE):
        result |= records.transfer_impact(db, user)
    if user.hcp_id:
        result["consultations"] = db.scalar(
            select(func.count())
            .select_from(CareRequest)
            .where(
                CareRequest.assigned_hcp_id == user.hcp_id,
                CareRequest.status == CareRequestStatus.AWAITING_HCP,
            )
        )
        result["care_team_patients"] = db.scalar(
            select(func.count()).select_from(PatientHcp).where(PatientHcp.hcp_id == user.hcp_id)
        )
    return result


@router.get("/attention/unassigned")
def unassigned_patients(_: User = Depends(manager), db: Session = Depends(get_db)) -> list[dict]:
    """Real patients waiting for a care manager (none active when they registered)."""
    return [
        {"patient_id": pid, "name": out.patient_name(db.get(Patient, pid))}
        for pid in records.unassigned_real_patients(db)
    ]


@router.put("/{user_id}/assignments")
def set_assignments(
    user_id: int,
    body: AssignmentBody,
    admin: User = Depends(manager),
    db: Session = Depends(get_db),
) -> dict:
    """Replaces what the account is assigned to. Role and permissions are not affected."""
    user = _get(db, user_id)
    before = assignments.summary(db, user)
    after = assignments.replace(
        db, user, **body.model_dump(), fields_set=set(body.model_fields_set), actor=admin
    )
    audit.record(
        db,
        "assignments_changed",
        "user",
        user.id,
        actor=admin.username,
        actor_role=admin.role,
        detail={"account": user.email, "role": user.role, "before": before, "after": after},
    )
    db.commit()
    return _detail(db, user)


@router.delete("/{user_id}")
def delete_account(
    user_id: int, body: DeleteBody, admin: User = Depends(deleter), db: Session = Depends(get_db)
) -> dict:
    """Permanently deletes a patient account and the patient's own data (auth/erasure.py).
    Professional accounts are disabled instead, never deleted."""
    user = _get(db, user_id)
    result = erasure.erase_patient(db, admin, user, body.confirm, body.privacy_request_id)
    db.commit()
    return result


@router.post("/{user_id}/verification/resend")
def resend_verification(
    user_id: int, admin: User = Depends(manager), db: Session = Depends(get_db)
) -> dict:
    """Sends a pending registration a fresh one-time code (F8): the earlier code stops
    working, the usual expiry and resend cooldown apply, the account stays pending until the
    holder enters the code. The code is never shown to the administrator."""
    from app.auth.otp import otp_service

    user = _get(db, user_id)
    _pending_registration(user)
    ratelimit.consume(db, "admin_verification_resend", str(user.id))
    issued = otp_service.issue(db, user, respect_cooldown=True)
    audit.record(
        db, "verification_resent_by_admin", "user", user.id, actor=admin.username,
        actor_role=admin.role,
    )  # fmt: skip
    db.commit()
    return {"sent": True, "expires_in": issued.expires_in, "resend_in": issued.resend_in}


class CancelBody(StrictBody):
    # The account's deletion reference, typed to confirm.
    confirm: str = Field(max_length=64)


@router.post("/{user_id}/verification/cancel")
def cancel_verification(
    user_id: int, body: CancelBody, admin: User = Depends(deleter),
    db: Session = Depends(get_db),
) -> dict:  # fmt: skip
    """Cancels a pending registration (F8): the unverified account and its codes are removed
    through the erasure path (audit rows kept, identifiers redacted), so the address can
    register again. A verified account is never removed this way."""
    user = _get(db, user_id)
    _pending_registration(user)
    audit.record(
        db, "registration_cancelled", "user", user.id, actor=admin.username,
        actor_role=admin.role,
    )  # fmt: skip
    result = erasure.erase_patient(db, admin, user, body.confirm)
    db.commit()
    return {"cancelled": True, **result}


class MlrDisciplinesBody(StrictBody):
    disciplines: list[Literal["medical", "legal", "regulatory"]] = Field(max_length=3)


@router.post("/{user_id}/hcp-location/verify")
def verify_hcp_location(
    user_id: int, admin: User = Depends(location_verifiers), db: Session = Depends(get_db)
) -> dict:
    """An administrator marks an HCP's recorded practice location as checked (F1)."""
    user = _get(db, user_id)
    hcp = db.get(Hcp, user.hcp_id) if user.hcp_id else None
    if hcp is None:
        raise AuthError(409, "not_an_hcp", "Practice locations apply to HCP accounts only.")
    specialties.verify_location(db, admin, hcp)
    db.commit()
    return _detail(db, user)


@router.put("/{user_id}/mlr-qualifications")
def set_mlr_qualifications(
    user_id: int,
    body: MlrDisciplinesBody,
    admin: User = Depends(qualifier),
    db: Session = Depends(get_db),
) -> dict:
    """An administrator records which MLR disciplines a reviewer may sign off. An assignment:
    the role is unchanged, and it approves nothing (Master_Build rule 78)."""
    user = _get(db, user_id)
    try:
        qualifications.set_disciplines(db, admin, user, list(dict.fromkeys(body.disciplines)))
    except qualifications.QualificationError as exc:
        raise AuthError(409, exc.code, str(exc)) from None
    db.commit()
    return _detail(db, user)


@router.put("/{user_id}/specialties")
def set_specialties(
    user_id: int,
    body: SpecialtiesBody,
    admin: User = Depends(manager),
    db: Session = Depends(get_db),
) -> dict:
    """An administrator sets an HCP's specialties (0..n, controlled list). The HCP cannot."""
    user = _get(db, user_id)
    hcp = db.get(Hcp, user.hcp_id) if user.hcp_id else None
    if hcp is None or not can(user, Permission.SELF_SPECIALTY_REQUEST):
        raise AuthError(409, "not_an_hcp", "Specialties apply to HCP accounts only.")
    if hcp_records.pending_for(db, hcp.hcp_id):
        raise AuthError(409, "request_pending", "Decide the HCP's pending change request first.")
    result = hcp_records.set_specialties(db, admin, hcp, body.specialties, why="administrator")
    db.commit()
    return _detail(db, user) | {"consultations_returned": result["consultations_returned"]}


# --- HCP specialty change requests (part of the administrator's request centre) ---------

requests_router = APIRouter(prefix="/api/admin/specialty-requests", tags=["users"])


@requests_router.get("")
def list_specialty_requests(
    status: Literal["pending", "approved", "rejected"] | None = None,
    _: User = Depends(manager),
    db: Session = Depends(get_db),
) -> dict:
    query = select(SpecialtyChangeRequest).order_by(SpecialtyChangeRequest.id.desc())
    if status:
        query = query.where(SpecialtyChangeRequest.status == status)
    counts = dict(
        db.execute(
            select(SpecialtyChangeRequest.status, func.count()).group_by(
                SpecialtyChangeRequest.status
            )
        ).all()
    )
    return {
        "counts": counts,
        "items": [hcp_records.request_out(db, r, staff=True) for r in db.scalars(query)],
    }


@requests_router.post("/{request_id}/{decision}")
def decide_specialty_request(
    request_id: int,
    decision: Literal["approve", "reject"],
    body: DecisionBody,
    admin: User = Depends(manager),
    db: Session = Depends(get_db),
) -> dict:
    """Only an approval changes the HCP's specialties, and only if they are unchanged since
    the request was made."""
    row = hcp_records.decide(db, admin, request_id, decision == "approve", body.notes)
    db.commit()
    return hcp_records.request_out(db, row, staff=True)
