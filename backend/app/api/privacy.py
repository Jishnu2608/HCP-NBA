"""Legal documents (public), the signed-in person's privacy controls, and the privacy
request queue for those who handle it.

Every action here is on the caller's own account, except the queue, which needs
`privacy:manage`. Nothing a person submits is carried out automatically except the copy of
their own data.
"""

from typing import Literal

from fastapi import APIRouter, Depends, Query
from fastapi.encoders import jsonable_encoder
from pydantic import Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import require_permission
from app.api.schemas import StrictBody
from app.auth.errors import AuthError
from app.core import jurisdiction, ratelimit
from app.core.db import get_db
from app.core.permissions import Permission
from app.core.responses import UtcJSONResponse as JSONResponse
from app.legal import consents, export, registry, requests
from app.models import PrivacyRequest, User

legal = APIRouter(prefix="/api/legal", tags=["legal"])
router = APIRouter(prefix="/api/privacy", tags=["privacy"])
admin = APIRouter(prefix="/api/admin/privacy-requests", tags=["privacy"])

self_service = require_permission(Permission.PRIVACY_SELF)
handler = require_permission(Permission.PRIVACY_MANAGE)
# Submitting one's own request: every role except the administrator, who handles them.
requester = require_permission(Permission.PRIVACY_REQUEST)


# --- Public ----------------------------------------------------------------------------------


@legal.get("/documents")
def documents() -> list[dict]:
    return registry.summary()


@legal.get("/jurisdictions")
def jurisdictions() -> dict:
    return jurisdiction.options()


@legal.get("/documents/{kind}")
def document(kind: str, version: str | None = Query(None, max_length=16)) -> dict:
    """The current version, or the exact version someone accepted."""
    return registry.load(kind, version)


# --- Own account -------------------------------------------------------------------------------


class AcceptBody(StrictBody):
    kinds: list[Literal["terms", "privacy_ack", "health_data"]] = Field(min_length=1, max_length=3)


class WithdrawBody(StrictBody):
    kind: Literal["health_data"]


class RequestBody(StrictBody):
    type: Literal[
        "access", "rectification", "erasure", "restriction", "portability", "objection",
        "consent_withdrawal", "other",
    ]  # fmt: skip
    details: str | None = Field(default=None, max_length=2000)
    # A correction of name or date of birth (F8): {"first_name": ..., "birth_date": "YYYY-MM-DD"}.
    changes: dict[str, str] | None = Field(default=None, max_length=3)


@router.get("/status")
def status(user: User = Depends(self_service), db: Session = Depends(get_db)) -> dict:
    return {
        **consents.status(db, user),
        "documents": registry.summary(),
        "jurisdiction": jurisdiction.code(user.country, user.region),
        "request_types": requests.TYPES,
    }


@router.post("/accept")
def accept(
    body: AcceptBody, user: User = Depends(self_service), db: Session = Depends(get_db)
) -> dict:
    """Accept the current version of the listed documents / consents (the re-acceptance
    screen and Data & privacy)."""
    source = "reacceptance" if consents.pending(db, user) else "settings"
    left = consents.accept(db, user, list(body.kinds), source)
    db.commit()
    return {"pending": left}


@router.post("/withdraw")
def withdraw(
    body: WithdrawBody, user: User = Depends(self_service), db: Session = Depends(get_db)
) -> dict:
    consents.withdraw(db, user, body.kind)
    db.commit()
    return consents.status(db, user)


@router.get("/history")
def history(user: User = Depends(self_service), db: Session = Depends(get_db)) -> list[dict]:
    return consents.history(db, user)


@router.get("/requests")
def my_requests(user: User = Depends(self_service), db: Session = Depends(get_db)) -> list:
    return requests.own(db, user)


@router.post("/requests", status_code=201)
def submit_request(
    body: RequestBody, user: User = Depends(requester), db: Session = Depends(get_db)
) -> dict:
    ratelimit.consume(db, "privacy_request", str(user.id))
    row = requests.create_request(db, user, body.type, body.details, body.changes)
    db.commit()
    return requests.out(row)


@router.get("/export")
def download_export(user: User = Depends(self_service), db: Session = Depends(get_db)):
    data = export.build(db, user)
    db.commit()
    return JSONResponse(
        jsonable_encoder(data),
        headers={"Content-Disposition": 'attachment; filename="my-data.json"'},
    )


# --- Handling requests ---------------------------------------------------------------------------


# Requests shown per page in the administrator's queue.
QUEUE_PAGE = 50


class UpdateBody(StrictBody):
    status: Literal["in_review", "info_required", "approved", "rejected", "completed", "closed"]
    resolution: str | None = Field(default=None, max_length=2000)


@admin.get("")
def queue(
    status: Literal[
        "open",
        "submitted",
        "in_review",
        "info_required",
        "approved",
        "completed",
        "rejected",
        "closed",
    ]
    | None = None,
    limit: int = Query(default=QUEUE_PAGE, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _: User = Depends(handler),
    db: Session = Depends(get_db),
) -> dict:
    """One page of the queue, newest first, with counts per status and the total matching."""
    query = select(PrivacyRequest).order_by(PrivacyRequest.id.desc())
    if status == "open":
        query = query.where(PrivacyRequest.status.in_(requests.OPEN))
    elif status:
        query = query.where(PrivacyRequest.status == status)
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    rows = db.scalars(query.limit(limit).offset(offset)).all()
    items = [
        requests.out(r, with_requester=db.get(User, r.user_id) if r.user_id else None) for r in rows
    ]
    counts = dict(
        db.execute(
            select(PrivacyRequest.status, func.count()).group_by(PrivacyRequest.status)
        ).all()
    )
    return {"items": items, "counts": counts, "total": total, "limit": limit, "offset": offset}


@admin.patch("/{request_id}")
def update_request(
    request_id: int,
    body: UpdateBody,
    user: User = Depends(handler),
    db: Session = Depends(get_db),
) -> dict:
    row = requests.update(db, user, request_id, body.status, body.resolution)
    db.commit()
    return requests.out(row, with_requester=db.get(User, row.user_id) if row.user_id else None)


class IdentityBody(StrictBody):
    method: Literal["id_document", "video_call", "verified_account_and_dob", "in_person"]


class ReasonBody(StrictBody):
    reason: str = Field(min_length=5, max_length=500)


def _detail(db: Session, row) -> dict:
    return requests.out(row, with_requester=db.get(User, row.user_id) if row.user_id else None)


@admin.post("/{request_id}/identity")
def verify_identity(
    request_id: int, body: IdentityBody, user: User = Depends(handler),
    db: Session = Depends(get_db),
) -> dict:  # fmt: skip
    row = requests.verify_identity(db, user, request_id, body.method)
    db.commit()
    return _detail(db, row)


@admin.post("/{request_id}/apply-rectification")
def apply_rectification(
    request_id: int, user: User = Depends(handler), db: Session = Depends(get_db)
) -> dict:
    row = requests.apply_rectification(db, user, request_id)
    db.commit()
    return _detail(db, row)


@admin.post("/{request_id}/apply-restriction")
def apply_restriction(
    request_id: int, body: ReasonBody, user: User = Depends(handler),
    db: Session = Depends(get_db),
) -> dict:  # fmt: skip
    row = requests.apply_restriction(db, user, request_id, body.reason)
    db.commit()
    return _detail(db, row)


@admin.post("/{request_id}/lift-restriction")
def lift_restriction(
    request_id: int, body: ReasonBody, user: User = Depends(handler),
    db: Session = Depends(get_db),
) -> dict:  # fmt: skip
    """Lifts the restriction this request started (only privacy:manage)."""
    from app.legal import restriction

    row = requests._get(db, request_id)
    requester = db.get(User, row.user_id) if row.user_id else None
    if requester is None or not requester.patient_id:
        raise AuthError(409, "no_patient_record", "Restriction applies to a patient record.")
    restriction.lift(db, user, requester.patient_id, body.reason)
    db.commit()
    return _detail(db, row)
