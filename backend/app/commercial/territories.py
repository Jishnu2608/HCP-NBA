"""Territories and cross-territory engagement (BIZ-11, owner decisions 2026-10-31).

Three separate things, never interchangeable:

1. Ownership: who an HCP's representative is (`rep_hcp`). Nothing here changes it.
2. Territory authorisation: an administrator (`territory:authorise`) may let one
   representative from outside the HCP's territory engage that HCP for a limited time
   (default 90 days). The request comes from the HCP (naming a territory) or from the
   representative (finding the HCP by NPI, with a reason). An authorised representative may
   open the HCP 360, propose approved content and book meetings for that HCP, and sees only
   their own proposals and meetings.
3. Jurisdiction clearance: whether a given product and piece of content may reach that HCP.
   Authorisation grants none of it: every content, product, jurisdiction, channel, contact
   preference and frequency gate still decides.

Every request, decision and notice is audited; the HCP's assigned representatives are told of
an authorisation and stay the owners.
"""

from datetime import timedelta

from fastapi import HTTPException, status
from sqlalchemy import Select, and_, select
from sqlalchemy.orm import Session

from app import audit
from app.core import jurisdiction
from app.core.permissions import Permission, can
from app.models import CrossTerritoryRequest, Hcp, RepHcp, RepTerritory, Territory, User
from app.models.enums import AccountStatus, Role
from app.models.tables import utcnow

DEFAULT_DAYS, MAX_DAYS = 90, 365
REASON_MIN = 10


def _error(code: str, message: str, http: int = status.HTTP_422_UNPROCESSABLE_CONTENT):
    return HTTPException(http, {"code": code, "message": message})


# --- Places -------------------------------------------------------------------------------------


def territory_label(t: Territory) -> str:
    return t.name or jurisdiction.label(t.country, t.region) or t.territory_id


def hcp_territory(db: Session, hcp: Hcp) -> Territory | None:
    country, region = jurisdiction.place_of(hcp)
    code = jurisdiction.jurisdiction_code(country, region)
    return db.get(Territory, code) if code else None


def rep_territories(db: Session, rep_id: int) -> list[Territory]:
    return list(
        db.scalars(
            select(Territory)
            .join(RepTerritory, RepTerritory.territory_id == Territory.territory_id)
            .where(RepTerritory.rep_user_id == rep_id)
            .order_by(Territory.territory_id)
        )
    )


def territories(db: Session) -> list[dict]:
    reps = db.execute(
        select(RepTerritory.territory_id, User.id, User.display_name).join(
            User, User.id == RepTerritory.rep_user_id
        )
    ).all()
    out = []
    for t in db.scalars(select(Territory).order_by(Territory.territory_id)):
        out.append(
            {
                "territory_id": t.territory_id,
                "label": territory_label(t),
                "country": t.country,
                "region": t.region,
                "reps": [{"id": i, "name": n} for tid, i, n in reps if tid == t.territory_id],
            }
        )
    return out


def create_territory(db: Session, user: User, place: str, name: str | None) -> Territory:
    parsed = jurisdiction.parse_jurisdiction(place)
    if parsed is None:
        raise _error("invalid_field", "Choose a country or a region.")
    code = jurisdiction.jurisdiction_code(*parsed)
    if db.get(Territory, code) is not None:
        raise _error("duplicate", "This territory exists.", 409)
    t = Territory(territory_id=code, country=parsed[0], region=parsed[1], name=(name or None))
    db.add(t)
    db.flush()
    audit.record(
        db, "territory_created", "territory", code, actor=user.username, actor_role=user.role
    )
    return t


def set_rep(db: Session, user: User, t: Territory, rep_id: int, covers: bool) -> None:
    rep = db.get(User, rep_id)
    if rep is None or not can(rep, Permission.HCP_READ_ASSIGNED):
        raise _error("invalid_field", "Choose a medical representative.")
    link = db.get(RepTerritory, (rep_id, t.territory_id))
    if covers and link is None:
        db.add(RepTerritory(rep_user_id=rep_id, territory_id=t.territory_id))
    elif not covers and link is not None:
        db.delete(link)
    else:
        return
    db.flush()
    audit.record(
        db, "territory_rep_changed", "territory", t.territory_id, actor=user.username,
        actor_role=user.role, detail={"rep_user_id": rep_id, "covers": covers},
    )  # fmt: skip


# --- Ownership (unchanged by any authorisation) ------------------------------------------------


def assigned_card(db: Session, hcp_id: str) -> list[dict]:
    """The HCP's assigned representatives: name and territory only (never contact details)."""
    hcp = db.get(Hcp, hcp_id)
    home = hcp_territory(db, hcp) if hcp else None
    reps = db.scalars(
        select(User)
        .join(RepHcp, RepHcp.rep_user_id == User.id)
        .where(RepHcp.hcp_id == hcp_id, User.status == AccountStatus.ACTIVE)
        .order_by(User.id)
    ).all()
    out = []
    for r in reps:
        theirs = rep_territories(db, r.id)
        shown = [t for t in theirs if home and t.territory_id == home.territory_id] or theirs
        out.append({"name": r.display_name, "territories": [territory_label(t) for t in shown]})
    return out


def authorised_card(db: Session, hcp_id: str) -> list[dict]:
    """Representatives authorised now to engage this HCP from another territory: name, their
    territory and until when (F-09). Never contact details; they are not the HCP's owners."""
    rows = db.scalars(
        select(CrossTerritoryRequest)
        .where(
            CrossTerritoryRequest.hcp_id == hcp_id,
            CrossTerritoryRequest.status == "approved",
            CrossTerritoryRequest.expires_at > utcnow(),
            CrossTerritoryRequest.rep_user_id.is_not(None),
        )
        .order_by(CrossTerritoryRequest.expires_at)
    ).all()
    out = []
    for req in rows:
        rep = db.get(User, req.rep_user_id)
        if rep is None or rep.status != AccountStatus.ACTIVE:
            continue
        t = db.get(Territory, req.territory_id)
        out.append(
            {
                "name": rep.display_name,
                "territory": territory_label(t) if t else None,
                "expires_at": req.expires_at,
            }
        )
    return out


# --- Authorisations ---------------------------------------------------------------------------


def authorised_hcp_ids(user: User) -> Select:
    """HCPs this representative is authorised to engage outside their territory, now."""
    return select(CrossTerritoryRequest.hcp_id).where(
        CrossTerritoryRequest.rep_user_id == user.id,
        CrossTerritoryRequest.status == "approved",
        CrossTerritoryRequest.expires_at > utcnow(),
    )


def is_authorised(db: Session, user: User, hcp_id: str) -> bool:
    return (
        db.scalar(authorised_hcp_ids(user).where(CrossTerritoryRequest.hcp_id == hcp_id))
        is not None
    )


def is_assigned(db: Session, rep_id: int, hcp_id: str) -> bool:
    return db.get(RepHcp, (rep_id, hcp_id)) is not None


def lookup_by_npi(db: Session, user: User, npi: str) -> dict:
    """What a representative may see of an HCP outside their territory before asking: name,
    specialty and territory, found by NPI only (no browsing)."""
    npi = (npi or "").strip()
    if not (npi.isdigit() and len(npi) == 10):
        # A malformed value is the caller's error (422); a well-formed NPI nobody holds is 404
        # (F-17).
        raise _error("invalid_npi", "An NPI is exactly 10 digits.")
    hcp = db.scalar(select(Hcp).where(Hcp.npi == npi))
    if hcp is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No HCP with this NPI.")
    from app.clinical import vocabulary

    home = hcp_territory(db, hcp)
    return {
        "hcp_id": hcp.hcp_id,
        "name": f"Dr. {hcp.first_name} {hcp.last_name}",
        "specialty": vocabulary.specialty_label(hcp.specialty) if hcp.specialty else None,
        "territory": territory_label(home) if home else None,
        "assigned_to_you": is_assigned(db, user.id, hcp.hcp_id),
        "authorised": is_authorised(db, user, hcp.hcp_id),
    }


def _pending(db: Session, hcp_id: str, rep_id: int | None, requester: int):
    return db.scalar(
        select(CrossTerritoryRequest).where(
            CrossTerritoryRequest.hcp_id == hcp_id,
            CrossTerritoryRequest.status == "pending",
            CrossTerritoryRequest.requested_by_user_id == requester,
            CrossTerritoryRequest.rep_user_id.is_(None)
            if rep_id is None
            else CrossTerritoryRequest.rep_user_id == rep_id,
        )
    )


def _reason(text: str | None) -> str:
    text = (text or "").strip()
    if len(text) < REASON_MIN:
        raise _error("reason_required", "Say why, in at least 10 characters.")
    return text[:1000]


def request_by_rep(
    db: Session, user: User, hcp_id: str, reason: str | None
) -> CrossTerritoryRequest:
    hcp = db.get(Hcp, hcp_id)
    if hcp is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "HCP not found")
    if is_assigned(db, user.id, hcp_id):
        raise _error("already_assigned", "This HCP is already assigned to you.", 409)
    if is_authorised(db, user, hcp_id):
        raise _error("already_authorised", "You are already authorised for this HCP.", 409)
    if _pending(db, hcp_id, user.id, user.id):
        raise _error("pending", "You already asked for this HCP.", 409)
    home = hcp_territory(db, hcp)
    if home is None:
        raise _error("no_territory", "This HCP has no territory yet.", 409)
    req = CrossTerritoryRequest(
        kind="rep", hcp_id=hcp_id, territory_id=home.territory_id,
        requested_by_user_id=user.id, rep_user_id=user.id, reason=_reason(reason),
    )  # fmt: skip
    db.add(req)
    db.flush()
    _audit(db, user, "cross_territory_requested", req)
    return req


def request_by_hcp(
    db: Session, hcp_user: User, territory_id: str, details: str | None
) -> CrossTerritoryRequest:
    t = db.get(Territory, territory_id)
    if t is None:
        raise _error("invalid_field", "Choose a territory.")
    hcp = db.get(Hcp, hcp_user.hcp_id)
    home = hcp_territory(db, hcp) if hcp else None
    if home is not None and home.territory_id == territory_id:
        raise _error("own_territory", "This is your own territory: your representative covers it.")
    if _pending(db, hcp_user.hcp_id, None, hcp_user.id):
        raise _error("pending", "You already have a request waiting.", 409)
    req = CrossTerritoryRequest(
        kind="hcp", hcp_id=hcp_user.hcp_id, territory_id=territory_id,
        requested_by_user_id=hcp_user.id, reason=_reason(details),
    )  # fmt: skip
    db.add(req)
    db.flush()
    _audit(db, hcp_user, "cross_territory_requested", req)
    return req


def decide(
    db: Session,
    admin: User,
    req: CrossTerritoryRequest,
    approve: bool,
    note: str | None,
    rep_user_id: int | None = None,
    days: int | None = None,
) -> CrossTerritoryRequest:
    """An administrator authorises (or refuses) the engagement. This is not a content decision:
    the content and product still need their own clearance for the HCP's place."""
    if not can(admin, Permission.TERRITORY_AUTHORISE):
        raise _error("forbidden", "Your account cannot authorise cross-territory engagement.", 403)
    db.refresh(req, with_for_update=True)
    if req.status != "pending":
        raise _error("not_pending", "This request was already decided.", 409)
    if admin.id in (req.requested_by_user_id, req.rep_user_id):
        raise _error("own_request", "Nobody decides their own request.", 403)
    note = (note or "").strip()[:1000] or None
    if approve:
        if req.kind == "hcp":
            rep = db.get(User, rep_user_id) if rep_user_id else None
            covers = rep is not None and any(
                t.territory_id == req.territory_id for t in rep_territories(db, rep.id)
            )
            if rep is None or rep.role != Role.MEDICAL_REP or not covers:
                raise _error(
                    "invalid_field",
                    "Choose a representative who covers the territory the HCP asked for.",
                )
            if is_assigned(db, rep.id, req.hcp_id):
                raise _error("already_assigned", "That representative already owns this HCP.", 409)
            req.rep_user_id = rep.id
        days = days or DEFAULT_DAYS
        if not 1 <= days <= MAX_DAYS:
            raise _error("invalid_field", f"Authorise for 1 to {MAX_DAYS} days.")
        req.status, req.expires_at = "approved", utcnow() + timedelta(days=days)
    else:
        if not note:
            raise _error("reason_required", "Say why the request is refused.")
        req.status = "rejected"
    req.decided_by_user_id, req.decided_at, req.decision_note = admin.id, utcnow(), note
    _audit(
        db, admin, "cross_territory_approved" if approve else "cross_territory_rejected", req,
        days=days if approve else None,
    )  # fmt: skip
    return req


def _audit(db: Session, user: User, action: str, req: CrossTerritoryRequest, **extra):
    audit.record(
        db, action, "cross_territory_request", req.id, actor=user.username, actor_role=user.role,
        reason=req.decision_note if action != "cross_territory_requested" else req.reason,
        detail={
            "kind": req.kind, "hcp_id": req.hcp_id, "territory": req.territory_id,
            "requested_by": req.requested_by_user_id, "rep_user_id": req.rep_user_id,
            "status": req.status, **{k: v for k, v in extra.items() if v is not None},
        },
    )  # fmt: skip


def request_out(db: Session, req: CrossTerritoryRequest, viewer: User) -> dict:
    hcp = db.get(Hcp, req.hcp_id)
    t = db.get(Territory, req.territory_id)
    names = {
        u.id: u.display_name
        for u in db.scalars(
            select(User).where(
                User.id.in_(
                    {req.requested_by_user_id, req.rep_user_id, req.decided_by_user_id} - {None}
                )
            )
        )
    }
    return {
        "id": req.id,
        "kind": req.kind,
        "hcp_id": req.hcp_id,
        "hcp_name": f"Dr. {hcp.first_name} {hcp.last_name}" if hcp else None,
        "territory": territory_label(t) if t else req.territory_id,
        "territory_id": req.territory_id,
        "requested_by": names.get(req.requested_by_user_id),
        "rep": names.get(req.rep_user_id),
        "reason": req.reason,
        "status": "expired"
        if req.status == "approved" and req.expires_at and req.expires_at <= utcnow()
        else req.status,
        "decided_by": names.get(req.decided_by_user_id),
        "decided_at": req.decided_at,
        "decision_note": req.decision_note,
        "expires_at": req.expires_at,
        "created_at": req.created_at,
        "mine": viewer.id in (req.requested_by_user_id, req.rep_user_id),
    }


# --- Notices to the owners ---------------------------------------------------------------------


def notices(db: Session, rep: User) -> Select:
    """Authorisations granted to other representatives for HCPs this one owns."""
    return (
        select(CrossTerritoryRequest)
        .join(
            RepHcp,
            and_(RepHcp.hcp_id == CrossTerritoryRequest.hcp_id, RepHcp.rep_user_id == rep.id),
        )
        .where(
            CrossTerritoryRequest.status == "approved", CrossTerritoryRequest.rep_user_id != rep.id
        )
        .order_by(CrossTerritoryRequest.decided_at.desc())
    )


def unseen_notices(db: Session, rep: User) -> int:
    return len([r for r in db.scalars(notices(db, rep)) if r.owner_seen_at is None])


def mark_seen(db: Session, rep: User) -> int:
    rows = [r for r in db.scalars(notices(db, rep)) if r.owner_seen_at is None]
    for r in rows:
        r.owner_seen_at = utcnow()
    return len(rows)
