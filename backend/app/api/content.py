"""Content and its MLR lifecycle.

Readers see what their permissions allow: Compliance every submitted version; a representative
or care manager approved, in-date material for their audience, and a representative also
their own proposals in any state. The lifecycle rules live in `app.content.governance`.
"""

from typing import Any, Literal

from fastapi import APIRouter, Depends, File, Form, Query, Response, UploadFile
from pydantic import Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import not_found, require_permission
from app.api.schemas import StrictBody
from app.clinical import vocabulary
from app.content import attachments as files
from app.content import governance as gov
from app.content import products
from app.core import clock, jurisdiction, ratelimit, rbac
from app.core.db import get_db
from app.core.jurisdiction import COUNTRIES
from app.core.permissions import Permission, can
from app.models import (
    Content,
    ContentMessage,
    ContentReview,
    Interaction,
    Nba,
    User,
)
from app.models.enums import MlrStatus, NbaStatus, TargetType
from app.models.tables import utcnow
from app.nba import gates
from app.services import content as content_service
from app.services import serializers as out

router = APIRouter(prefix="/api/content", tags=["content"])

APPROVAL_VALID_DAYS = gov.APPROVAL_VALID_DAYS
# Without the read-all permission, an account only sees material cleared for use,
# for the audience its permission names.
APPROVED_AUDIENCE = content_service.APPROVED_AUDIENCE
readers = require_permission(
    Permission.CONTENT_READ_ALL,
    Permission.CONTENT_PROPOSE,
    Permission.CONTENT_PROPOSE_PATIENT,
    *APPROVED_AUDIENCE,
)
reviewers = require_permission(Permission.CONTENT_APPROVE)
proposers = require_permission(
    Permission.CONTENT_PROPOSE, Permission.CONTENT_PROPOSE_PATIENT, Permission.CONTENT_APPROVE
)


class Claim(StrictBody):
    text: str = Field(default="", max_length=500)
    reference: str = Field(default="", max_length=500)
    # BIZ-06: a stable key, and the ids of this version's files that support the claim.
    key: str | None = Field(default=None, max_length=12)
    evidence: list[int] = Field(default_factory=list, max_length=10)


class ProposalBody(StrictBody):
    # HCP material (representatives) or patient education and care support (care managers).
    audience: Literal["HCP", "PATIENT"] = "HCP"
    title: str = Field(max_length=200)
    body: str = Field(max_length=2000)
    action_type: str
    channels: list[str] = Field(max_length=4)
    measure: str | None = None
    specialty: str | None = None
    claims: list[Claim] = Field(default_factory=list, max_length=10)
    indication: str | None = Field(default=None, max_length=2000)
    safety_info: str | None = Field(default=None, max_length=2000)
    labelling_note: str | None = Field(default=None, max_length=2000)
    product: str | None = Field(default=None, max_length=120)
    jurisdictions: list[str] | None = Field(default=None, max_length=40)
    # BIZ-02: promotional material names a catalogue product; educational names none.
    classification: Literal["promotional", "educational"] = "educational"
    product_id: str | None = Field(default=None, max_length=16)
    # MLR review context (BIZ-06): internal to the author and MLR.
    purpose: str | None = Field(default=None, max_length=2000)
    intended_audience: str | None = Field(default=None, max_length=500)
    estimated_reach: int | None = None
    target_all_specialties: bool = False


class Perspective(StrictBody):
    verdict: Literal["ok", "concern"]
    note: str = Field(default="", max_length=1000)


class ReviewBody(StrictBody):
    decision: Literal[
        "approve",
        "sign_off",
        "confirm_minor",
        "request_changes",
        "reject",
        "withdraw",
        "request_revision",
    ]
    # The discipline a `sign_off` records; its view (verdict OK, optional note) is in the
    # matching perspective field.
    discipline: Literal["medical", "legal", "regulatory"] | None = None
    expected_status: str | None = None
    expected_version: int | None = None
    medical: Perspective | None = None
    legal: Perspective | None = None
    regulatory: Perspective | None = None
    # What the author reads; the comment stays with Compliance.
    feedback: str | None = Field(default=None, max_length=2000)
    comment: str | None = Field(default=None, max_length=2000)
    take_over: bool = False


class ClaimBody(StrictBody):
    take_over: bool = False


class MessageBody(StrictBody):
    body: str = Field(min_length=1, max_length=2000)
    # Reply in the thread an HCP started about a delivery (the delivery's id).
    interaction_id: int | None = None


# --- Reading ------------------------------------------------------------------------------


def _waiting_on(db: Session) -> dict[str, int]:
    """content_id -> number of open recommendations held back by that content."""
    counts: dict[str, int] = {}
    for withheld in db.scalars(
        select(Nba.withheld).where(
            Nba.withheld.is_not(None),
            Nba.status.in_((NbaStatus.READY_FOR_REVIEW, NbaStatus.BLOCKED)),
        )
    ):
        cid = withheld.get("content_id")
        # Only holds the content itself caused (MLR status, approval window, audience,
        # channel, country). A better option held back by the person's consent or the contact
        # limits is not waiting on content (finding 2026-10-31, BIZ-12).
        if cid and any(gates.is_content_failure(f) for f in withheld.get("failures", [])):
            counts[cid] = counts.get(cid, 0) + 1
    today = clock.get_today(db)
    for cid in db.scalars(select(Nba.content_id).where(Nba.status == NbaStatus.BLOCKED)):
        if not out.content_out(db.get(Content, cid), today)["usable"]:
            counts[cid] = counts.get(cid, 0) + 1
    return counts


def _names(db: Session, ids: set[int | None]) -> dict[int, str]:
    ids = {i for i in ids if i}
    if not ids:
        return {}
    return {u.id: u.display_name for u in db.scalars(select(User).where(User.id.in_(ids)))}


_audiences = content_service.audiences
_readable = content_service.readable
_delivered_by = content_service.delivered_by


def summary(db: Session, user: User, c: Content, today, names: dict[int, str]) -> dict:
    row = out.content_out(c, today)
    latest = db.scalar(
        select(ContentReview)
        .where(ContentReview.content_id == c.content_id)
        .order_by(ContentReview.id.desc())
    )
    mine = c.origin == "submitted" and c.author_user_id == user.id
    row.update(
        {
            "lineage_id": c.lineage_id,
            "previous_id": c.previous_id,
            "origin": c.origin,
            "status_label": gov.STATUS_LABEL.get(c.mlr_status, c.mlr_status),
            "author": names.get(c.author_user_id) if c.author_user_id else None,
            "mine": mine,
            "submitted_at": c.submitted_at,
            "decided_at": c.decided_at,
            "jurisdictions": c.jurisdictions,
            "classification": c.classification,
            "product_id": c.product_id,
            "withdrawn_reason": c.withdrawn_reason,
            "review_owner_user_id": c.review_owner_user_id
            if can(user, Permission.CONTENT_APPROVE)
            else None,
            # A later version exists: earlier ones are history, not open work.
            "is_latest": c.version
            == db.scalar(
                select(func.max(Content.version)).where(Content.lineage_id == c.lineage_id)
            ),
            "delivered_by_you": can(user, Permission.CONTENT_PROPOSE)
            and _delivered_by(db, user, c),
            # New messages (author, MLR, HCP questions and replies) the reader has not opened.
            "unread": db.scalar(
                select(func.count()).select_from(
                    gov.unread(db, user).where(ContentMessage.content_id == c.content_id).subquery()
                )
            ),
            "last_decision": None
            if latest is None
            else {
                "decision": latest.decision,
                "feedback": latest.feedback,
                "ts": latest.ts,
                "new": mine and latest.seen_by_author_at is None,
            },
        }
    )
    return row


@router.get("")
def list_content(
    response: Response,
    limit: int | None = Query(default=None, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(readers),
    db: Session = Depends(get_db),
) -> list[dict]:
    """The readable library, oldest first. `limit` / `offset` page it; the number of readable
    items is in the `X-Total-Count` header either way."""
    today = clock.get_today(db)
    rows = [
        c
        for c in db.scalars(select(Content).order_by(Content.content_id))
        if _readable(db, user, c, today)
    ]
    response.headers["X-Total-Count"] = str(len(rows))
    rows = rows[offset : offset + limit] if limit else rows[offset:]
    names = _names(db, {c.author_user_id for c in rows})
    result = [summary(db, user, c, today, names) for c in rows]
    if can(user, Permission.CONTENT_READ_ALL):
        waiting = _waiting_on(db)
        for r in result:
            r["recommendations_waiting"] = waiting.get(r["content_id"], 0)
    return result


@router.get("/options")
def options(user: User = Depends(readers)) -> dict:
    """Choices for a proposal form."""
    return {
        "action_types": [
            {"code": a, "label": label}
            for a, label in (
                ("share_study", "Study summary"),
                ("hcp_education", "HCP education"),
                ("program_info", "Support-programme information"),
                ("rep_visit", "Visit discussion guide"),
            )
        ],
        "channels": [
            {"code": "email", "label": "Email"},
            {"code": "portal", "label": "Portal message"},
            {"code": "rep_visit", "label": "In-person visit"},
        ],
        # Patient education and care support a care manager may propose (F6).
        "patient_action_types": [
            {"code": a, "label": label}
            for a, label in (
                ("education", "Patient education"),
                ("check_in", "Check-in script"),
                ("refill_nudge", "Refill reminder"),
                ("cost_support", "Cost-support information"),
            )
        ],
        "patient_channels": [
            {"code": "email", "label": "Email"},
            {"code": "sms", "label": "Text message"},
            {"code": "portal", "label": "Portal message"},
            {"code": "phone", "label": "Phone call"},
        ],
        "measures": [
            {"code": "diabetes", "label": "Type 2 diabetes"},
            {"code": "hypertension", "label": "High blood pressure"},
            {"code": "cholesterol", "label": "High cholesterol"},
        ],
        "specialties": vocabulary.specialty_options(),
        "countries": [{"code": c, "name": n} for c, n in COUNTRIES.items() if c != "ZZ"],
        "therapy_areas": list(products.THERAPY_AREAS),
    }


def _get(db: Session, user: User, content_id: str) -> Content:
    return content_service.scoped_content(db, user, content_id)


FIELDS = (
    "title", "body", "claims", "indication", "safety_info", "labelling_note", "jurisdictions",
    "channels", "specialty", "measure", "action_type", "product", "classification", "product_id",
)  # fmt: skip


def _changes(db: Session, c: Content) -> list[dict]:
    if not c.previous_id:
        return []
    prev = db.get(Content, c.previous_id)
    return [
        {"field": f, "before": getattr(prev, f), "after": getattr(c, f)}
        for f in FIELDS
        if prev is not None and getattr(prev, f) != getattr(c, f)
    ]


def _review_out(r: ContentReview, user: User, versions: dict[str, int]) -> dict:
    reviewer = can(user, Permission.CONTENT_APPROVE)
    return {
        "id": r.id,
        "kind": "review",
        "content_id": r.content_id,
        "version": r.content_version or versions.get(r.content_id),
        "decision": r.decision,
        "previous_status": r.previous_status,
        "resulting_status": r.resulting_status,
        "medical": r.medical,
        "legal": r.legal,
        "regulatory": r.regulatory,
        "feedback": r.feedback,
        # Internal reasoning stays with Compliance.
        "comment": r.comment if reviewer else None,
        "reviewer": (
            ("You" if r.reviewer_user_id == user.id else f"Reviewer #{r.reviewer_user_id}")
            if reviewer
            else "MLR reviewer"
        ),
        "ts": r.ts,
    }


def _thread_label(db: Session, user: User, m: ContentMessage, labels: dict) -> str:
    if m.author_user_id == user.id:
        return "You"
    if m.author_role == "hcp":
        if can(user, Permission.CONTENT_APPROVE):
            return labels.get(m.hcp_id, {}).get("label", "HCP")
        author = db.get(User, m.author_user_id) if m.author_user_id else None
        return author.display_name if author else "HCP"
    if m.author_role == "compliance":
        return "MLR reviewer"
    author = db.get(User, m.author_user_id) if m.author_user_id else None
    return author.display_name if author else m.author_role


def _messages(db: Session, user: User, c: Content) -> dict:
    rows = list(
        db.scalars(
            gov.visible_messages(db, user)
            .where(ContentMessage.lineage_id == c.lineage_id)
            .order_by(ContentMessage.id)
        )
    )
    deliveries = list(
        db.scalars(
            select(Interaction).where(
                Interaction.id.in_({m.interaction_id for m in rows if m.interaction_id})
            )
        )
    )
    labels = gov.hcp_labels(db, deliveries)
    general, threads = [], {}
    for m in rows:
        item = {
            "id": m.id,
            "kind": "message",
            "content_id": m.content_id,
            "author": _thread_label(db, user, m, labels),
            "author_role": m.author_role,
            "body": m.body,
            "ts": m.ts,
        }
        if m.hcp_id is None:
            general.append(item)
            continue
        key = m.interaction_id
        if key not in threads:
            who = labels.get(m.hcp_id, {})
            if not can(user, Permission.CONTENT_APPROVE):
                author = db.scalar(select(User).where(User.hcp_id == m.hcp_id))
                who = {**who, "label": author.display_name if author else who.get("label")}
            threads[key] = {"interaction_id": key, "hcp": who, "messages": []}
        threads[key]["messages"].append(item)
    return {"general": general, "hcp_threads": list(threads.values())}


@router.post("/{content_id}/messages/read")
def mark_messages_read(
    content_id: str, user: User = Depends(readers), db: Session = Depends(get_db)
) -> dict:
    """Marks this content's conversation as read for the reader (the page calls it after
    showing the conversation). Opening the content itself changes nothing (F-13)."""
    c = _get(db, user, content_id)  # same scope as opening the content (404 otherwise)
    rows = list(
        db.scalars(gov.visible_messages(db, user).where(ContentMessage.lineage_id == c.lineage_id))
    )
    gov.mark_read(db, user, rows)
    db.commit()
    return {"marked": len(rows)}


@router.get("/{content_id}")
def content_detail(
    content_id: str, user: User = Depends(readers), db: Session = Depends(get_db)
) -> dict:
    c = _get(db, user, content_id)
    today = clock.get_today(db)
    lineage = [v for v in gov.versions(db, c.lineage_id) if _readable(db, user, v, today)]
    names = _names(db, {v.author_user_id for v in lineage})
    reviewer = can(user, Permission.CONTENT_APPROVE)
    author = gov.is_author(user, c)
    involved = reviewer or author
    versions = {v.content_id: v.version for v in lineage}
    reviews = (
        list(
            db.scalars(
                select(ContentReview)
                .where(ContentReview.content_id.in_(list(versions)))
                .order_by(ContentReview.id)
            )
        )
        if involved
        else []
    )
    if author and c.origin == "submitted":
        # The author has now seen every decision on this material.
        for r in reviews:
            if r.seen_by_author_at is None:
                r.seen_by_author_at = utcnow()
    allowed = list(gov.ALLOWED.get(c.mlr_status, ())) if reviewer else []
    if "request_revision" in allowed and c.origin == "library":
        allowed.remove("request_revision")
    if c.mlr_status == MlrStatus.APPROVED and gov.is_expired(c) and "approve" in allowed:
        allowed.remove("approve")
    if "confirm_minor" in allowed and gov.light_review_basis(db, c) is None:
        allowed.remove("confirm_minor")
    # Four-eyes: a reviewer who wrote this version cannot approve it in any form.
    four_eyes = reviewer and gov.wrote(user, c)
    if four_eyes:
        allowed = [d for d in allowed if d not in ("sign_off", "confirm_minor")]
    signoff = _signoff_out(db, user, c) if reviewer and c.mlr_status == "pending" else None
    if signoff is not None and not signoff["can_sign"]:
        allowed = [d for d in allowed if d != "sign_off"]
    open_version = next((v for v in lineage if v.mlr_status in gov.OPEN), None)
    links = files.supports(db, c.content_id)
    result = {
        **summary(db, user, c, today, names),
        "claims": c.claims or [],
        "indication": c.indication,
        "safety_info": c.safety_info,
        "labelling_note": c.labelling_note,
        "jurisdiction_names": [jurisdiction.jurisdiction_label(j) for j in (c.jurisdictions or [])],
        "missing_for_review": gov.missing_for_review(c) + gov.missing_context(c)
        if involved
        else [],
        "revision": {
            "kind": c.revision_kind,
            "changed_fields": c.changed_fields or [],
            "light_review_of": (
                basis.content_id if (basis := gov.light_review_basis(db, c)) else None
            ),
        }
        if involved and c.previous_id
        else None,
        "four_eyes": bool(four_eyes),
        # Medical, legal and regulatory sign-offs of this version so far (rule 78).
        "signoff": signoff,
        "versions": [
            {
                "content_id": v.content_id,
                "version": v.version,
                "status": v.mlr_status,
                "status_label": gov.STATUS_LABEL.get(v.mlr_status, v.mlr_status),
                "submitted_at": v.submitted_at,
                "decided_at": v.decided_at,
                "effective_date": v.effective_date,
                "expiry_date": v.expiry_date,
            }
            for v in lineage
        ],
        "changes": _changes(db, c) if involved else [],
        "reviews": [_review_out(r, user, versions) for r in reviews],
        "conversation": _messages(db, user, c),
        "actions": {
            "edit": author and c.mlr_status == MlrStatus.DRAFT,
            "submit": author and c.mlr_status == MlrStatus.DRAFT,
            "revise": author
            and c.mlr_status in gov.REVISABLE
            and open_version is None
            and c.version == max(versions.values()),
            "open_version": open_version.content_id if open_version else None,
            "decide": allowed,
            "claim": reviewer and c.mlr_status == MlrStatus.PENDING,
            "message": involved,
        },
        "deliveries": gov.deliveries(db, c.lineage_id) if reviewer else None,
        # The version's files, and for reviewers the set the approval covered (BIZ-02).
        "attachments": [
            files.attachment_out(a, links.get(a.id))
            for a in files.of(db, c.content_id)
            # Evidence is internal: the author and MLR only (BIZ-06).
            if a.kind == "material" or involved
        ],
        # The review context, for the author and MLR only; never in an HCP view (BIZ-06).
        "context": _context(db, c, reviewer) if involved else None,
        "approved_attachments": files.approved_set(db, c) if reviewer else None,
        "attachment_limits": {"max_bytes": files.MAX_BYTES, "max_files": files.MAX_PER_VERSION},
        # The hospital's clearances of patient content, per place (BIZ-11).
        "care_clearances": [_clearance(x) for x in c.care_clearances]
        if c.audience == TargetType.PATIENT
        else None,
        "jurisdiction_labels": [jurisdiction.jurisdiction_label(j) for j in c.jurisdictions or []],
        # F6: the validity MLR set on this version, and what the approval applied.
        "approval_valid_days": c.approval_valid_days,
        "approval_policy": c.approval_policy,
    }
    if reviewer:
        result["recommendations_waiting"] = _waiting_on(db).get(c.content_id, 0)
    db.commit()
    return result


# --- Author actions -----------------------------------------------------------------------


def _authored(db: Session, user: User, content_id: str) -> Content:
    c = db.get(Content, content_id)
    if c is None or not gov.is_author(user, c):
        raise not_found("Content not found")
    return c


def _done(db: Session, user: User, c: Content) -> dict:
    db.commit()
    return content_detail(c.content_id, user, db)


@router.post("", status_code=201)
def propose(
    body: ProposalBody,
    user: User = Depends(
        require_permission(Permission.CONTENT_PROPOSE, Permission.CONTENT_PROPOSE_PATIENT)
    ),
    db: Session = Depends(get_db),
) -> dict:
    ratelimit.consume(db, "content_create", str(user.id))
    return _done(db, user, gov.create_draft(db, user, body.model_dump()))


class ValidityBody(StrictBody):
    days: int | None = None


@router.put("/{content_id}/approval-validity")
def set_validity(
    content_id: str,
    body: ValidityBody,
    user: User = Depends(reviewers),
    db: Session = Depends(get_db),
) -> dict:
    """MLR sets how long this version's approval lasts, before deciding (F6)."""
    c = db.get(Content, content_id)
    if c is None:
        raise not_found("Content not found")
    gov.set_approval_validity(db, user, c, body.days)
    return _done(db, user, c)


@router.patch("/{content_id}")
def update(
    content_id: str,
    body: ProposalBody,
    user: User = Depends(proposers),
    db: Session = Depends(get_db),
) -> dict:
    c = _authored(db, user, content_id)
    return _done(db, user, gov.update_draft(db, user, c, body.model_dump()))


@router.post("/{content_id}/submit")
def submit(content_id: str, user: User = Depends(proposers), db: Session = Depends(get_db)) -> dict:
    return _done(db, user, gov.submit(db, user, _authored(db, user, content_id)))


@router.post("/{content_id}/revise", status_code=201)
def revise(content_id: str, user: User = Depends(proposers), db: Session = Depends(get_db)) -> dict:
    return _done(db, user, gov.revise(db, user, _authored(db, user, content_id)))


# --- MLR ----------------------------------------------------------------------------------


def _reviewable(db: Session, content_id: str) -> Content:
    c = db.get(Content, content_id)
    if c is None or (c.mlr_status == MlrStatus.DRAFT and c.origin == "submitted"):
        raise not_found("Content not found")
    return c


@router.post("/{content_id}/claim-review")
def claim_review(
    content_id: str,
    body: ClaimBody,
    user: User = Depends(reviewers),
    db: Session = Depends(get_db),
) -> dict:
    c = _reviewable(db, content_id)
    gov.claim_review(db, user, c, take_over=body.take_over)
    return _done(db, user, c)


def _signoff_out(db: Session, user: User, c: Content) -> dict:
    """The sign-off state of a pending version for a reviewer: who signed which discipline,
    the disciplines this reviewer is qualified for, and which they may sign now."""
    from app.content import qualifications

    signed = gov.open_signoffs(db, c)
    names = _names(db, {s.reviewer_user_id for s in signed})
    mine = qualifications.disciplines_of(db, user.id)
    done = {s.discipline for s in signed}
    single = gov.single_reviewer()
    signed_one = not single and any(s.reviewer_user_id == user.id for s in signed)
    can_sign = [] if gov.wrote(user, c) or signed_one else [d for d in mine if d not in done]
    return {
        "signed": [
            {
                "discipline": s.discipline,
                "reviewer_user_id": s.reviewer_user_id,
                "reviewer_name": names.get(s.reviewer_user_id),
                "signed_at": s.signed_at,
                "note": s.note,
            }
            for s in signed
        ],
        "mine": mine,
        "can_sign": can_sign,
        "single_reviewer": single,
    }


@router.post("/{content_id}/review")
def review_content(
    content_id: str,
    body: ReviewBody,
    user: User = Depends(reviewers),
    db: Session = Depends(get_db),
) -> dict:
    """MLR decision. Requires the content-approval permission, which only Compliance holds."""
    c = _reviewable(db, content_id)
    data: dict[str, Any] = body.model_dump()
    gov.decide(db, user, c, **data)
    return _done(db, user, c)


# --- Conversation -------------------------------------------------------------------------


@router.post("/{content_id}/messages", status_code=201)
def post_message(
    content_id: str,
    body: MessageBody,
    user: User = Depends(proposers),
    db: Session = Depends(get_db),
) -> dict:
    c = db.get(Content, content_id)
    if c is None:
        raise not_found("Content not found")
    reviewer = can(user, Permission.CONTENT_APPROVE)
    if body.interaction_id is None:
        if not (reviewer or gov.is_author(user, c)):
            raise not_found("Content not found")
        gov.post_message(db, user, c, body.body)
        return _done(db, user, c)
    # A reply in an HCP's thread about a delivery of this material.
    delivery = db.get(Interaction, body.interaction_id)
    started = db.scalar(
        select(ContentMessage).where(
            ContentMessage.interaction_id == body.interaction_id,
            ContentMessage.lineage_id == c.lineage_id,
        )
    )
    if (
        delivery is None
        or started is None
        or delivery.target_type != TargetType.HCP
        or not (reviewer or delivery.target_id in set(db.scalars(rbac.assigned_hcp_ids(user))))
    ):
        raise not_found("Conversation not found")
    gov.post_message(db, user, c, body.body, hcp_id=delivery.target_id, interaction_id=delivery.id)
    db.commit()
    if not _readable(db, user, c, clock.get_today(db)):
        return {"posted": True}
    return content_detail(c.content_id, user, db)


# --- Review context (BIZ-06) --------------------------------------------------------------


def _context(db: Session, c: Content, reviewer: bool) -> dict:
    """Purpose, audience, target specialty and estimated reach; for reviewers also how many HCPs
    the material could reach now (specialty and countries), as a check on the estimate."""
    out = {
        "purpose": c.purpose,
        "intended_audience": c.intended_audience,
        "target_specialty": c.specialty,
        "target_specialty_label": vocabulary.specialty_label(c.specialty) if c.specialty else None,
        "target_all_specialties": c.target_all_specialties,
        "estimated_reach": c.estimated_reach,
        "eligible_hcps_now": None,
    }
    if reviewer and c.audience == TargetType.HCP:
        out["eligible_hcps_now"] = eligible_hcp_count(db, c)
    return out


def eligible_hcp_count(db: Session, c: Content) -> int:
    """HCPs this material could reach now by who and where they are: the target specialty, and
    the same place rule as delivery (cleared places with default deny, regions, and the
    product's approval there for promotional material). Channel, consent and contact limits
    are per send and not counted (F-22)."""
    from app.models import Hcp, HcpSpecialty

    if not c.jurisdictions:
        return 0
    query = select(Hcp)
    if c.specialty:
        # A subquery, not DISTINCT over the row: PostgreSQL cannot compare JSON columns.
        query = query.where(
            Hcp.hcp_id.in_(select(HcpSpecialty.hcp_id).where(HcpSpecialty.specialty == c.specialty))
        )
    hcps = db.scalars(query).all()
    return sum(1 for h in hcps if not gates.place_failures(c, *jurisdiction.place_of(h)))


# --- Attachments (BIZ-02) -----------------------------------------------------------------


def _file_response(a, data: bytes) -> Response:
    """A download, never rendered in the browser: the type is the one recognised at upload."""
    safe = "".join(ch for ch in a.file_name if ch.isalnum() or ch in "._- ") or "file"
    return Response(
        data,
        media_type=a.media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{safe}"',
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox",
            "Cache-Control": "no-store",
        },
    )


def _attachment(db: Session, c: Content, attachment_id: int):
    from app.models import ContentAttachment

    a = db.get(ContentAttachment, attachment_id)
    if a is None or a.content_id != c.content_id:
        raise not_found("File not found")
    return a


@router.post("/{content_id}/attachments", status_code=201)
async def upload_attachment(
    content_id: str,
    file: UploadFile = File(...),  # noqa: B008 (FastAPI form field)
    kind: Literal["material", "evidence"] = Form("material"),
    user: User = Depends(proposers),
    db: Session = Depends(get_db),
) -> dict:
    """Adds a PDF or PowerPoint file to a draft version (its author only): material HCPs may
    open once approved, or evidence supporting claims (internal to the author and MLR)."""
    data = await file.read(files.MAX_BYTES + 1)
    c = _authored(db, user, content_id)
    files.add(db, user, c, file.filename or "", data, kind)
    return _done(db, user, c)


@router.delete("/{content_id}/attachments/{attachment_id}")
def remove_attachment(
    content_id: str,
    attachment_id: int,
    user: User = Depends(proposers),
    db: Session = Depends(get_db),
) -> dict:
    c = _authored(db, user, content_id)
    files.remove(db, user, c, _attachment(db, c, attachment_id))
    return _done(db, user, c)


@router.get("/{content_id}/attachments/{attachment_id}")
def download_attachment(
    content_id: str,
    attachment_id: int,
    user: User = Depends(readers),
    db: Session = Depends(get_db),
) -> Response:
    """A file of content the reader may open (same scope as the content itself), checked
    against its checksum and, when approved, against the approved set."""
    c = _get(db, user, content_id)
    a = _attachment(db, c, attachment_id)
    if a.kind == "evidence" and not (
        can(user, Permission.CONTENT_APPROVE) or gov.is_author(user, c)
    ):
        raise not_found("File not found")  # evidence: the author and MLR only (BIZ-06)
    return _file_response(a, files.read(db, c, a, user))


# --- Care clearance (BIZ-11) ---------------------------------------------------------------


def _clearance(x) -> dict:
    from app.content import care_clearance

    return care_clearance.clearance_out(x)


class ClearanceBody(StrictBody):
    place: str = Field(max_length=16)
    authority: str = Field(max_length=200)
    reference: str = Field(max_length=200)


class RevokeBody(StrictBody):
    reason: str = Field(max_length=500)


clearers = require_permission(Permission.CARE_CLEARANCE_RECORD)


@router.post("/{content_id}/care-clearance", status_code=201)
def record_care_clearance(
    content_id: str,
    body: ClearanceBody,
    user: User = Depends(clearers),
    db: Session = Depends(get_db),
) -> dict:
    """The hospital's clinical, legal and governance clearance of patient content for a place,
    recorded on the hospital's behalf. Separate from MLR approval."""
    from app.content import care_clearance

    c = db.get(Content, content_id)
    if c is None:
        raise not_found("Content not found")
    care_clearance.record(db, user, c, body.place, body.authority, body.reference)
    return _done(db, user, c)


@router.post("/{content_id}/care-clearance/{clearance_id}/revoke")
def revoke_care_clearance(
    content_id: str,
    clearance_id: int,
    body: RevokeBody,
    user: User = Depends(clearers),
    db: Session = Depends(get_db),
) -> dict:
    from app.content import care_clearance
    from app.models import CareClearance

    c = db.get(Content, content_id)
    row = db.get(CareClearance, clearance_id)
    if c is None or row is None or row.content_id != content_id:
        raise not_found("Clearance not found")
    care_clearance.revoke(db, user, c, row, body.reason)
    return _done(db, user, c)
