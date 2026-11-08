"""Data scope: which rows a user may see, given their permissions and their assignments.

Permissions (core/permissions.py) say what kind of thing a user may do. This module turns
that into SQL filters using the assignment tables, so scope is enforced in the query and
the UI only mirrors it.

  *_READ_ALL         every row
  *_READ_ASSIGNED    rows linked to the user in rep_hcp / care_manager_patient
  NBA_READ_GATED     blocked or held-back recommendations, identity hidden
  SELF_*             the single record in user.patient_id / user.hcp_id (see api/me.py)
"""

from datetime import date

from sqlalchemy import and_, false, or_, select, true
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from app.clinical import activity
from app.core.permissions import Permission as P
from app.core.permissions import can, can_any
from app.models import CareManagerPatient, Consent, Nba, Patient, PatientHcp, RepHcp, User
from app.models.enums import ConsentPurpose, NbaStatus, TargetType


def assigned_hcp_ids(user: User):
    return select(RepHcp.hcp_id).where(RepHcp.rep_user_id == user.id)


def assigned_patient_ids(user: User):
    return select(CareManagerPatient.patient_id).where(
        CareManagerPatient.care_manager_user_id == user.id
    )


def hcp_filter(user: User, column) -> ColumnElement[bool]:
    """WHERE clause limiting an HCP id column to what the user may see in full."""
    if can(user, P.HCP_READ_ALL):
        return true()
    if can(user, P.HCP_READ_ASSIGNED):
        from app.commercial.territories import authorised_hcp_ids

        # Assigned HCPs, and HCPs this representative is authorised to engage outside their
        # territory for now (BIZ-11). Ownership stays with the assignment.
        return or_(column.in_(assigned_hcp_ids(user)), column.in_(authorised_hcp_ids(user)))
    return false()


def patient_filter(user: User, column) -> ColumnElement[bool]:
    """WHERE clause limiting a patient id column to what the user may see in full."""
    if can(user, P.PATIENT_READ_ALL):
        return true()
    if can(user, P.PATIENT_READ_ASSIGNED):
        return column.in_(assigned_patient_ids(user))
    return false()


def nba_filter(user: User) -> ColumnElement[bool]:
    """Recommendations the user may see, never those of a domain the institution switched off
    (BIZ-03): care holds patient recommendations, pharma HCP recommendations."""
    off = getattr(user, "disabled_domains", ()) or ()
    hidden = [t for d, t in (("care", TargetType.PATIENT), ("pharma", TargetType.HCP)) if d in off]
    base = _nba_scope(user)
    return and_(base, Nba.target_type.not_in(hidden)) if hidden else base


def _nba_scope(user: User) -> ColumnElement[bool]:
    if can(user, P.NBA_READ_ALL):
        return true()
    clauses = []
    if can(user, P.NBA_READ_GATED):
        clauses.append(or_(Nba.status == NbaStatus.BLOCKED, Nba.withheld.is_not(None)))
    if can(user, P.NBA_READ_HCP_ASSIGNED):
        from app.commercial.territories import authorised_hcp_ids
        from app.models import AuditLog

        clauses.append(
            and_(Nba.target_type == TargetType.HCP, Nba.target_id.in_(assigned_hcp_ids(user)))
        )
        # An authorised external representative sees only the proposals they made (BIZ-11).
        clauses.append(
            and_(
                Nba.target_type == TargetType.HCP,
                Nba.target_id.in_(authorised_hcp_ids(user)),
                Nba.origin == "rep",
                Nba.id.in_(
                    select(AuditLog.nba_id).where(
                        AuditLog.action == "nba_proposed_by_rep",
                        AuditLog.actor_user_id == user.id,
                    )
                ),
            )
        )
    if can(user, P.NBA_READ_PATIENT_ASSIGNED):
        clauses.append(
            and_(
                Nba.target_type == TargetType.PATIENT,
                Nba.target_id.in_(assigned_patient_ids(user)),
            )
        )
    return or_(*clauses) if clauses else false()


def can_review(user: User, nba: Nba) -> bool:
    """May approve, send, redraft and record outcomes. HCP outreach is the representative's
    alone (F-02): `hcp:contact:propose`, and the recommendation must be visible to them, which
    `nba_filter` limits to their assigned HCPs and their own proposals for HCPs they are
    authorised to engage from another territory."""
    if nba.target_type == TargetType.HCP:
        return can(user, P.HCP_CONTACT_PROPOSE)
    return can(user, P.NBA_REVIEW_PATIENT)


def can_reject(user: User, nba: Nba) -> bool:
    """May stop a recommendation. An administrator reviewing HCP recommendations may stop one
    (governance) without being able to approve or send it."""
    if can_review(user, nba):
        return True
    return nba.target_type == TargetType.HCP and can(user, P.NBA_REVIEW_HCP)


def can_see_target_profile(user: User) -> bool:
    """Gate-outcome readers see recommendations and gate results, not the person behind them."""
    return can_any(user, P.NBA_READ_ALL, P.NBA_READ_HCP_ASSIGNED, P.NBA_READ_PATIENT_ASSIGNED)


def shared_patient_ids(db: Session, hcp_id: str, day: date) -> list[str]:
    """Patients on this HCP's care team who currently share with this HCP: provider sharing is
    decided per HCP (Master_Build rule 88). Being on the care team or connected shares nothing
    by itself."""
    consented = select(Consent.patient_id).where(
        Consent.purpose == ConsentPurpose.PROVIDER_SHARING,
        Consent.hcp_id == hcp_id,
        Consent.granted,
        Consent.effective_from <= day,
        or_(Consent.effective_to.is_(None), Consent.effective_to > day),
    )
    return list(
        db.scalars(
            select(PatientHcp.patient_id)
            .join(Patient, Patient.patient_id == PatientHcp.patient_id)
            .where(PatientHcp.hcp_id == hcp_id, PatientHcp.patient_id.in_(consented))
            .order_by(*activity.patient_order())
        )
    )


def _sharing_in_effect(purpose: str, hcp_id: str, day: date):
    return select(Consent.patient_id).where(
        Consent.purpose == purpose,
        Consent.hcp_id == hcp_id,
        Consent.granted,
        Consent.effective_from <= day,
        or_(Consent.effective_to.is_(None), Consent.effective_to > day),
    )


def readings_shared(db: Session, hcp_id: str, patient_id: str, day: date) -> bool:
    """Whether this HCP may read this patient's Health Plan readings today (owner decision
    2026-11-08): the HCP is on the patient's care team and the patient currently grants this
    HCP both medication-progress sharing and readings sharing. A connection, a care-team link
    or progress sharing alone grants nothing; a withdrawal ends access the same day. Read on
    every request, never cached."""
    return (
        db.scalar(
            select(PatientHcp.patient_id).where(
                PatientHcp.hcp_id == hcp_id,
                PatientHcp.patient_id == patient_id,
                PatientHcp.patient_id.in_(
                    _sharing_in_effect(ConsentPurpose.PROVIDER_SHARING, hcp_id, day)
                ),
                PatientHcp.patient_id.in_(
                    _sharing_in_effect(ConsentPurpose.PROVIDER_SHARING_READINGS, hcp_id, day)
                ),
            )
        )
        is not None
    )
