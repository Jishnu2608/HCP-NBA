import importlib
import importlib.util
import inspect
import json

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from app.core.config import Settings
from app.datagen.generate import GenConfig, generate
from app.llm import service
from app.llm.base import DraftOutput, DraftRequest
from app.llm.template import TemplateProvider
from app.llm.validator import DraftValidationError, approved_text, validate
from app.models import AuditLog, MessageDraft, Nba
from app.models.enums import NbaStatus
from app.nba.engine import run_cycle


def request(**overrides) -> DraftRequest:
    base = dict(
        nba_id=1,
        target_type="PATIENT",
        action="refill_nudge",
        channel="sms",
        content_id="CNT_023",
        content_title="Refill reminder (text)",
        content_body="Hi {{ first_name }}, your {{ drug_name }} refill is due.",
        first_name="Margaret",
        last_name="Doyle",
        drug_name="metformin",
        reasons=["16 days without medication on hand", "Responded to 2 of 2 texts"],
    )
    return DraftRequest(**{**base, **overrides})


def output(body="Hi Margaret, your metformin refill is due.", subject=None, summary="Why.") -> dict:
    return {"rationale_summary": summary, "variants": [{"subject": subject, "body": body}]}


# --- Template provider ----------------------------------------------------------


@pytest.mark.parametrize(
    ("target_type", "action", "channel"),
    [
        ("PATIENT", "refill_nudge", "sms"),
        ("PATIENT", "refill_nudge", "email"),
        ("PATIENT", "education", "portal"),
        ("PATIENT", "check_in", "phone"),
        ("PATIENT", "cost_support", "phone"),
        ("HCP", "share_study", "email"),
        ("HCP", "hcp_education", "portal"),
        ("HCP", "rep_visit", "rep_visit"),
    ],
)
def test_template_output_always_passes_validation(target_type, action, channel):
    r = request(target_type=target_type, action=action, channel=channel, specialty="Endocrinology")
    result = TemplateProvider().draft(r)
    checked = validate(result.output, r)
    assert len(checked.variants) == 2
    assert all("{{" not in v.body for v in checked.variants)
    first = (checked.variants[0].subject or "") + checked.variants[0].body
    assert ("Margaret" if target_type == "PATIENT" else "Doyle") in first


@pytest.mark.parametrize(
    ("code", "shown"),
    [
        ("Cardiovascular Disease", "your Cardiology practice"),
        ("Internal Medicine", "your Internal Medicine practice"),
        (None, "your practice"),
    ],
)
def test_hcp_wording_names_the_specialty_as_hcps_know_it(code, shown):
    # BIZ-08 (2026-10-31): the specialty's display name, not its stored code, without the aside.
    r = request(target_type="HCP", action="share_study", channel="email", specialty=code)
    bodies = " ".join(v.body for v in validate(TemplateProvider().draft(r).output, r).variants)
    assert shown in bodies
    assert "Cardiovascular Disease" not in bodies and "(general medicine)" not in bodies


# --- Validator -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "channel", "problem"),
    [
        ("not json", "sms", "malformed output"),
        ({"variants": []}, "sms", "malformed output"),
        (output(body=""), "sms", "empty body"),
        (output(body="Hi {{ first_name }}"), "sms", "unresolved placeholder"),
        (output(body="x" * 321), "sms", "text message over"),
        (output(subject="Hello"), "sms", "cannot have a subject"),
        (output(), "email", "subject required"),
        (output(body="See CNT_099 instead"), "sms", "references other content"),
        (output(body="Details at https://example.com"), "sms", "contains a link"),
        (output(body="This will cure your diabetes"), "sms", "disallowed wording 'cure'"),
        (output(body="You can stop taking it"), "sms", "disallowed wording 'stop taking'"),
        (output(summary=" "), "sms", "empty rationale summary"),
    ],
)
def test_validator_rejects(raw, channel, problem):
    with pytest.raises(DraftValidationError) as exc:
        validate(raw, request(channel=channel))
    assert problem in str(exc.value)


def test_validator_accepts_good_output_in_any_input_form():
    r = request()
    # "secure" contains "cure" but is not the banned word; the approved content id is allowed.
    good = output(body="Hi Margaret, a secure reminder about CNT_023: refill is due.")
    assert validate(good, r).variants[0].body.startswith("Hi Margaret")
    assert validate(json.dumps(good), r) == validate(DraftOutput.model_validate(good), r)


# --- Service: storage and audit (template only) ---------------------------------


@pytest.fixture
def cycled(db):
    generate(db, GenConfig(seed=5, n_patients=120, n_hcps=24, n_reps=3, n_care_managers=2))
    result = run_cycle(db)
    return db, result


def sms_nba(db) -> Nba:
    return db.scalar(
        select(Nba).where(Nba.status == NbaStatus.READY_FOR_REVIEW, Nba.channel == "sms")
    )


def test_cycle_drafts_every_ready_recommendation_and_no_blocked_one(cycled):
    db, result = cycled
    count = service.draft_cycle(db, result.cycle.id)
    ready = db.scalars(select(Nba).where(Nba.status == NbaStatus.READY_FOR_REVIEW)).all()
    assert count == len(ready) > 20
    assert set(db.scalars(select(MessageDraft.nba_id))) == {n.id for n in ready}
    assert all(n.rationale_summary for n in ready)
    selected = db.scalars(select(MessageDraft).where(MessageDraft.is_selected)).all()
    assert len(selected) == len(ready)
    blocked = db.scalar(select(Nba).where(Nba.status == NbaStatus.BLOCKED))
    with pytest.raises(ValueError, match="blocked"):
        service.draft_for_nba(db, blocked)


def test_single_draft_is_template_wording_and_audited(cycled):
    db, _ = cycled
    nba = sms_nba(db)
    rows = service.draft_for_nba(db, nba)
    assert {r.provider for r in rows} == {"template"} and {r.model for r in rows} == {None}
    assert approved_text(service.build_request(db, nba)) in rows[0].body
    log = db.scalar(select(AuditLog).where(AuditLog.action == "draft_generated"))
    assert log.nba_id == nba.id and log.detail["provider"] == "template"


def test_redrafting_keeps_human_edits(cycled):
    db, _ = cycled
    nba = sms_nba(db)
    first = service.draft_for_nba(db, nba)
    first[0].body, first[0].edited_by_user_id = "Edited by the care manager.", 1
    db.flush()
    service.draft_for_nba(db, nba)
    drafts = db.scalars(
        select(MessageDraft).where(MessageDraft.nba_id == nba.id).order_by(MessageDraft.variant_no)
    ).all()
    assert drafts[0].body == "Edited by the care manager."
    assert all(d.provider == "template" for d in drafts[1:])
    assert [d.is_selected for d in drafts] == [True, False, False]


# --- No external model can take part in drafting (audit P1-01) --------------------


def test_drafting_accepts_no_provider_argument():
    """The caller cannot hand drafting a model provider: the parameter no longer exists."""
    params = inspect.signature(service.draft_for_nba).parameters
    assert "provider" not in params
    assert not hasattr(service, "get_provider") and not hasattr(service, "_safe_draft")


def test_former_external_drafting_provider_is_gone():
    assert importlib.util.find_spec("app.llm.claude") is None
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("app.llm.claude")


@pytest.mark.parametrize(
    "overrides",
    [
        {"llm_provider": "claude"},
        {"llm_provider": "openai"},
        {"allow_external_identifiable_data": True},
        {"ai_provider": "cloud"},
        {"ai_provider": "openai"},
        {"ai_cloud_vendor": "anthropic"},
        {"ai_cloud_api_key_env": "ANTHROPIC_API_KEY"},
    ],
)
def test_settings_naming_an_external_model_stop_start_up(overrides):
    with pytest.raises(ValidationError, match="external|ollama|template"):
        Settings(_env_file=None, **overrides)
