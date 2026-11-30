"""The MLR lifecycle of content, in one place.

A content row is one version. Versions of the same material share `lineage_id`; each new
version names the one it revises in `previous_id`. A representative proposes HCP material
(draft), submits it, and MLR decides: approve, request changes, reject, or later withdraw or
ask for a revision. A decided version never changes: the author opens a new version instead.
Approving a version supersedes the lineage's earlier approved version, and withdrawing or
superseding expires the open recommendations that would have delivered it.

Every transition is validated here and audited with the version, the status before and after
and the account that acted. The API only maps requests onto these functions.

Governance rules (owner decisions 2026-10-31, BIZ-12):

- Four-eyes: an account that wrote a version (opened it, edited it) never approves it, not even
  with a light confirmation. Another reviewer does.
- A new version is compared with the one it revises when it is submitted. Only wording or
  formatting changes in the title or body, small enough to be a correction, are flagged
  "possibly_minor"; anything else (claims, indication, safety, evidence, labelling, audience,
  channels, jurisdiction, product, or larger wording changes) is "material". The flag is a hint:
  MLR decides. A possibly minor version is approved only by MLR's explicit one-click
  confirmation ("confirm_minor"), which keeps the approval end date of the version it revises;
  MLR can instead review it in full. Nothing is ever approved automatically.
- The approved version stays deliverable while its next version is in review, until that one is
  approved (or the approved one expires or is withdrawn).

Review context and evidence (BIZ-06): a submission states its purpose, intended audience,
target specialty (or every specialty, chosen deliberately) and estimated reach; only the author
and MLR see them. Each claim has a stable key and may name the files of the same version that
support it (`evidence`: attachment ids). A new version carries the links over to its copied
files; any change to a claim, its evidence or the context is a material revision.

Classification and products (BIZ-02): every version is promotional or educational. Promotional
material names a catalogue product and is approved only for countries where that product is
approved; educational material names none. Files (content/attachments.py) belong to a version,
change only in a draft, are part of what MLR approves, and a changed file set is always a
material change.
"""

import difflib
import re
from datetime import timedelta
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import Select, and_, func, or_, select
from sqlalchemy.orm import Session

from app import audit
from app.clinical import vocabulary
from app.content import attachments
from app.core import clock, jurisdiction, rbac
from app.core.jurisdiction import COUNTRIES
from app.core.permissions import Permission, can
from app.llm.validator import CONTENT_ID, URL
from app.models import (
    AttachmentBlob,
    CareClearance,
    Content,
    ContentAttachment,
    ContentMessage,
    ContentMessageRead,
    ContentReview,
    ContentSignoff,
    Hcp,
    HcpSpecialty,
    Interaction,
    MessageDraft,
    Nba,
    Product,
    ProductApproval,
    User,
)
from app.models.enums import ActionType, Channel, Measure, MlrStatus, NbaStatus, TargetType
from app.models.tables import utcnow

APPROVAL_VALID_DAYS = 730
# HCP material a representative may propose, with the topic family it belongs to.
HCP_ACTIONS = {
    ActionType.SHARE_STUDY: "outcomes",
    ActionType.HCP_EDUCATION: "adherence",
    ActionType.PROGRAM_INFO: "program",
    ActionType.REP_VISIT: "adherence",
}
HCP_CHANNELS = (Channel.EMAIL, Channel.PORTAL, Channel.REP_VISIT)
# Patient material a care manager may propose: education and care support only, never
# promotional (F6). The hospital still clears it per place before it is used.
PATIENT_ACTIONS = {
    ActionType.EDUCATION: "adherence",
    ActionType.CHECK_IN: "adherence",
    ActionType.REFILL_NUDGE: "adherence",
    ActionType.COST_SUPPORT: "program",
}
PATIENT_CHANNELS = (Channel.EMAIL, Channel.SMS, Channel.PORTAL, Channel.PHONE)
AUDIENCE_PERMISSION = {
    TargetType.HCP: Permission.CONTENT_PROPOSE,
    TargetType.PATIENT: Permission.CONTENT_PROPOSE_PATIENT,
}
PROPOSE_ANY = tuple(AUDIENCE_PERMISSION.values())
PERSPECTIVES = ("medical", "legal", "regulatory")
# A version still being written or waiting for MLR: the lineage holds at most one.
OPEN = (MlrStatus.DRAFT, MlrStatus.PENDING)
REVISABLE = (
    MlrStatus.CHANGES_REQUESTED,
    MlrStatus.APPROVED,
    MlrStatus.REJECTED,
    MlrStatus.WITHDRAWN,
    MlrStatus.SUPERSEDED,
)
OPEN_NBA = (NbaStatus.READY_FOR_REVIEW, NbaStatus.APPROVED)

STATUS_LABEL = {
    MlrStatus.DRAFT: "Draft",
    MlrStatus.PENDING: "Submitted, in MLR review",
    MlrStatus.CHANGES_REQUESTED: "Changes requested",
    MlrStatus.APPROVED: "Approved",
    MlrStatus.REJECTED: "Rejected",
    MlrStatus.WITHDRAWN: "Withdrawn",
    MlrStatus.SUPERSEDED: "Superseded by a newer version",
}
# How a version that can no longer be edited is described to its author.
NOT_EDITABLE = {
    MlrStatus.PENDING: "submitted and waiting for MLR review",
    MlrStatus.CHANGES_REQUESTED: "back with you: MLR requested changes",
    MlrStatus.APPROVED: "approved",
    MlrStatus.REJECTED: "rejected",
    MlrStatus.WITHDRAWN: "withdrawn",
    MlrStatus.SUPERSEDED: "superseded by a newer version",
}
DECISION_STATUS = {
    "approve": MlrStatus.APPROVED,
    "request_changes": MlrStatus.CHANGES_REQUESTED,
    "reject": MlrStatus.REJECTED,
    "withdraw": MlrStatus.WITHDRAWN,
    "request_revision": MlrStatus.APPROVED,  # stays deliverable until a new version is approved
    "confirm_minor": MlrStatus.APPROVED,
    # One discipline's sign-off; the third (medical, legal, regulatory) approves the version.
    "sign_off": MlrStatus.PENDING,
}
DECISION_AUDIT = {
    "approve": "content_approved",
    "request_changes": "content_changes_requested",
    "reject": "content_rejected",
    "withdraw": "content_withdrawn",
    "request_revision": "content_revision_requested",
    "confirm_minor": "content_minor_revision_confirmed",
}
# The fields a version carries forward to the next (and compares with it).
VERSION_FIELDS = (
    "title", "body", "audience", "action_type", "topic", "measure", "specialty", "channels",
    "claims", "indication", "safety_info", "labelling_note", "jurisdictions", "product",
    "classification", "product_id",
    "purpose", "intended_audience", "estimated_reach", "target_all_specialties",
)  # fmt: skip
REACH_MAX = 1_000_000
CLASSIFICATIONS = ("promotional", "educational")
# Only these may change in a possibly minor revision, and only a little.
MINOR_FIELDS = ("title", "body")
# The review context (BIZ-06). Versions approved before it was required have none; a new version
# must state it, and stating it for the first time is not itself a change to the material (F-04).
CONTEXT_FIELDS = ("purpose", "intended_audience", "estimated_reach", "target_all_specialties")
MINOR_MAX_CHANGED_CHARS = 20
MINOR_MIN_SIMILARITY = 0.95
POSSIBLY_MINOR, MATERIAL = "possibly_minor", "material"


def error(code: str, message: str, http: int = status.HTTP_409_CONFLICT, **extra) -> HTTPException:
    """Errors in the application's shape: a code the page can act on and a plain message."""
    return HTTPException(http, {"code": code, "message": message, **extra})


def label(c: Content) -> str:
    return f"{c.content_id} v{c.version}"


def is_expired(c: Content) -> bool:
    return c.expiry_date is not None and c.expiry_date <= clock.today()


def versions(db: Session, lineage_id: str) -> list[Content]:
    return list(
        db.scalars(
            select(Content).where(Content.lineage_id == lineage_id).order_by(Content.version)
        )
    )


def is_author(user: User, c: Content) -> bool:
    """The representative who proposed it; library material is maintained by MLR."""
    if c.origin == "library":
        return can(user, Permission.CONTENT_APPROVE)
    return c.author_user_id == user.id and can(user, AUDIENCE_PERMISSION[c.audience])


def _edited_by(c: Content, user: User) -> None:
    """Records an account that wrote this version (four-eyes)."""
    editors = list(c.editor_user_ids or [])
    if user.id not in editors:
        c.editor_user_ids = [*editors, user.id]


def wrote(user: User, c: Content) -> bool:
    return user.id in (c.editor_user_ids or [])


def _small_text_change(before: str | None, after: str | None) -> bool:
    """A correction, not a rewording: whitespace-only, or a few characters with the same
    numbers (a changed figure is never a typo fix)."""
    before, after = before or "", after or ""
    if " ".join(before.split()) == " ".join(after.split()):
        return True
    if re.findall(r"\d+(?:[.,]\d+)?", before) != re.findall(r"\d+(?:[.,]\d+)?", after):
        return False
    matcher = difflib.SequenceMatcher(None, before, after, autojunk=False)
    changed = sum(
        max(i2 - i1, j2 - j1) for op, i1, i2, j1, j2 in matcher.get_opcodes() if op != "equal"
    )
    return changed <= MINOR_MAX_CHANGED_CHARS and matcher.ratio() >= MINOR_MIN_SIMILARITY


def classify_revision(previous: Content, c: Content) -> tuple[str, list[str]]:
    """How a new version differs from the one it revises. A hint for MLR, never a decision."""

    def value(v: Content, f: str):
        if f == "claims":
            return [(x.get("text"), x.get("reference")) for x in v.claims or []]
        return getattr(v, f)

    changed = [f for f in VERSION_FIELDS if value(previous, f) != value(c, f)]
    # A version approved before review context was required: the context added now is shown to
    # MLR as changed but does not by itself make a typo fix material. Changing context that
    # was already stated still does.
    legacy = not any(getattr(previous, f) for f in CONTEXT_FIELDS)
    deciding = [f for f in changed if not (legacy and f in CONTEXT_FIELDS)]
    minor = all(
        f in MINOR_FIELDS and _small_text_change(getattr(previous, f), getattr(c, f))
        for f in deciding
    )
    return (POSSIBLY_MINOR if minor else MATERIAL), changed


def _promotable(db: Session, c: Content) -> None:
    """Promotional material is approved only with a product approved in every country it is
    for, and only for named countries (approval in one country never implies another)."""
    if c.classification != "promotional":
        return
    from app.content import products

    if not c.product_id:
        raise error("product_required", "Promotional material must name a product.", 422)
    if not c.jurisdictions:
        raise error(
            "jurisdiction_required",
            "Promotional material must name the countries it is for.",
            422,
        )
    missing = [
        j
        for j in c.jurisdictions
        if products.status_in(db, c.product_id, *jurisdiction.parse_jurisdiction(j)) != "approved"
    ]
    if missing:
        raise error(
            "product_not_approved",
            "The product is not approved in "
            + ", ".join(jurisdiction.jurisdiction_label(j) for j in missing)
            + ": remove those places or record the product's approval first.",
            409,
        )


def light_review_basis(db: Session, c: Content) -> Content | None:
    """The approved, in-date version a possibly minor revision may be confirmed against."""
    if c.revision_kind != POSSIBLY_MINOR or not c.previous_id:
        return None
    previous = db.get(Content, c.previous_id)
    if previous is None or previous.mlr_status != MlrStatus.APPROVED or is_expired(previous):
        return None
    return previous


def _audit(db: Session, user: User | None, action: str, c: Content, previous: str | None, **extra):
    reason = extra.pop("reason", None)
    audit.record(
        db,
        action,
        "content",
        c.content_id,
        actor=user.username if user else "system",
        actor_role=user.role if user else "system",
        compliance_ok=c.mlr_status == MlrStatus.APPROVED,
        reason=reason,
        detail={
            "version": c.version,
            "lineage_id": c.lineage_id,
            "previous_status": previous,
            "resulting_status": c.mlr_status,
            **extra,
        },
    )


# --- Proposal fields -----------------------------------------------------------------


def _text(body: dict, key: str, limit: int, *, required: bool = False) -> str | None:
    value = (body.get(key) or "").strip() or None
    if required and not value:
        raise error("invalid_field", f"{key.replace('_', ' ').capitalize()} is required.", 422)
    if value and len(value) > limit:
        raise error("invalid_field", f"{key.replace('_', ' ').capitalize()} is too long.", 422)
    return value


def _governed_text(value: str | None, field: str) -> None:
    """Approved material is delivered as written: no links, no references to other content,
    no placeholders."""
    if not value:
        return
    if URL.search(value):
        raise error("invalid_field", f"{field} cannot contain links.", 422)
    if CONTENT_ID.search(value):
        raise error("invalid_field", f"{field} cannot refer to other content ids.", 422)
    if "{{" in value or "}}" in value:
        raise error("invalid_field", f"{field} cannot contain placeholders.", 422)


def clean_fields(body: dict, audience: str = TargetType.HCP) -> dict:
    """Validated proposal fields: HCP material, or patient education and care support (F6)."""
    patient = audience == TargetType.PATIENT
    actions = PATIENT_ACTIONS if patient else HCP_ACTIONS
    title = _text(body, "title", 200, required=True)
    text = _text(body, "body", 2000, required=True)
    _governed_text(title, "Title")
    _governed_text(text, "The patient-facing wording" if patient else "The HCP-facing wording")
    action = body.get("action_type")
    if action not in actions:
        raise error("invalid_field", "Choose what kind of material this is.", 422)
    channels = list(dict.fromkeys(body.get("channels") or []))
    if patient and (not channels or any(ch not in PATIENT_CHANNELS for ch in channels)):
        raise error(
            "invalid_field", "Choose at least one channel: email, text, portal or phone.", 422
        )
    if not patient and (not channels or any(ch not in HCP_CHANNELS for ch in channels)):
        raise error("invalid_field", "Choose at least one channel: email, portal or visit.", 422)
    if patient and (
        (body.get("classification") or "educational") != "educational"
        or body.get("product_id")
        or (body.get("product") or "").strip()
        or body.get("specialty")
        or body.get("target_all_specialties")
    ):
        raise error(
            "patient_material_not_promotional",
            "Patient material is education or care support: it names no product and no "
            "specialty, and is never promotional.",
            422,
        )
    measure = body.get("measure") or None
    if measure is not None and measure not in set(Measure):
        raise error("invalid_field", "Unknown therapy area.", 422)
    specialty = body.get("specialty") or None
    if specialty is not None and specialty not in vocabulary.active_specialties():
        raise error("invalid_field", "Unknown specialty.", 422)
    claims = []
    for item in body.get("claims") or []:
        claim = (item.get("text") or "").strip()
        reference = (item.get("reference") or "").strip()
        if not claim and not reference:
            continue
        if not claim or len(claim) > 500 or len(reference) > 500:
            raise error("invalid_field", "Each claim needs its text (500 characters at most).", 422)
        _governed_text(claim, "A claim")
        evidence = item.get("evidence") or []
        if not isinstance(evidence, list) or any(not isinstance(i, int) for i in evidence):
            raise error("invalid_field", "Evidence is a list of file ids.", 422)
        claims.append(
            {
                "key": str(item.get("key") or "")[:12] or None,
                "text": claim,
                "reference": reference,
                "evidence": list(dict.fromkeys(evidence)),
            }
        )
    keys = [c["key"] for c in claims if c["key"]]
    taken, n = set(keys), 0
    for c in claims:
        if not c["key"] or keys.count(c["key"]) > 1:
            n += 1
            while f"c{n}" in taken:
                n += 1
            c["key"] = f"c{n}"
            taken.add(c["key"])
    if body.get("target_all_specialties") and specialty:
        raise error("invalid_field", "Choose one specialty or all specialties, not both.", 422)
    reach = body.get("estimated_reach")
    if reach is not None and (
        not isinstance(reach, int) or isinstance(reach, bool) or not 1 <= reach <= REACH_MAX
    ):
        raise error("invalid_field", f"Estimated reach is a number from 1 to {REACH_MAX}.", 422)
    jurisdictions = list(dict.fromkeys(body.get("jurisdictions") or [])) or None
    jurisdictions = [j.strip().upper() for j in jurisdictions or []] or None
    # A country ("US") or a region of one ("IN-MH"), BIZ-11.
    if jurisdictions and any(jurisdiction.parse_jurisdiction(j) is None for j in jurisdictions):
        raise error("invalid_field", "Unknown country in where the material may be used.", 422)
    family = actions[action]
    topic = (
        f"{measure}_{family}"
        if measure
        else ("general_program" if family == "program" else "general_adherence")
    )
    return {
        "title": title,
        "body": text,
        "audience": TargetType.PATIENT if patient else TargetType.HCP,
        "action_type": action,
        "topic": topic,
        "measure": measure,
        "specialty": specialty,
        "channels": channels,
        "claims": claims,
        "product": _text(body, "product", 120),
        "indication": _text(body, "indication", 2000),
        "safety_info": _text(body, "safety_info", 2000),
        "labelling_note": _text(body, "labelling_note", 2000),
        "jurisdictions": jurisdictions,
        **_classification(body, action),
        "purpose": _text(body, "purpose", 2000),
        "intended_audience": _text(body, "intended_audience", 500),
        "estimated_reach": reach,
        "target_all_specialties": bool(body.get("target_all_specialties")),
    }


# Kinds of material that are educational by definition: promotional material is never
# labelled "educational content" in recommendations or the CRM hand-off (F-07).
EDUCATIONAL_ONLY_ACTIONS = frozenset({ActionType.HCP_EDUCATION})


def _classification(body: dict, action: str | None = None) -> dict:
    """Promotional material names a catalogue product; educational material names none."""
    kind = body.get("classification") or "educational"
    if kind not in CLASSIFICATIONS:
        raise error("invalid_field", "Choose promotional or educational.", 422)
    if kind == "promotional" and action in EDUCATIONAL_ONLY_ACTIONS:
        raise error(
            "promotional_as_educational",
            "Promotional material cannot be HCP education. Choose a study summary, a detail aid "
            "for a rep visit or programme information.",
            422,
        )
    product_id = (body.get("product_id") or "").strip() or None
    if kind == "promotional" and not product_id:
        raise error(
            "product_required", "Promotional material must name a product from the catalogue.", 422
        )
    if kind == "educational" and product_id:
        raise error(
            "educational_with_product",
            "Educational material names no product. Material about a product is promotional.",
            422,
        )
    return {"classification": kind, "product_id": product_id}


def _with_catalogue_product(db: Session, fields: dict) -> dict:
    """The named product exists; its catalogue name is shown as the product."""
    from app.models import Product

    if fields.get("product_id"):
        product = db.get(Product, fields["product_id"])
        if product is None:
            raise error("invalid_field", "Unknown product.", 422)
        fields["product"] = product.name
    return fields


def missing_context(c: Content) -> list[str]:
    """The review context a submission states (BIZ-06). Asked at submission; versions
    submitted before it existed are still decided on their facts."""
    missing = []
    if not c.purpose:
        missing.append("the purpose")
    if not c.intended_audience:
        missing.append("the intended audience")
    # Patient material names no specialty (F6).
    if c.audience == TargetType.HCP and not c.specialty and not c.target_all_specialties:
        missing.append("the target specialty (or all specialties)")
    if not c.estimated_reach:
        missing.append("the estimated reach")
    return missing


def _check_evidence(db: Session, c: Content, claims: list | None = None) -> None:
    """Every file a claim names belongs to this version (`claims`: proposed, else current)."""
    own = {a.id for a in attachments.of(db, c.content_id)}
    for claim in (c.claims if claims is None else claims) or []:
        if any(i not in own for i in claim.get("evidence") or []):
            raise error(
                "evidence_not_in_version",
                "A claim names a file that is not part of this version.",
                422,
            )


def claims_signature(db: Session, c: Content) -> list:
    """The claims with their evidence by content (SHA-256), comparable across versions."""
    sha = {a.id: a.sha256 for a in attachments.of(db, c.content_id)}
    return [
        (x.get("text"), x.get("reference"), sorted(sha.get(i, "") for i in x.get("evidence") or []))
        for x in c.claims or []
    ]


def missing_for_review(c: Content) -> list[str]:
    """What a version needs before MLR can review it."""
    missing = []
    claims = c.claims or []
    if not claims:
        missing.append("at least one claim")
    elif any(not (x.get("reference") or "").strip() for x in claims):
        missing.append("a supporting reference for every claim")
    if not c.indication:
        missing.append("the indication")
    if not c.safety_info:
        missing.append("safety and benefit-risk information")
    if c.audience == TargetType.HCP and not c.jurisdictions:
        # Default deny (BIZ-11): material cleared nowhere reaches nobody, so it is neither
        # submitted nor approved without at least one place (F-03).
        missing.append("at least one country or region where it may be used")
    return missing


def _next_id(db: Session) -> str:
    numbers = [
        int(cid[4:])
        for cid in db.scalars(select(Content.content_id))
        if cid.startswith("CNT_") and cid[4:].isdigit()
    ]
    return f"CNT_{max(numbers, default=0) + 1:03d}"


# Proposals an author has in progress (security audit 7): drafts, ones sent back for changes,
# and ones waiting for MLR. At most OPEN_DRAFT_LIMIT per author at a time.
OPEN_DRAFT = (MlrStatus.DRAFT, MlrStatus.CHANGES_REQUESTED, MlrStatus.PENDING)
OPEN_DRAFT_LIMIT = 25


# --- Author transitions --------------------------------------------------------------


def approval_validity(db: Session, c: Content) -> tuple[int, str]:
    """How long an approval of `c` lasts and why (F6): the content's own setting, else its
    product's, else the global default. Recorded on the approval; never recomputed."""
    from app.core.engine_config import get_config
    from app.models import Product

    if c.approval_valid_days:
        return c.approval_valid_days, "content"
    product = db.get(Product, c.product_id) if c.product_id else None
    if product is not None and product.approval_valid_days:
        return product.approval_valid_days, "product"
    return int(get_config(db, "mlr_approval_valid_days")), "default"


def set_approval_validity(db: Session, reviewer: User, c: Content, days: int | None) -> Content:
    """MLR sets this version's approval validity before deciding (F6)."""
    from app.core.engine_config import VALIDITY_MAX, VALIDITY_MIN

    if c.mlr_status not in OPEN:
        raise error("not_editable", "The validity is set before the decision.")
    if days is not None and not VALIDITY_MIN <= days <= VALIDITY_MAX:
        raise error("invalid_field", f"Validity is {VALIDITY_MIN} to {VALIDITY_MAX} days.", 422)
    previous = c.approval_valid_days
    c.approval_valid_days = days
    _audit(db, reviewer, "content_validity_set", c, c.mlr_status, days=days, was=previous)
    return c


def create_draft(db: Session, user: User, body: dict) -> Content:
    audience = body.get("audience") or TargetType.HCP
    if audience not in AUDIENCE_PERMISSION:
        raise error("invalid_field", "Choose who the material is for.", 422)
    if not can(user, AUDIENCE_PERMISSION[audience]):
        raise error(
            "forbidden",
            "Your account cannot propose patient material."
            if audience == TargetType.PATIENT
            else "Your account cannot propose HCP material.",
            403,
        )
    fields = _with_catalogue_product(db, clean_fields(body, audience))
    in_progress = db.scalar(
        select(func.count())
        .select_from(Content)
        .where(Content.author_user_id == user.id, Content.mlr_status.in_(OPEN_DRAFT))
    )
    if in_progress >= OPEN_DRAFT_LIMIT:
        raise error(
            "draft_limit",
            f"You have {in_progress} proposals in progress. Finish, submit or withdraw some "
            "before starting another.",
        )
    cid = _next_id(db)
    c = Content(
        content_id=cid,
        version=1,
        lineage_id=cid,
        origin="submitted",
        author_user_id=user.id,
        mlr_status=MlrStatus.DRAFT,
        editor_user_ids=[user.id],
        **fields,
    )
    db.add(c)
    db.flush()
    _check_evidence(db, c)  # a new draft has no files yet
    _audit(db, user, "content_drafted", c, None)
    return c


def update_draft(db: Session, user: User, c: Content, body: dict) -> Content:
    if not is_author(user, c):
        raise error("forbidden", "Only the author can change this proposal.", 403)
    if c.mlr_status != MlrStatus.DRAFT:
        raise error(
            "not_editable",
            f"{label(c)} is {NOT_EDITABLE.get(c.mlr_status, 'decided')}, so it no longer "
            "changes. Open a new version to change it.",
        )
    fields = _with_catalogue_product(db, clean_fields(body, c.audience))
    if c.origin == "library":
        # Library material keeps its audience and routing; MLR edits its wording and facts.
        fields = {
            k: v
            for k, v in fields.items()
            if k not in ("audience", "action_type", "topic", "measure", "specialty", "channels")
        }
    # Checked before anything changes: a refused update leaves the draft as it was.
    _check_evidence(db, c, fields.get("claims"))
    for key, value in fields.items():
        setattr(c, key, value)
    _edited_by(c, user)
    _audit(db, user, "content_draft_updated", c, c.mlr_status)
    return c


def submit(db: Session, user: User, c: Content) -> Content:
    if not is_author(user, c):
        raise error("forbidden", "Only the author can submit this proposal.", 403)
    if c.mlr_status != MlrStatus.DRAFT:
        raise error("not_a_draft", f"{label(c)} was already submitted.")
    missing = missing_for_review(c) + missing_context(c)
    if missing:
        raise error(
            "incomplete_submission",
            "Before MLR can review it, add " + ", ".join(missing) + ".",
            422,
            missing=missing,
        )
    _check_evidence(db, c)
    previous = c.mlr_status
    c.mlr_status, c.submitted_at, c.review_owner_user_id = MlrStatus.PENDING, utcnow(), None
    _edited_by(c, user)
    revised = db.get(Content, c.previous_id) if c.previous_id else None
    if revised is not None:
        c.revision_kind, c.changed_fields = classify_revision(revised, c)
        # A changed file set is always material (BIZ-02).
        if attachments.signature(db, revised.content_id) != attachments.signature(db, c.content_id):
            c.revision_kind = MATERIAL
            c.changed_fields = [*c.changed_fields, "attachments"]
        # Claims compared with their evidence by content: copied files have new ids (BIZ-06).
        if claims_signature(db, revised) != claims_signature(db, c):
            c.revision_kind = MATERIAL
            if "claims" not in c.changed_fields:
                c.changed_fields = [*c.changed_fields, "claims"]
    _audit(
        db,
        user,
        "content_submitted",
        c,
        previous,
        revision_kind=c.revision_kind,
        changed_fields=c.changed_fields,
    )
    return c


def revise(db: Session, user: User, c: Content) -> Content:
    """Opens the next version of a decided version, as a draft copy the author can change."""
    if not is_author(user, c):
        raise error("forbidden", "Only the author can open a new version.", 403)
    if c.mlr_status not in REVISABLE:
        raise error(
            "not_revisable",
            f"{label(c)} is {STATUS_LABEL[c.mlr_status].lower()}: change it directly or wait "
            "for the MLR decision.",
        )
    lineage = versions(db, c.lineage_id)
    open_version = next((v for v in lineage if v.mlr_status in OPEN), None)
    if open_version is not None:
        raise error(
            "revision_open",
            f"Version {open_version.version} ({open_version.content_id}) is already open.",
            content_id=open_version.content_id,
        )
    if c.version != lineage[-1].version:
        raise error("not_latest", f"Open the new version from the latest, v{lineage[-1].version}.")
    new = Content(
        content_id=_next_id(db),
        version=lineage[-1].version + 1,
        lineage_id=c.lineage_id,
        previous_id=c.content_id,
        origin=c.origin,
        author_user_id=c.author_user_id if c.origin == "submitted" else None,
        mlr_status=MlrStatus.DRAFT,
        editor_user_ids=[user.id],
        **{k: getattr(c, k) for k in VERSION_FIELDS},
    )
    db.add(new)
    db.flush()
    moved = attachments.copy_to(db, c, new, user)
    # Each claim keeps its evidence, now pointing at the new version's copies of the files.
    new.claims = [
        {**x, "evidence": [moved[i] for i in x.get("evidence") or [] if i in moved]}
        for x in c.claims or []
    ] or None
    _audit(db, user, "content_revision_opened", new, None, revises=c.content_id)
    return new


# --- MLR decisions -------------------------------------------------------------------


def claim_review(db: Session, reviewer: User, c: Content, take_over: bool = False) -> Content:
    """The reviewer working on a submission. Another reviewer must take it over explicitly."""
    if c.mlr_status != MlrStatus.PENDING:
        raise error("not_in_review", f"{label(c)} is not waiting for review.")
    owner = c.review_owner_user_id
    if owner == reviewer.id:
        return c
    if owner is not None and not take_over:
        raise error(
            "review_owned",
            f"Reviewer #{owner} is reviewing {label(c)}. Take it over to continue.",
            owner_user_id=owner,
        )
    c.review_owner_user_id = reviewer.id
    _audit(
        db,
        reviewer,
        "content_review_taken_over" if owner else "content_review_started",
        c,
        c.mlr_status,
        previous_owner_user_id=owner,
    )
    return c


def _perspective(raw: Any, name: str) -> dict | None:
    if raw is None:
        return None
    verdict = raw.get("verdict")
    note = (raw.get("note") or "").strip()
    if verdict not in ("ok", "concern"):
        raise error("invalid_field", f"Choose OK or Concern for the {name} review.", 422)
    if len(note) > 1000:
        raise error("invalid_field", f"The {name} note is too long.", 422)
    if verdict == "concern" and not note:
        raise error("invalid_field", f"Say what the {name} concern is.", 422)
    return {"verdict": verdict, "note": note}


def open_signoffs(db: Session, c: Content) -> list[ContentSignoff]:
    """The sign-offs that count for this version now (not voided by a later decision)."""
    return list(
        db.scalars(
            select(ContentSignoff)
            .where(
                ContentSignoff.content_id == c.content_id,
                ContentSignoff.content_version == c.version,
                ContentSignoff.voided_at.is_(None),
            )
            .order_by(ContentSignoff.id)
        )
    )


def void_signoffs(db: Session, c: Content) -> None:
    now = utcnow()
    for s in open_signoffs(db, c):
        s.voided_at = now


def single_reviewer() -> bool:
    """Temporary owner setting: one reviewer may sign off every discipline of a version."""
    from app.core.config import get_settings

    return get_settings().mlr_single_reviewer


def _sign_off(
    db: Session, reviewer: User, c: Content, discipline: str | None, raw_views: tuple
) -> tuple | None:
    """Records one discipline's sign-off. Three different qualified reviewers, none of whom
    edited the version, sign medical, legal and regulatory; a concern is never a sign-off (it
    is a request for changes or a rejection). Returns the three views once all are signed."""
    from app.content import qualifications

    if discipline not in PERSPECTIVES:
        raise error("invalid_field", "Choose the medical, legal or regulatory sign-off.", 422)
    name = qualifications.LABEL[discipline]
    if not qualifications.qualified(db, reviewer, discipline):
        raise error(
            "not_qualified", f"You are not qualified to sign off the {name.lower()} review.", 403
        )
    if wrote(reviewer, c):
        raise error("four_eyes", f"You wrote {label(c)}, so other reviewers must sign it off.", 403)
    view = _perspective(dict(zip(PERSPECTIVES, raw_views, strict=True))[discipline], discipline)
    if view is None:
        raise error(
            "perspective_missing", f"Record the {name.lower()} review before signing it off.", 422
        )
    if view["verdict"] != "ok":
        raise error(
            "concern_open",
            f"A {name.lower()} concern is not a sign-off: request changes or reject instead.",
            422,
        )
    signed = open_signoffs(db, c)
    if any(s.discipline == discipline for s in signed):
        raise error("already_signed", f"The {name.lower()} review of {label(c)} is signed off.")
    mine = next((s for s in signed if s.reviewer_user_id == reviewer.id), None)
    if mine is not None and not single_reviewer():
        raise error(
            "one_discipline_per_reviewer",
            f"You signed off the {mine.discipline} review of {label(c)}; another reviewer signs "
            f"the {name.lower()} review.",
            403,
        )
    # The version must be approvable before anyone signs it, so sign-offs never collect on
    # material that cannot pass.
    missing = missing_for_review(c)
    if missing:
        raise error(
            "incomplete_submission",
            "This version cannot be approved without " + ", ".join(missing) + ".",
            422,
        )
    _promotable(db, c)
    _check_evidence(db, c)
    attachments.verify_all(db, c)
    row = ContentSignoff(
        content_id=c.content_id, content_version=c.version, discipline=discipline,
        reviewer_user_id=reviewer.id, note=view["note"] or None,
    )  # fmt: skip
    db.add(row)
    db.flush()
    _audit(db, reviewer, "content_signed_off", c, c.mlr_status, discipline=discipline)
    signed.append(row)
    if {s.discipline for s in signed} != set(PERSPECTIVES):
        return None
    by = {s.discipline: s for s in signed}
    return tuple({"verdict": "ok", "note": by[d].note or ""} for d in PERSPECTIVES)


def expire_open_recommendations(
    db: Session, c: Content, reason: str, user: User | None = None, *, withdrawn: bool = False
) -> list[int]:
    """Recommendations waiting to deliver this version can no longer be sent. Replaced by a newer
    version: expired. Withdrawn by MLR: an HCP recommendation is stopped by that safeguard
    (blocked, with the reason), never shown as merely expired (F-12)."""
    rows = list(
        db.scalars(select(Nba).where(Nba.content_id == c.content_id, Nba.status.in_(OPEN_NBA)))
    )
    stopped = withdrawn and c.audience == TargetType.HCP
    for nba in rows:
        nba.status = NbaStatus.BLOCKED if stopped else NbaStatus.EXPIRED
        nba.block_reason = reason
    return [n.id for n in rows]


def _refusal(c: Content, decision: str) -> HTTPException:
    s = c.mlr_status
    if s == MlrStatus.APPROVED and decision in ("approve", "sign_off"):
        if is_expired(c):
            return error(
                "expired_needs_revision",
                f"The approval of {label(c)} expired. Material returns to use only as a new "
                "version reviewed again.",
            )
        return error(
            "already_approved",
            f"{label(c)} is already approved until {c.expiry_date}. An approval covers this "
            "version only; changes need a new version.",
        )
    if s in (MlrStatus.REJECTED, MlrStatus.WITHDRAWN, MlrStatus.SUPERSEDED):
        return error(
            f"{s}_final",
            f"{label(c)} is {STATUS_LABEL[s].lower()}. The author can open a new version from "
            "it, which comes back to MLR.",
        )
    if s in (MlrStatus.DRAFT, MlrStatus.CHANGES_REQUESTED):
        return error(
            "not_submitted",
            f"{label(c)} is {STATUS_LABEL[s].lower()}: it reaches MLR when the author submits.",
        )
    return error("invalid_decision", f"This decision does not apply to {label(c)} now.")


# A full approval is never one decision: it is three sign-offs by different people (rule 78).
ALLOWED = {
    MlrStatus.PENDING: ("sign_off", "confirm_minor", "request_changes", "reject"),
    MlrStatus.APPROVED: ("withdraw", "request_revision"),
}


def decide(
    db: Session,
    reviewer: User,
    c: Content,
    *,
    decision: str,
    expected_status: str | None = None,
    expected_version: int | None = None,
    medical: Any = None,
    legal: Any = None,
    regulatory: Any = None,
    feedback: str | None = None,
    comment: str | None = None,
    take_over: bool = False,
    discipline: str | None = None,
) -> ContentReview | None:
    """A reviewer's decision on a version. `sign_off` records one discipline and returns None
    until the third discipline is signed, which approves the version (the returned review)."""
    if decision == "approve":
        raise error(
            "signoff_required",
            "Approval needs a medical, a legal and a regulatory sign-off by three different "
            "qualified reviewers. Sign off your discipline instead.",
            422,
        )
    if decision not in DECISION_STATUS:
        raise error("invalid_field", "Unknown decision.", 422)
    # Re-read the version under a row lock (PostgreSQL: SELECT ... FOR UPDATE; SQLite has a
    # single writer): a reviewer who decided while this one had it open wins, and this
    # decision is checked against that, never applied over it.
    db.flush()
    db.refresh(c, with_for_update=True)
    if (expected_status is not None and c.mlr_status != expected_status) or (
        expected_version is not None and c.version != expected_version
    ):
        raise error(
            "stale_decision",
            f"{label(c)} changed since you opened it: it is now "
            f"{STATUS_LABEL[c.mlr_status].lower()}. Reload to see the current state.",
            status=c.mlr_status,
        )
    if decision not in ALLOWED.get(c.mlr_status, ()):
        raise _refusal(c, decision)
    by_signoff = decision == "sign_off"
    if by_signoff:
        views_signed = _sign_off(db, reviewer, c, discipline, (medical, legal, regulatory))
        if views_signed is None:
            return None
        # The third sign-off: the version is approved with the three recorded views.
        decision = "approve"
        medical, legal, regulatory = views_signed
    owner = c.review_owner_user_id
    if (
        c.mlr_status == MlrStatus.PENDING
        and owner not in (None, reviewer.id)
        and not by_signoff  # sign-offs are by three people by design
    ):
        if not take_over:
            raise error(
                "review_owned",
                f"Reviewer #{owner} is reviewing {label(c)}. Take it over to decide.",
                owner_user_id=owner,
            )
        claim_review(db, reviewer, c, take_over=True)
    if decision in ("approve", "confirm_minor") and wrote(reviewer, c):
        raise error(
            "four_eyes",
            f"You wrote {label(c)}, so another reviewer must approve it.",
            403,
        )
    basis = None
    if decision == "confirm_minor":
        basis = light_review_basis(db, c)
        if basis is None:
            raise error(
                "full_review_required",
                f"{label(c)} needs a full review: "
                + (
                    "the system flagged material changes."
                    if c.revision_kind == MATERIAL
                    else "a light confirmation applies only to a possibly minor revision of an "
                    "approved, in-date version."
                ),
            )
    views = {
        name: _perspective(raw, name)
        for name, raw in zip(PERSPECTIVES, (medical, legal, regulatory), strict=True)
    }
    feedback = (feedback or "").strip() or None
    comment = (comment or "").strip() or None
    if feedback and len(feedback) > 2000 or comment and len(comment) > 2000:
        raise error("invalid_field", "Feedback and notes are limited to 2,000 characters.", 422)
    if decision in ("approve", "confirm_minor"):
        _promotable(db, c)
        _check_evidence(db, c)
        attachments.verify_all(db, c)
    if decision == "approve":
        missing = missing_for_review(c)
        if missing:
            raise error(
                "incomplete_submission",
                "This version cannot be approved without " + ", ".join(missing) + ".",
                422,
            )
        if any(v is None for v in views.values()):
            raise error(
                "perspectives_incomplete",
                "Record the medical, legal and regulatory review before approving.",
                422,
            )
        concerns = [n for n, v in views.items() if v["verdict"] == "concern"]
        if concerns:
            raise error(
                "concern_open",
                "A " + " and ".join(concerns) + " concern is recorded: request changes or "
                "reject instead.",
                422,
            )
    elif decision == "confirm_minor":
        missing = missing_for_review(c)
        if missing:
            raise error(
                "incomplete_submission",
                "This version cannot be approved without " + ", ".join(missing) + ".",
                422,
            )
    elif not feedback:
        raise error(
            "feedback_required",
            "Write what the author needs to know: the reason and what to change.",
            422,
        )
    if decision == "request_revision" and c.origin == "library":
        raise error(
            "no_author",
            "Library material has no author to ask: open a new version yourself.",
        )

    previous = c.mlr_status
    today = clock.get_today(db)
    extra: dict[str, Any] = {}
    if by_signoff:
        extra["signed_off_by"] = {s.discipline: s.reviewer_user_id for s in open_signoffs(db, c)}
    else:
        # Any other decision ends this round: open sign-offs no longer count.
        void_signoffs(db, c)
    if decision in ("approve", "confirm_minor"):
        c.mlr_status = MlrStatus.APPROVED
        c.effective_date = today
        # A light confirmation carries no new full review, so it keeps the end date of the
        # approval it corrects.
        if basis is not None:
            c.expiry_date = basis.expiry_date
            c.approval_policy = basis.approval_policy
        else:
            days, source = approval_validity(db, c)
            c.expiry_date = today + timedelta(days=days)
            c.approval_policy = {"days": days, "source": source}
        extra["approval_policy"] = c.approval_policy
        c.approved_by_user_id = reviewer.id
        superseded = [
            v
            for v in versions(db, c.lineage_id)
            if v.content_id != c.content_id and v.mlr_status == MlrStatus.APPROVED
        ]
        for old in superseded:
            old_previous = old.mlr_status
            old.mlr_status = MlrStatus.SUPERSEDED
            expired = expire_open_recommendations(
                db, old, f"Content {label(old)} was superseded by {label(c)}"
            )
            _audit(
                db,
                reviewer,
                "content_superseded",
                old,
                old_previous,
                superseded_by=c.content_id,
                recommendations_expired=expired,
            )
        extra["supersedes"] = [o.content_id for o in superseded]
        if basis is not None:
            extra["light_review_of"] = basis.content_id
            extra["changed_fields"] = c.changed_fields
    elif decision == "withdraw":
        c.mlr_status = MlrStatus.WITHDRAWN
        c.withdrawn_reason = feedback
        extra["recommendations_expired"] = expire_open_recommendations(
            db, c, f"Stopped: content {label(c)} was withdrawn by MLR ({feedback})", withdrawn=True
        )
    else:
        c.mlr_status = DECISION_STATUS[decision]
    c.decided_at = utcnow()
    if not c.review_owner_user_id:
        c.review_owner_user_id = reviewer.id
    review = ContentReview(
        content_id=c.content_id,
        content_version=c.version,
        # The exact file set this decision covered (BIZ-02).
        attachments=attachments.snapshot(db, c.content_id),
        reviewer_user_id=reviewer.id,
        decision=decision,
        previous_status=previous,
        resulting_status=c.mlr_status,
        feedback=feedback,
        comment=comment,
        **views,
    )
    db.add(review)
    db.flush()
    _audit(
        db,
        reviewer,
        DECISION_AUDIT[decision],
        c,
        previous,
        reason=feedback,
        review_id=review.id,
        perspectives={n: (v or {}).get("verdict") for n, v in views.items()},
        **extra,
    )
    return review


# --- Conversation --------------------------------------------------------------------


def _sent_by(db: Session, user: User) -> Select:
    """Interactions this account delivered (their HCP threads)."""
    return select(Interaction.id).where(Interaction.actor_user_id == user.id)


def visible_messages(db: Session, user: User) -> Select:
    """Messages this account may read: reviewers all; an author the conversation on their
    material; a representative the HCP threads about material they delivered; an HCP their
    own threads."""
    query = select(ContentMessage)
    if can(user, Permission.CONTENT_APPROVE):
        return query
    rules = []
    if can(user, Permission.CONTENT_PROPOSE_PATIENT):
        authored = select(Content.lineage_id).where(Content.author_user_id == user.id)
        rules.append(and_(ContentMessage.hcp_id.is_(None), ContentMessage.lineage_id.in_(authored)))
    if can(user, Permission.CONTENT_PROPOSE):
        authored = select(Content.lineage_id).where(Content.author_user_id == user.id)
        rules.append(and_(ContentMessage.hcp_id.is_(None), ContentMessage.lineage_id.in_(authored)))
        # HCP threads belong to whoever is assigned to the HCP now, not to who sent the item.
        rules.append(ContentMessage.hcp_id.in_(rbac.assigned_hcp_ids(user)))
    if user.hcp_id:
        rules.append(ContentMessage.hcp_id == user.hcp_id)
    return query.where(or_(*rules)) if rules else query.where(False)


def unread(db: Session, user: User) -> Select:
    read = select(ContentMessageRead.message_id).where(ContentMessageRead.user_id == user.id)
    return (
        visible_messages(db, user)
        .where(ContentMessage.author_user_id != user.id)
        .where(ContentMessage.id.not_in(read))
    )


def mark_read(db: Session, user: User, messages: list[ContentMessage]) -> None:
    read = set(
        db.scalars(
            select(ContentMessageRead.message_id).where(
                ContentMessageRead.user_id == user.id,
                ContentMessageRead.message_id.in_([m.id for m in messages]),
            )
        )
    )
    for m in messages:
        if m.id not in read and m.author_user_id != user.id:
            db.add(ContentMessageRead(message_id=m.id, user_id=user.id))


def post_message(
    db: Session,
    user: User,
    c: Content,
    body: str,
    *,
    hcp_id: str | None = None,
    interaction_id: int | None = None,
) -> ContentMessage:
    text = (body or "").strip()
    if not text or len(text) > 2000:
        raise error("invalid_field", "Write a message of up to 2,000 characters.", 422)
    m = ContentMessage(
        lineage_id=c.lineage_id,
        content_id=c.content_id,
        author_user_id=user.id,
        author_role=user.role,
        body=text,
        hcp_id=hcp_id,
        interaction_id=interaction_id,
    )
    db.add(m)
    db.flush()
    audit.record(
        db,
        "content_message_posted",
        "content",
        c.content_id,
        actor=user.username,
        actor_role=user.role,
        detail={
            "version": c.version,
            "message_id": m.id,
            "hcp_thread": hcp_id is not None,
            "interaction_id": interaction_id,
        },
    )
    return m


# --- Delivery oversight --------------------------------------------------------------


def hcp_labels(db: Session, interactions: list[Interaction]) -> dict[str, dict]:
    """HCPs who received material, without identity: "HCP #n", specialties, country."""
    labels: dict[str, dict] = {}
    ids = []
    for i in sorted(interactions, key=lambda i: i.id):
        if i.target_type == TargetType.HCP and i.target_id not in ids:
            ids.append(i.target_id)
    specialties: dict[str, list[str]] = {}
    for s in db.scalars(select(HcpSpecialty).where(HcpSpecialty.hcp_id.in_(ids))):
        specialties.setdefault(s.hcp_id, []).append(vocabulary.specialty_label(s.specialty))
    for n, hid in enumerate(ids, 1):
        h = db.get(Hcp, hid)
        labels[hid] = {
            "label": f"HCP #{n}",
            "specialties": sorted(specialties.get(hid, [])),
            "country": COUNTRIES.get(h.country, h.country) if h and h.country else None,
        }
    return labels


def _deidentified(db: Session, i: Interaction, draft: MessageDraft) -> tuple[str | None, str]:
    from app.llm.template import deidentify
    from app.models import Hcp, Patient, PatientTherapy

    person = db.get(Patient if i.target_type == TargetType.PATIENT else Hcp, i.target_id)
    first, last = (person.first_name, person.last_name) if person else (None, None)
    therapy = db.get(PatientTherapy, i.therapy_id) if i.therapy_id else None
    drug = therapy.drug_name if therapy else None
    return (
        deidentify(draft.subject, first, last, drug) if draft.subject else None,
        deidentify(draft.body, first, last, drug),
    )


def deliveries(db: Session, lineage_id: str) -> dict:
    """What happened to every version of this material once approved."""
    rows = versions(db, lineage_id)
    ids = [v.content_id for v in rows]
    by_version = {v.content_id: v.version for v in rows}
    nba_counts = dict(
        db.execute(
            select(Nba.status, func.count()).where(Nba.content_id.in_(ids)).group_by(Nba.status)
        ).all()
    )
    sent = list(
        db.scalars(
            select(Interaction)
            .where(Interaction.content_id.in_(ids), Interaction.source == "nba")
            .order_by(Interaction.int_ts.desc())
        )
    )
    labels = hcp_labels(db, sent)
    outcomes: dict[str, int] = {}
    channels: dict[str, int] = {}
    wording: dict[int, dict] = {}
    items = []
    for i in sent:
        outcomes[i.outcome] = outcomes.get(i.outcome, 0) + 1
        channels[i.channel] = channels.get(i.channel, 0) + 1
        draft = db.get(MessageDraft, i.draft_id) if i.draft_id else None
        if draft is not None:
            # Reviewers see the wording, never who received it: the recipient's names and
            # medicine go back to placeholders, and identical wordings are counted together.
            subject, body = _deidentified(db, i, draft)
            key = hash((subject, body, i.content_id, i.channel))
            wording.setdefault(
                key,
                {
                    "version": by_version.get(i.content_id),
                    "content_id": i.content_id,
                    "channel": i.channel,
                    "subject": subject,
                    "body": body,
                    "times": 0,
                },
            )["times"] += 1
        content = db.get(Content, i.content_id)
        items.append(
            {
                "interaction_id": i.id,
                "content_id": i.content_id,
                "version": by_version.get(i.content_id),
                "recipient": labels.get(i.target_id, {"label": "Patient (identity hidden)"})
                if i.target_type == TargetType.HCP
                else {"label": "Patient (identity hidden)"},
                "channel": i.channel,
                "sent_at": i.int_ts,
                "outcome": i.outcome,
                "outcome_at": i.outcome_ts,
                "wording_recorded": draft is not None,
                "content_status_now": content.mlr_status if content else None,
            }
        )
    return {
        "recommendations": nba_counts,
        "sent": len(sent),
        "outcomes": outcomes,
        "channels": channels,
        "items": items[:100],
        "wording": list(wording.values()),
        "still_in_inboxes_after_withdrawal": sum(
            1
            for it in items
            if it["content_status_now"] in (MlrStatus.WITHDRAWN, MlrStatus.SUPERSEDED)
            and it["channel"] in (Channel.PORTAL, Channel.EMAIL, Channel.SMS)
        ),
    }


# --- Demo reset ----------------------------------------------------------------------

_USER_COLUMNS = {
    # The catalogue and the files are governance records too (BIZ-02).
    Product: ("created_by_user_id",),
    ProductApproval: ("recorded_by_user_id",),
    AttachmentBlob: (),
    Content: ("author_user_id", "review_owner_user_id", "approved_by_user_id"),
    ContentAttachment: ("uploaded_by_user_id",),
    # The hospital's clearances of care content (BIZ-11).
    CareClearance: ("recorded_by_user_id", "revoked_by_user_id"),
    ContentReview: ("reviewer_user_id",),
    ContentMessage: ("author_user_id",),
    ContentMessageRead: ("user_id",),
}


def restore_catalogue(saved: dict) -> list:
    """Products and their approvals, before content (which names them) and before accounts."""
    rows = []
    for model in (Product, ProductApproval):
        for item in saved.get(model.__tablename__, []):
            row = dict(item["row"])
            for column in _USER_COLUMNS[model]:
                row[column] = None
            rows.append(model(**row))
    return rows


def snapshot(db: Session) -> dict:
    """Content, its versions, MLR decisions and conversations are governance records, not
    demo data: a demo reset keeps them. User columns are kept as emails because account ids
    change in a rebuild."""
    emails = dict(db.execute(select(User.id, User.email)).all())
    saved: dict[str, list] = {}
    for model, columns in _USER_COLUMNS.items():
        rows = []
        # In primary-key order: the rebuild after a reset consumes the generator's random
        # sequence in this order, so it must not depend on the database's query plan.
        for obj in db.scalars(select(model).order_by(*model.__table__.primary_key.columns)):
            row = {c.name: getattr(obj, c.name) for c in model.__table__.columns}
            item = {"row": row, "emails": {c: emails.get(row[c]) for c in columns}}
            if model is Content:
                # The four-eyes editor list holds account ids too (BIZ-12).
                item["editor_emails"] = [emails.get(i) for i in row.get("editor_user_ids") or []]
            rows.append(item)
        saved[model.__tablename__] = rows
    return saved


def restore_content(saved: dict) -> list[Content]:
    """The content rows, before accounts exist again (user columns are linked later)."""
    rows = []
    for item in saved.get("content", []):
        row = dict(item["row"])
        for column in _USER_COLUMNS[Content]:
            row[column] = None
        row["editor_user_ids"] = None
        rows.append(Content(**row))
    return rows


def restore_records(db: Session, saved: dict) -> None:
    """After accounts are re-created: user links on content, then reviews and conversations."""
    ids = dict(db.execute(select(User.email, User.id)).all())
    interactions = set(db.scalars(select(Interaction.id)))
    for item in saved.get("content", []):
        c = db.get(Content, item["row"]["content_id"])
        for column, email in item["emails"].items():
            setattr(c, column, ids.get(email))
        editors = [ids[e] for e in item.get("editor_emails", []) if e in ids]
        c.editor_user_ids = editors or None
    for model, key in ((Product, "product_id"), (ProductApproval, "id")):
        for item in saved.get(model.__tablename__, []):
            obj = db.get(model, item["row"][key])
            for column, email in item["emails"].items():
                setattr(obj, column, ids.get(email))
    # Files keep their ids: the approvals recorded which files (by id and checksum) they covered.
    for model in (AttachmentBlob, ContentAttachment, CareClearance):
        for item in saved.get(model.__tablename__, []):
            row = dict(item["row"])
            for column, email in item["emails"].items():
                row[column] = ids.get(email)
            db.add(model(**row))
    db.flush()
    message_ids: dict[int, int] = {}
    for model in (ContentReview, ContentMessage, ContentMessageRead):
        for item in saved.get(model.__tablename__, []):
            row = dict(item["row"])
            for column, email in item["emails"].items():
                row[column] = ids.get(email)
            if model is ContentMessageRead:
                if row["user_id"] is None or row["message_id"] not in message_ids:
                    continue
                row["message_id"] = message_ids[row["message_id"]]
                db.add(model(**row))
                continue
            old_id = row.pop("id")
            if model is ContentMessage and row.get("interaction_id") not in interactions:
                row["interaction_id"] = None  # the delivery was synthetic demo data
            obj = model(**row)
            db.add(obj)
            if model is ContentMessage:
                db.flush()
                message_ids[old_id] = obj.id
    db.flush()
