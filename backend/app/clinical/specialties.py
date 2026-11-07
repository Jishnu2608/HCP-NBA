"""The administrator-managed specialty catalogue and HCP practice locations (F1, F5).

Specialties: an administrator (`specialty:manage`) adds a specialty, edits its label or
description, and deactivates or reactivates it. Codes are stable and never deleted: an HCP,
content or request that names a deactivated specialty keeps its label; only active specialties
can be chosen from now on. Every change is audited.

Practice location: the HCP records where they practise and, if they offer it, the countries
they serve remotely (`confirmed`); an administrator may mark a recorded location checked
(`verified`). Routing (`care.country_match`) never treats a missing country as a match.
"""

import re

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import audit
from app.auth.errors import AuthError
from app.clinical import vocabulary
from app.core import jurisdiction
from app.models import Content, Hcp, HcpSpecialty, Specialty, SpecialtyChangeRequest, User
from app.models.tables import utcnow

CODE = re.compile(r"^[A-Za-z][A-Za-z ()/&,.-]{1,63}$")


def catalogue(db: Session) -> list[dict]:
    """Every specialty, active first, with how many HCPs and content items name it."""
    vocabulary.load_specialties(db, force=True)
    hcps = dict(
        db.execute(
            select(HcpSpecialty.specialty, func.count()).group_by(HcpSpecialty.specialty)
        ).all()
    )
    content = dict(
        db.execute(
            select(Content.specialty, func.count())
            .where(Content.specialty.is_not(None))
            .group_by(Content.specialty)
        ).all()
    )
    rows = db.scalars(select(Specialty).order_by(Specialty.active.desc(), Specialty.label)).all()
    return [
        {
            "code": s.code, "label": s.label, "description": s.description, "active": s.active,
            "hcps": hcps.get(s.code, 0), "content": content.get(s.code, 0),
            "updated_at": s.updated_at or s.created_at,
        }
        for s in rows
    ]  # fmt: skip


def _label(value: str | None) -> str:
    label = " ".join((value or "").split())
    if not 2 <= len(label) <= 128:
        raise AuthError(422, "invalid_field", "Give the specialty a label of 2 to 128 characters.")
    return label


def create(db: Session, admin: User, code: str, label: str, description: str | None) -> Specialty:
    code = " ".join((code or "").split())
    if not CODE.match(code):
        raise AuthError(422, "invalid_field", "Use letters and spaces for the specialty code.")
    if db.get(Specialty, code) is not None:
        raise AuthError(409, "specialty_exists", "This specialty already exists.")
    row = Specialty(
        code=code, label=_label(label), description=(description or "").strip()[:1000] or None,
        created_by_user_id=admin.id,
    )  # fmt: skip
    db.add(row)
    db.flush()
    _audit(db, admin, "specialty_created", row, {"label": row.label})
    vocabulary.load_specialties(db, force=True)
    return row


def update(
    db: Session,
    admin: User,
    code: str,
    *,
    label: str | None = None,
    description: str | None = None,
    active: bool | None = None,
) -> Specialty:
    row = db.get(Specialty, code)
    if row is None:
        raise AuthError(404, "not_found", "Specialty not found.")
    changes: dict = {}
    if label is not None and _label(label) != row.label:
        changes["label"] = [row.label, _label(label)]
        row.label = _label(label)
    if description is not None:
        row.description = description.strip()[:1000] or None
        changes["description"] = True
    if active is not None and active != row.active:
        if not active and len([s for s in vocabulary.active_specialties() if s != code]) == 0:
            raise AuthError(409, "last_specialty", "At least one specialty must stay active.")
        changes["active"] = [row.active, active]
        row.active = active
    if changes:
        row.updated_at, row.updated_by_user_id = utcnow(), admin.id
        db.flush()
        action = (
            "specialty_deactivated" if changes.get("active") == [True, False]
            else "specialty_reactivated" if changes.get("active") == [False, True]
            else "specialty_updated"
        )  # fmt: skip
        _audit(db, admin, action, row, changes)
        vocabulary.load_specialties(db, force=True)
    return row


def _audit(db: Session, admin: User, action: str, row: Specialty, detail: dict) -> None:
    audit.record(
        db, action, "specialty", row.code[:32], actor=admin.username, actor_role=admin.role,
        actor_user_id=admin.id, detail={"code": row.code, **detail},
    )  # fmt: skip


def pending_for_specialty(db: Session, code: str) -> int:
    return sum(
        code in (r.requested or [])
        for r in db.scalars(
            select(SpecialtyChangeRequest).where(SpecialtyChangeRequest.status == "pending")
        )
    )


# --- Practice location ---------------------------------------------------------------------


def set_location(
    db: Session,
    actor: User,
    hcp: Hcp,
    *,
    organization: str | None,
    city: str | None,
    country: str,
    region: str | None,
    remote_care: bool,
    remote_countries: list[str],
) -> Hcp:
    """The HCP's own practice location and remote-care countries (status `confirmed`)."""
    country, region = jurisdiction.validate(country, region)
    remote = []
    for c in dict.fromkeys(x.strip().upper() for x in remote_countries or [] if x.strip()):
        if c not in jurisdiction.COUNTRIES:
            raise AuthError(422, "invalid_country", "Choose remote-care countries from the list.")
        if c != country:
            remote.append(c)
    if remote_care and not remote:
        raise AuthError(422, "invalid_field", "Name at least one country you serve remotely.")
    hcp.organization = " ".join((organization or "").split())[:128] or None
    hcp.city = " ".join((city or "").split())[:64] or None
    hcp.country, hcp.state = country, region
    hcp.remote_care, hcp.remote_countries = bool(remote_care), remote if remote_care else None
    hcp.location_status = "confirmed"
    audit.record(
        db, "hcp_location_updated", "hcp", hcp.hcp_id, actor=actor.username,
        actor_role=actor.role, actor_user_id=actor.id,
        detail={"country": country, "region": region, "remote_countries": hcp.remote_countries},
    )  # fmt: skip
    db.flush()
    return hcp


def verify_location(db: Session, admin: User, hcp: Hcp) -> Hcp:
    if hcp.country is None:
        raise AuthError(409, "location_missing", "No practice location is recorded to verify.")
    hcp.location_status = "verified"
    audit.record(
        db, "hcp_location_verified", "hcp", hcp.hcp_id, actor=admin.username,
        actor_role=admin.role, actor_user_id=admin.id, detail={"country": hcp.country},
    )  # fmt: skip
    db.flush()
    return hcp


def location_out(hcp: Hcp) -> dict:
    return {
        "organization": hcp.organization, "city": hcp.city, "country": hcp.country,
        "region": hcp.state, "remote_care": hcp.remote_care,
        "remote_countries": hcp.remote_countries or [],
        "location_status": hcp.location_status or ("missing" if not hcp.country else "confirmed"),
    }  # fmt: skip
