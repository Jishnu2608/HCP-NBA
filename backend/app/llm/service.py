"""Turns a recommendation into stored message drafts.

Drafting is deterministic and offline: the built-in template sets the approved content module in
fixed, governed phrases. No language model takes part, local or external. The former external
drafting provider was removed; settings that named it stop start-up (app/core/config.py). Model
wording, where approved at all, belongs to the shared AI layer (app/ai), which is local-only.
"""

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app import audit
from app.clinical import vocabulary
from app.llm.base import DraftRequest, DraftResult
from app.llm.template import TemplateProvider
from app.llm.validator import validate
from app.models import Content, Hcp, MessageDraft, Nba, Patient, PatientTherapy
from app.models.enums import NbaStatus, TargetType

_TEMPLATE = TemplateProvider()


def build_request(db: Session, nba: Nba) -> DraftRequest:
    content = db.get(Content, nba.content_id)
    drug = specialty = None
    if nba.target_type == TargetType.PATIENT:
        person = db.get(Patient, nba.target_id)
        if nba.therapy_id:
            drug = vocabulary.drug_label(db.get(PatientTherapy, nba.therapy_id).drug_name)
    else:
        person = db.get(Hcp, nba.target_id)
        specialty = person.specialty
    return DraftRequest(
        nba_id=nba.id,
        target_type=nba.target_type,
        action=nba.action,
        channel=nba.channel,
        content_id=content.content_id,
        content_title=content.title,
        content_body=content.body,
        first_name=person.first_name,
        last_name=person.last_name or person.first_name,
        drug_name=drug,
        specialty=specialty,
        reasons=[r["text"] for r in nba.reason_codes],
    )


def _template_draft(request: DraftRequest) -> DraftResult:
    """The governed template wording, validated like any stored draft."""
    result = _TEMPLATE.draft(request)
    result.output = validate(result.output, request)
    return result


def _store(db: Session, nba: Nba, result: DraftResult) -> list[MessageDraft]:
    # Wording a person has edited is theirs: regenerate around it, never over it.
    db.execute(
        delete(MessageDraft).where(
            MessageDraft.nba_id == nba.id, MessageDraft.edited_by_user_id.is_(None)
        )
    )
    kept = db.scalar(select(func.max(MessageDraft.variant_no)).where(MessageDraft.nba_id == nba.id))
    has_selected = db.scalar(
        select(func.count()).where(MessageDraft.nba_id == nba.id, MessageDraft.is_selected)
    )
    rows = [
        MessageDraft(
            nba_id=nba.id,
            variant_no=(kept or 0) + n,
            subject=v.subject,
            body=v.body,
            provider=result.provider,
            model=result.model,
            is_selected=(n == 1 and not has_selected),
        )
        for n, v in enumerate(result.output.variants, start=1)
    ]
    db.add_all(rows)
    nba.rationale_summary = result.output.rationale_summary
    return rows


def draft_for_nba(
    db: Session,
    nba: Nba,
    *,
    actor: str = audit.log.SYSTEM_ACTOR,
    actor_role: str = audit.log.SYSTEM_ROLE,
) -> list[MessageDraft]:
    """Drafts wording for one recommendation. Blocked recommendations get no draft."""
    if nba.status == NbaStatus.BLOCKED:
        raise ValueError("blocked recommendations cannot be drafted")
    request = build_request(db, nba)
    result = _template_draft(request)
    rows = _store(db, nba, result)
    audit.record(
        db,
        "draft_generated",
        "nba",
        nba.id,
        nba_id=nba.id,
        actor=actor,
        actor_role=actor_role,
        detail={
            "provider": result.provider,
            "model": result.model,
            "usage": result.usage,
            "variants": len(rows),
        },
    )
    db.flush()
    return rows


def draft_cycle(db: Session, cycle_id: int) -> int:
    """Template drafts for every sendable recommendation in a cycle.

    Template wording, the same as a single draft (drafting never calls a model)."""
    count = 0
    for nba in db.scalars(
        select(Nba).where(Nba.cycle_id == cycle_id, Nba.status == NbaStatus.READY_FOR_REVIEW)
    ):
        result = _template_draft(build_request(db, nba))
        _store(db, nba, result)
        count += 1
    audit.record(
        db,
        "drafts_generated",
        "engine_cycle",
        cycle_id,
        reason="Template drafts for all ready recommendations",
        detail={"count": count, "provider": _TEMPLATE.name},
    )
    db.flush()
    return count
