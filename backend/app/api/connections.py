"""Patient-HCP connections: referrals, patients' requests and per-HCP sharing (Master_Build
rule 88). Thin routes over clinical/connections.py, which checks every permission, ownership,
quota and limit on the server."""

from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import Field
from sqlalchemy.orm import Session

from app.api.deps import require_permission
from app.api.schemas import StrictBody
from app.clinical import connections
from app.core.db import get_db
from app.core.permissions import Permission
from app.models import User

router = APIRouter(prefix="/api/connections", tags=["connections"])

patients = require_permission(Permission.SELF_HCP_CONNECT)
hcps = require_permission(Permission.SELF_PATIENT_CONNECTIONS)
participants = require_permission(Permission.SELF_HCP_CONNECT, Permission.SELF_PATIENT_CONNECTIONS)


class RequestBody(StrictBody):
    hcp_id: str = Field(max_length=16)


class AnswerBody(StrictBody):
    response: Literal["accept", "decline"]
    # A code from the list (never free text about the patient); for an HCP's decline.
    reason: str | None = Field(default=None, max_length=32)


class SharingBody(StrictBody):
    granted: bool
    # "progress": medication progress (the default); "readings": Health Plan readings.
    scope: Literal["progress", "readings"] = "progress"


class ReferralBody(StrictBody):
    email: str = Field(max_length=254)


class SettingsBody(StrictBody):
    accepts_patient_requests: bool


# --- Patient --------------------------------------------------------------------------------


@router.get("/directory")
def directory(
    q: str = Query("", max_length=64),
    user: User = Depends(patients),
    db: Session = Depends(get_db),
) -> dict:
    result = connections.directory(db, user, q)
    db.commit()  # the search is counted against the per-minute limit
    return result


@router.get("/mine")
def mine(user: User = Depends(patients), db: Session = Depends(get_db)) -> dict:
    return connections.mine(db, user)


@router.post("/requests", status_code=201)
def request(body: RequestBody, user: User = Depends(patients), db: Session = Depends(get_db)):
    connections.request(db, user, body.hcp_id)
    db.commit()
    return connections.mine(db, user)


@router.post("/{connection_id}/cancel")
def cancel(connection_id: int, user: User = Depends(patients), db: Session = Depends(get_db)):
    connections.cancel(db, user, connection_id)
    db.commit()
    return connections.mine(db, user)


@router.post("/{connection_id}/end")
def end(connection_id: int, user: User = Depends(patients), db: Session = Depends(get_db)):
    connections.end(db, user, connection_id)
    db.commit()
    return connections.mine(db, user)


@router.put("/sharing/{hcp_id}")
def sharing(
    hcp_id: str, body: SharingBody, user: User = Depends(patients), db: Session = Depends(get_db)
) -> dict:
    connections.set_sharing(db, user, hcp_id, body.granted, body.scope)
    db.commit()
    return connections.mine(db, user)


@router.post("/{connection_id}/respond")
def respond(
    connection_id: int,
    body: AnswerBody,
    user: User = Depends(participants),
    db: Session = Depends(get_db),
) -> dict:
    """The patient answers a referral; the HCP answers a patient's request."""
    connections.respond(db, user, connection_id, body.response == "accept", body.reason)
    db.commit()
    if user.hcp_id:
        return connections.for_hcp(db, user)
    return connections.mine(db, user)


# --- HCP ------------------------------------------------------------------------------------


@router.get("/hcp")
def for_hcp(user: User = Depends(hcps), db: Session = Depends(get_db)) -> dict:
    return connections.for_hcp(db, user)


@router.put("/hcp/settings")
def settings(body: SettingsBody, user: User = Depends(hcps), db: Session = Depends(get_db)) -> dict:
    connections.set_accepting(db, user, body.accepts_patient_requests)
    db.commit()
    return connections.for_hcp(db, user)


@router.post("/referrals", status_code=201)
def refer(body: ReferralBody, user: User = Depends(hcps), db: Session = Depends(get_db)) -> dict:
    """The same answer whether or not the email already has an account."""
    _, dev_link = connections.refer(db, user, body.email)
    db.commit()
    return connections.for_hcp(db, user) | {"dev_link": dev_link}


@router.post("/referrals/{connection_id}/revoke")
def revoke_referral(
    connection_id: int, user: User = Depends(hcps), db: Session = Depends(get_db)
) -> dict:
    connections.revoke_referral(db, user, connection_id)
    db.commit()
    return connections.for_hcp(db, user)


@router.post("/referrals/{connection_id}/reissue")
def reissue_referral(
    connection_id: int, user: User = Depends(hcps), db: Session = Depends(get_db)
) -> dict:
    _, dev_link = connections.reissue_referral(db, user, connection_id)
    db.commit()
    return connections.for_hcp(db, user) | {"dev_link": dev_link}
