"""HCP 360 and Patient 360 for staff roles. Portal users have their own endpoints in me.py."""

from datetime import timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import Field
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app import audit, unify
from app.api.deps import require_permission
from app.api.schemas import StrictBody
from app.clinical import activity, records
from app.clinical import hcps as hcp_records
from app.core import rbac, search
from app.core.db import get_db
from app.core.permissions import Permission, can
from app.core.pii import PatientViewer
from app.models import (
    AuditLog,
    Hcp,
    HcpSpecialty,
    Patient,
    User,
)
from app.models.enums import Channel, TargetType
from app.models.tables import utcnow
from app.services import common, patients
from app.services import hcps as hcps_service
from app.services import serializers as out
from app.services.schemas import HcpProfile, PatientProfile

OUTREACH_CHANNELS = (Channel.SMS, Channel.EMAIL, Channel.PORTAL, Channel.PHONE)

router = APIRouter(prefix="/api", tags=["profiles"])

patient_staff = require_permission(Permission.PATIENT_READ_ALL, Permission.PATIENT_READ_ASSIGNED)
hcp_staff = require_permission(Permission.HCP_READ_ALL, Permission.HCP_READ_ASSIGNED)


@router.get("/patients")
def list_patients(
    risk: str | None = None,
    q: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    user: User = Depends(patient_staff),
    db: Session = Depends(get_db),
) -> dict:
    viewer = PatientViewer(db, user)
    where = [rbac.patient_filter(user, Patient.patient_id)]
    if risk:
        where.append(Patient.risk_segment == risk)
    if q:
        like = search.contains_pattern(q)
        # A name matches only patients this reader sees unmasked: otherwise a search for a
        # full name returning one masked row would reveal who the record is. Everyone can
        # search by patient id.
        named = viewer.visible_ids()
        where.append(
            or_(
                Patient.patient_id.ilike(like, escape=search.ESCAPE),
                and_(
                    Patient.patient_id.in_(named),
                    or_(
                        Patient.first_name.ilike(like, escape=search.ESCAPE),
                        Patient.last_name.ilike(like, escape=search.ESCAPE),
                    ),
                ),
            )
        )
    total = db.scalar(select(func.count()).select_from(Patient).where(*where))
    by_risk = dict(
        db.execute(
            select(Patient.risk_segment, func.count())
            .where(rbac.patient_filter(user, Patient.patient_id))
            .group_by(Patient.risk_segment)
        ).all()
    )
    rows = db.scalars(
        # Latest activity first (the system-wide order for patient lists), then patient id.
        select(Patient)
        .where(*where)
        .order_by(*activity.patient_order())
        .limit(limit)
        .offset(offset)
    ).all()
    from app.clinical import connections

    new_connections = connections.unseen_by_care_manager(db, user)
    return {
        "total": total,
        "by_risk": by_risk,
        "items": [
            {
                "patient_id": p.patient_id,
                "name": out.patient_name(p, viewer),
                "risk_segment": p.risk_segment,
                "plan_type": p.plan_type,
                "preferred_channel": p.preferred_channel,
                "last_activity_at": p.last_activity_at,
                # A real patient's responsible care manager: an administrator adding them to
                # another panel sees whom they move from before saving.
                "care_managers": [
                    {"id": u.id, "name": u.display_name}
                    for u in records.responsible_care_managers(db, p.patient_id)
                ]
                if records.is_real(p) and can(user, Permission.USER_MANAGE)
                else None,
                **out.patient_brief(p),
                # Care managers only: an HCP joined this patient's care team by a connection
                # they have not seen yet (cleared when they open the patient).
                "new_connection": p.patient_id in new_connections,
            }
            for p in rows
        ],
    }


# A profile re-read by the same account within this window is the same view (the page
# refetching on focus or after an action), not a new access: it is recorded once (admin audit
# ADM-05). A view after the window, or by another account, is recorded again.
VIEW_WINDOW = timedelta(minutes=10)


def _viewed(db: Session, user: User, target_type: str, target_id: str) -> None:
    """Access to a full profile is recorded, as a health-data system must: once per account,
    profile and `VIEW_WINDOW`."""
    entity = target_type.lower()
    recent = db.scalar(
        select(AuditLog.id)
        .where(
            AuditLog.entity_type == entity,
            AuditLog.entity_id == target_id,
            AuditLog.action == "profile_viewed",
            AuditLog.actor == user.username,
            AuditLog.ts >= utcnow() - VIEW_WINDOW,
        )
        .limit(1)
    )
    if recent is not None:
        return
    audit.record(
        db, "profile_viewed", entity, target_id, actor=user.username, actor_role=user.role,
    )  # fmt: skip
    db.commit()


@router.get(
    "/patients/{patient_id}", response_model=PatientProfile, response_model_exclude_unset=True
)
def patient_360(
    patient_id: str, user: User = Depends(patient_staff), db: Session = Depends(get_db)
) -> PatientProfile:
    """Patient 360 (services/patients.py). Reading a full profile is audited."""
    from app.clinical import connections

    profile = patients.patient_profile(db, user, patient_id)
    if connections.mark_seen_by_care_manager(db, user, patient_id):
        db.commit()
    _viewed(db, user, TargetType.PATIENT, patient_id)
    return profile


consent_out = common.consent_out


@router.get("/hcps")
def list_hcps(
    segment: str | None = None,
    q: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    user: User = Depends(hcp_staff),
    db: Session = Depends(get_db),
) -> dict:
    where = [rbac.hcp_filter(user, Hcp.hcp_id)]
    if segment:
        where.append(Hcp.segment == segment)
    if q:
        like = search.contains_pattern(q)
        where.append(
            or_(
                Hcp.hcp_id.ilike(like, escape=search.ESCAPE),
                Hcp.last_name.ilike(like, escape=search.ESCAPE),
                Hcp.hcp_id.in_(
                    select(HcpSpecialty.hcp_id).where(
                        HcpSpecialty.specialty.ilike(like, escape=search.ESCAPE)
                    )
                ),
            )
        )
    total = db.scalar(select(func.count()).select_from(Hcp).where(*where))
    rows = db.scalars(
        select(Hcp)
        .where(*where)
        .order_by(Hcp.value_score.desc().nulls_last(), Hcp.hcp_id)
        .limit(limit)
        .offset(offset)
    ).all()
    return {
        "total": total,
        "items": [
            {
                "hcp_id": h.hcp_id,
                "name": out.hcp_name(h),
                "specialties": hcp_records.specialty_out(db, h.hcp_id),
                "origin": h.origin,
                "organization": h.organization,
                "city": h.city,
                "state": h.state,
                "segment": h.segment,
                "value_score": h.value_score,
                "channel_affinity": h.channel_affinity,
            }
            for h in rows
        ],
    }


@router.get("/hcps/{hcp_id}", response_model=HcpProfile, response_model_exclude_unset=True)
def hcp_360(
    hcp_id: str, user: User = Depends(hcp_staff), db: Session = Depends(get_db)
) -> HcpProfile:
    """HCP 360 (services/hcps.py). Reading a full profile is audited."""
    profile = hcps_service.hcp_profile(db, user, hcp_id)
    _viewed(db, user, TargetType.HCP, hcp_id)
    return profile


# Who may steward each domain: whoever may read every record of it (administrators).
STEWARD = {"hcp": Permission.HCP_READ_ALL, "patient": Permission.PATIENT_READ_ALL}


def _steward(user: User, domain: str) -> None:
    if not can(user, STEWARD[domain]):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Not permitted.")


def _matches(db: Session, domain: str) -> list:
    from app import unify_patients

    return unify.resolve(db)[1] if domain == "hcp" else unify_patients.resolve(db)[1]


@router.get("/unification")
def unification(
    domain: Literal["hcp", "patient"] = "hcp",
    user: User = Depends(require_permission(Permission.HCP_READ_ALL, Permission.PATIENT_READ_ALL)),
    db: Session = Depends(get_db),
) -> dict:
    """How the synthetic upstream records resolved to HCP profiles (or, `domain=patient`, to
    patient records): counts per source and status, and every record that was not merged by
    the rules (held for review, ambiguous, unmatched, or decided by a data steward)."""
    from app import unify_patients

    _steward(user, domain)
    return unify.summary(db) if domain == "hcp" else unify_patients.summary(db)


class MatchDecisionBody(StrictBody):
    domain: Literal["hcp", "patient"]
    source: str = Field(max_length=16)
    source_key: str = Field(max_length=32)
    decision: Literal["accepted", "rejected"]
    target_id: str | None = Field(default=None, max_length=16)


class MatchRecordBody(StrictBody):
    domain: Literal["hcp", "patient"]
    source: str = Field(max_length=16)
    source_key: str = Field(max_length=32)


@router.post("/unification/decisions")
def decide_match(
    body: MatchDecisionBody,
    user: User = Depends(require_permission(Permission.HCP_READ_ALL, Permission.PATIENT_READ_ALL)),
    db: Session = Depends(get_db),
) -> dict:
    """A data steward accepts a held, ambiguous or unmatched record onto one of its candidate
    profiles, or rejects it (2026-11-08). Audited; profiles are never edited."""
    from app import unify_patients

    _steward(user, body.domain)
    unify.decide(
        db, user, body.domain, _matches(db, body.domain), body.source, body.source_key,
        body.decision, body.target_id,
    )  # fmt: skip
    db.commit()
    return unify.summary(db) if body.domain == "hcp" else unify_patients.summary(db)


@router.post("/unification/decisions/reopen")
def reopen_match(
    body: MatchRecordBody,
    user: User = Depends(require_permission(Permission.HCP_READ_ALL, Permission.PATIENT_READ_ALL)),
    db: Session = Depends(get_db),
) -> dict:
    """Removes a steward's decision: the rules' result applies again. Audited."""
    from app import unify_patients

    _steward(user, body.domain)
    unify.reopen(db, user, body.domain, body.source, body.source_key)
    db.commit()
    return unify.summary(db) if body.domain == "hcp" else unify_patients.summary(db)
