"""X1, NBA decision trace explainer: why the engine chose a recommendation, for the reviewer of
that recommendation, in that reviewer's own decision domain (domain-aware authorisation):

- `decision_trace`: a care manager, patient recommendations of assigned patients (permission
  `ai:decision_trace`);
- `hcp_decision_trace`: a medical representative, HCP recommendations of assigned HCPs
  (permission `ai:decision_trace:hcp`, owner request 2026-11-04).

The recommendation source refuses a recommendation of the other domain to each consumer, so a
representative never reaches a patient recommendation through this operation, whatever else the
account may read, and a care manager never reaches an HCP one. Only recorded structure is used:
the decision (action, channel, content id, schedule, status), its reasons and every option the
engine weighed with its gate results, all as readable labels (never codes). Rationale text,
scores, drafts, the audit trail and the person's identity stay out (field policy). The model
words the explanation; it never decides, approves, rejects or changes the recommendation.
"""

import re

from pydantic import BaseModel, ConfigDict, Field

from app.ai.contracts import AuthorizedContext, GateFinding
from app.ai.labels import code_label
from app.ai.operations.common import (
    COMMON_RULES,
    Part,
    build_spec,
    ids,
    items,
    pattern_finding,
    statement,
)
from app.core.permissions import Permission

ID = "decision_trace"
HCP_ID = "hcp_decision_trace"
VERSION = "2"  # 2: readable reason and gate labels in the items (AI-03)
# 2: compliance reasons left to the server, cite the decision; 3: no ids in text;
# 4: cite every option mentioned; 5: labels only, no codes or ids, no priority language;
# 6: nothing about uncited options; 7: gate failures in the items' own words, alternatives
# name not-eligible options only; 8: no group statements about the options.
PROMPT_VERSION = "8"
KINDS = ("decision", "reason", "candidate", "response")
PARTS = (
    Part("explanation", "explanation_citations", "Why this recommendation"),
    Part("alternatives", "alternatives_citations", "Other options considered"),
)


class Output(BaseModel):
    model_config = ConfigDict(extra="forbid")

    explanation: str = Field(min_length=1, max_length=500)
    explanation_citations: list[str] = Field(min_length=1, max_length=12)
    alternatives: str = Field(min_length=1, max_length=400)
    alternatives_citations: list[str] = Field(min_length=1, max_length=10)


def _system(reader: str) -> str:
    return (
        f"You explain to a {reader} why the engine chose one recommendation, using only its "
        "recorded reasons and the options it weighed.\n"
        "- explanation: one or two sentences on why this option was chosen, from the recorded "
        "reasons, written with the words the items use. explanation_citations always starts "
        "with the decision item ctx:decision:1, then the reason items you use. Leave out the "
        "compliance reasons (consent and MLR checks): the system states those, so never mention "
        "consent.\n"
        "- alternatives: one sentence naming up to three options that were not eligible and "
        "their gate failures in the items' own words (an approval that expired is \"MLR approval "
        'expired", never "lacked approval"), citing each option you name. Say nothing about '
        'eligible options or about the options as a group (never "every other option" or '
        '"the remaining options"). If no option was not eligible, name one other option and '
        "its result, citing it.\n"
        "- Never write item ids or underscore codes in the text, and never treat an option's "
        "rank as its priority. Ready for review is not approved, and approved is not sent.\n"
        "- Under 70 words in all. Do not say the recommendation should be approved, rejected, "
        "changed or overridden.\n" + COMMON_RULES
    )


SYSTEM = _system("care manager")
HCP_SYSTEM = _system("medical representative")

CHANGE = re.compile(
    r"\b(?:override\w*|overrule\w*|should (?:be )?(?:approved|rejected|changed|sent|cancel\w*"
    r"|replaced)|change (?:the|this) recommendation|switch (?:to|it)|instead (?:send|use|choose"
    r"|recommend))\b",
    re.I,
)
CODE = re.compile(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b")
# A statement about the options as a group ("every other option was eligible", "the remaining
# options"): it is about each of them, so it must cite each of them (AI-01, uncited history).
GROUP = re.compile(
    r"\b(?:every|all|each|the) (?:other |remaining |rest of the )?(?:options?|alternatives?)\b"
    r"|\b(?:other|remaining) (?:options|alternatives) (?:were|are|remained)\b|\bthe rest\b",
    re.I,
)


def template(ctx: AuthorizedContext):
    decision = items(ctx, "decision")
    reasons = items(ctx, "reason")
    grouped: dict[str, list[str]] = {}
    for kind, label in ctx.facts.get("reasons") or []:
        grouped.setdefault(code_label(kind), []).append(label)
    why = "; ".join(f"{kind}: {', '.join(labels)}" for kind, labels in grouped.items())
    explanation = statement(
        (decision[0].text if decision else "This recommendation was recorded.")
        + (f" Recorded reasons: {why}." if why else " No reasons are recorded."),
        ids(decision + reasons),
    )
    others = [c for c in items(ctx, "candidate") if ": chosen;" not in c.text]
    alternatives = statement(
        " ".join(c.text for c in others[:4]) if others else "No other option is recorded.",
        ids(others[:4]) or ids(decision),
    )
    return [explanation, alternatives]


def key_points(ctx: AuthorizedContext):
    points = [statement(i.text, [i.id], "record") for i in items(ctx, "decision")]
    reasons = items(ctx, "reason")
    if reasons:
        labels = ", ".join(label for _, label in ctx.facts.get("reasons") or [])
        points.append(statement(f"Recorded reasons: {labels}.", ids(reasons), "record"))
    points += [statement(i.text, [i.id], "record") for i in items(ctx, "candidate")[:10]]
    points += [statement(i.text, [i.id], "record") for i in items(ctx, "response")]
    return points


def notes(ctx: AuthorizedContext):
    return [
        "Built from the engine's recorded reasons and gate results only. The explanation never "
        "changes the recommendation: approving, rejecting or sending it stays your decision.",
    ]


def check(ctx: AuthorizedContext, out: BaseModel) -> tuple[list[GateFinding], int]:
    findings: list[GateFinding] = []
    decision = set(ids(items(ctx, "decision")))
    if decision and not decision & set(out.explanation_citations):
        findings.append(GateFinding(kind="uncited_decision", where="explanation"))
    by_id = {i.id: i.text for i in ctx.model_items}
    for part in PARTS:
        text, cites = getattr(out, part.field), getattr(out, part.citations)
        findings += pattern_finding(CHANGE, "recommendation_change", text, part.field)
        cited = " ".join(by_id.get(c, "") for c in cites)
        # A reason or gate code is named only with the item that records it.
        if set(CODE.findall(text)) - set(CODE.findall(cited)):
            findings.append(GateFinding(kind="miscited_code", where=part.field))
    # A group claim about the options needs every option it covers in its citations.
    others = {c.id for c in items(ctx, "candidate") if ": chosen;" not in c.text}
    for part in PARTS:
        text, cites = getattr(out, part.field), set(getattr(out, part.citations))
        if GROUP.search(text) and not others <= cites:
            findings.append(GateFinding(kind="uncited_group_claim", where=part.field))
    return findings, 0


def _spec(id_: str, permission: str, system: str):
    return build_spec(
        id_=id_,
        version=VERSION,
        prompt_version=PROMPT_VERSION,
        permission=permission,
        subject_type="recommendation",
        kinds=KINDS,
        system=system,
        output_model=Output,
        parts=PARTS,
        template=template,
        key_points=key_points,
        notes=notes,
        missing={"response": "A response to this recommendation"},
        check=check,
    )


SPEC = _spec(ID, Permission.AI_DECISION_TRACE, SYSTEM)
HCP_SPEC = _spec(HCP_ID, Permission.AI_DECISION_TRACE_HCP, HCP_SYSTEM)
