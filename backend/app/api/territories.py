"""Territories and cross-territory engagement (commercial/territories.py, BIZ-11)."""

from fastapi import APIRouter, Depends, Query
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import not_found, require_permission
from app.api.schemas import StrictBody
from app.commercial import territories as terr
from app.core.db import get_db
from app.core.permissions import Permission, can
from app.models import CrossTerritoryRequest, Territory, User

router = APIRouter(prefix="/api", tags=["territories"])
reps = require_permission(Permission.HCP_READ_ASSIGNED)
authorisers = require_permission(Permission.TERRITORY_AUTHORISE)
readers = require_permission(Permission.HCP_READ_ASSIGNED, Permission.TERRITORY_AUTHORISE)


class TerritoryBody(StrictBody):
    place: str = Field(max_length=16)
    name: str | None = Field(default=None, max_length=120)


class RepCoverBody(StrictBody):
    rep_user_id: int
    covers: bool


class RepRequestBody(StrictBody):
    hcp_id: str = Field(max_length=16)
    reason: str = Field(max_length=1000)


class DecisionBody(StrictBody):
    approve: bool
    note: str | None = Field(default=None, max_length=1000)
    # HCP-initiated requests: the representative from the requested territory.
    rep_user_id: int | None = None
    days: int | None = None


@router.get("/territories")
def list_territories(_: User = Depends(readers), db: Session = Depends(get_db)) -> list[dict]:
    return terr.territories(db)


@router.post("/territories", status_code=201)
def create_territory(
    body: TerritoryBody, user: User = Depends(authorisers), db: Session = Depends(get_db)
) -> dict:
    t = terr.create_territory(db, user, body.place, body.name)
    db.commit()
    return {"territory_id": t.territory_id, "label": terr.territory_label(t)}


@router.put("/territories/{territory_id}/reps")
def cover_territory(
    territory_id: str,
    body: RepCoverBody,
    user: User = Depends(authorisers),
    db: Session = Depends(get_db),
) -> list[dict]:
    t = db.get(Territory, territory_id)
    if t is None:
        raise not_found("Territory not found")
    terr.set_rep(db, user, t, body.rep_user_id, body.covers)
    db.commit()
    return terr.territories(db)


@router.get("/territory/lookup")
def lookup(
    npi: str = Query(..., max_length=32), user: User = Depends(reps), db: Session = Depends(get_db)
) -> dict:
    """An HCP outside the representative's territory, by NPI only: name, specialty, territory."""
    return terr.lookup_by_npi(db, user, npi)


@router.post("/territory-requests", status_code=201)
def rep_request(
    body: RepRequestBody, user: User = Depends(reps), db: Session = Depends(get_db)
) -> dict:
    req = terr.request_by_rep(db, user, body.hcp_id, body.reason)
    db.commit()
    return terr.request_out(db, req, user)


@router.get("/territory-requests")
def list_requests(
    status_filter: str | None = Query(None, alias="status", max_length=16),
    user: User = Depends(readers),
    db: Session = Depends(get_db),
) -> list[dict]:
    """Every request for an administrator; a representative's own otherwise."""
    query = select(CrossTerritoryRequest).order_by(CrossTerritoryRequest.id.desc())
    if not can(user, Permission.TERRITORY_AUTHORISE):
        query = query.where(
            (CrossTerritoryRequest.requested_by_user_id == user.id)
            | (CrossTerritoryRequest.rep_user_id == user.id)
        )
    if status_filter:
        query = query.where(CrossTerritoryRequest.status == status_filter)
    return [terr.request_out(db, r, user) for r in db.scalars(query.limit(200))]


@router.post("/territory-requests/{request_id}/decision")
def decide(
    request_id: int,
    body: DecisionBody,
    user: User = Depends(authorisers),
    db: Session = Depends(get_db),
) -> dict:
    req = db.get(CrossTerritoryRequest, request_id)
    if req is None:
        raise not_found("Request not found")
    terr.decide(db, user, req, body.approve, body.note, body.rep_user_id, body.days)
    db.commit()
    return terr.request_out(db, req, user)


@router.get("/territory/notices")
def owner_notices(user: User = Depends(reps), db: Session = Depends(get_db)) -> list[dict]:
    """Representatives from other territories authorised for the HCPs this one owns."""
    rows = [terr.request_out(db, r, user) for r in db.scalars(terr.notices(db, user))]
    return rows


@router.post("/territory/notices/seen")
def notices_seen(user: User = Depends(reps), db: Session = Depends(get_db)) -> dict:
    marked = terr.mark_seen(db, user)
    db.commit()
    return {"marked": marked}
