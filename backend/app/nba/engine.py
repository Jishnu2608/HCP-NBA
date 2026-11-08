"""The next-best-action cycle.

For every target: list the candidate touches, run the hard gates, score what is left,
pick one, explain it, and write the audit trail. Models rank; gates decide eligibility.
"""

from collections import Counter
from dataclasses import dataclass, field
from datetime import date, timedelta

from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session

from app import audit, panel_adherence, pipeline
from app.core import clock, institution, jurisdiction, simtime
from app.features import engagement as eng
from app.features.adherence import Adherence, compute_adherence, coverage_intervals
from app.features.population import Population, load_population
from app.models import Content, EngineCycle, Nba, NbaCandidate, PatientTherapy
from app.models.enums import ActionType, MlrStatus, NbaStatus, RiskSegment, TargetType
from app.models.tables import utcnow
from app.nba import gates, holdout, rationale
from app.scoring import propensity
from app.scoring.risk import Risk, score_risk

CANDIDATES_KEPT = 10
# Recommendations from an earlier cycle that nobody acted on are replaced, not stacked.
SUPERSEDED = (NbaStatus.GENERATED, NbaStatus.READY_FOR_REVIEW, NbaStatus.BLOCKED)
IN_FLIGHT = (NbaStatus.APPROVED,)
# Content versions the engine considers. Drafts, versions sent back for changes, withdrawn and
# superseded material are not options at all; pending and rejected ones still are, so a
# better option held back by MLR stays visible to Compliance.
IN_PLAY = (MlrStatus.APPROVED, MlrStatus.PENDING, MlrStatus.REJECTED)


@dataclass
class Candidate:
    target_type: str
    target_id: str
    action: str
    channel: str
    content: Content
    features: dict
    failures: list[str]
    p_engage: float = 0.0
    p_outcome: float = 0.0
    score: float = 0.0

    @property
    def eligible(self) -> bool:
        return not self.failures


@dataclass
class PatientContext:
    therapy: PatientTherapy
    adherence: Adherence
    risk: Risk
    state: eng.EngagementState
    runout: date | None


@dataclass
class CycleResult:
    cycle: EngineCycle
    stats: dict = field(default_factory=dict)


# --- Candidate generation ----------------------------------------------------


def _needs_action(adherence: Adherence, risk: Risk, runout: date | None, today: date, due: int):
    if risk.segment != RiskSegment.LOW or adherence.gap_days > 0:
        return True
    due_soon = runout is not None and (runout - today).days <= due
    return due_soon and adherence.mean_lateness >= 2


def patient_contexts(pop: Population, pid: str, settings: dict) -> list[PatientContext]:
    """Every therapy of this patient that needs action, riskiest first. Each is evaluated on its
    own fills and risk; a therapy is never included merely because it exists. Contact limits
    are the patient's, shared by all of them, and checked again at approval and send."""
    state = eng.patient_state(pop, pid)
    found: list[PatientContext] = []
    for therapy in pop.therapies.get(pid, []):
        fills = pop.fills.get(therapy.id, [])
        adherence = compute_adherence(
            fills, therapy.start_date, pop.as_of, settings["pdc_window_days"]
        )
        risk = score_risk(adherence, state.unresponsive_share(), settings)
        runout = coverage_intervals(fills)[-1][1] if fills else None
        if not _needs_action(adherence, risk, runout, pop.as_of, settings["nba_due_soon_days"]):
            continue
        found.append(PatientContext(therapy, adherence, risk, state, runout))
    return sorted(found, key=lambda c: (-c.risk.score, c.therapy.id))


def patient_context(pop: Population, pid: str, settings: dict) -> PatientContext | None:
    """The therapy most in need of action for this patient, or None if none needs any."""
    contexts = patient_contexts(pop, pid, settings)
    return contexts[0] if contexts else None


def patient_candidates(
    pop: Population, pid: str, ctx: PatientContext, settings: dict
) -> list[Candidate]:
    patient = pop.patients[pid]
    # The patient reported a refill within one supply that the care team has not confirmed yet
    # (care audit F-05): it does not count as a fill, and they are not reminded to collect it.
    supply = ctx.therapy.days_supply or 30
    reported = any(
        d > pop.as_of - timedelta(days=supply) for d in pop.reported_fills.get(ctx.therapy.id, [])
    )
    out = []
    for content in pop.contents.values():
        if content.audience != TargetType.PATIENT or content.mlr_status not in IN_PLAY:
            continue
        if content.measure not in (ctx.therapy.measure, None):
            continue
        if content.action_type == ActionType.REFILL_NUDGE and (
            ctx.adherence.never_filled or reported
        ):
            continue
        for channel in content.channels:
            out.append(
                Candidate(
                    TargetType.PATIENT,
                    pid,
                    content.action_type,
                    channel,
                    content,
                    eng.patient_features(
                        patient,
                        ctx.therapy,
                        ctx.adherence,
                        ctx.state,
                        pop.as_of,
                        channel,
                        content.action_type,
                    ),
                    gates.evaluate(
                        TargetType.PATIENT,
                        content,
                        channel,
                        pop.as_of,
                        pop.consents.get(pid, []),
                        ctx.state,
                        settings["frequency_caps"],
                        jurisdiction.place_of(patient),
                    ),
                )
            )
    return out


SIGNAL_DAYS = 180
INTENT_LABEL = {
    "interested": "said they are interested",
    "request_meeting": "asked for a meeting",
    "need_info": "asked for more information",
    "need_evidence": "asked for supporting evidence",
    "not_now": "said not now",
    "decline": "declined",
}
# Material that answers a request for information or evidence.
EVIDENCE_ACTIONS = (ActionType.SHARE_STUDY, ActionType.HCP_EDUCATION)
# Adherence-support material: favoured for an HCP whose de-identified patient group is below
# the adherence target in the content's measure (panel_adherence).
SUPPORT_ACTIONS = (ActionType.HCP_EDUCATION, ActionType.PROGRAM_INFO)
SUPPORT_BOOST = 1.15
# How recent a prescriber's engagement with education must be to be mentioned to the care team.
PRESCRIBER_CONTEXT_DAYS = 90


def _recent(pop: Population, hcp_id: str) -> list:
    since = pop.as_of - timedelta(days=SIGNAL_DAYS)
    return [
        i for i in pop.interactions.get((TargetType.HCP, hcp_id), []) if i.int_ts.date() >= since
    ]


def declined_lineages(pop: Population, hcp_id: str) -> set[str]:
    """Material the HCP turned down recently: no version of it is proposed again."""
    out = set()
    for i in _recent(pop, hcp_id):
        if i.intent == "decline" or i.outcome == "declined":
            content = pop.contents.get(i.content_id)
            if content is not None:
                out.add(content.lineage_id or content.content_id)
    return out


def wants_evidence(pop: Population, hcp_id: str) -> bool:
    return any(
        i.intent in ("need_info", "need_evidence") or i.outcome_reason == "need_info"
        for i in _recent(pop, hcp_id)
    )


def intent_reasons(pop: Population, hcp_id: str) -> list[dict]:
    """What the HCP last told us, as a line of the rationale."""
    said = [i for i in _recent(pop, hcp_id) if i.intent]
    if not said:
        return []
    last = max(said, key=lambda i: i.int_ts)
    content = pop.contents.get(last.content_id)
    title = f" about {content.title}" if content else ""
    when = last.outcome_ts or last.int_ts
    return [
        rationale._reason(
            "who",
            "hcp_intent",
            f"The HCP {INTENT_LABEL.get(last.intent, last.intent)}{title} "
            f"(on {clock.day_label(when, year=False)})",
        )
    ]


def hcp_candidates(
    pop: Population, hcp_id: str, state: eng.EngagementState, settings: dict
) -> list[Candidate]:
    hcp = pop.hcps[hcp_id]
    history = pop.interactions.get((TargetType.HCP, hcp_id), [])
    already_engaged = {i.content_id for i in history if eng.is_engaged(i.outcome)}
    declined = declined_lineages(pop, hcp_id)
    out = []
    for content in pop.contents.values():
        if (
            content.audience != TargetType.HCP
            or content.content_id in already_engaged
            or content.mlr_status not in IN_PLAY
            or (content.lineage_id or content.content_id) in declined
        ):
            continue
        # Content for a specialty goes only to HCPs who hold it (an HCP may hold several).
        held = pop.hcp_specialties.get(hcp_id) or {hcp.specialty}
        if content.specialty is not None and content.specialty not in held:
            continue
        for channel in content.channels:
            out.append(
                Candidate(
                    TargetType.HCP,
                    hcp_id,
                    content.action_type,
                    channel,
                    content,
                    eng.hcp_features(hcp, state, pop.as_of, channel, content),
                    gates.evaluate(
                        TargetType.HCP,
                        content,
                        channel,
                        pop.as_of,
                        pop.hcp_contact.get(hcp_id, []),
                        state,
                        settings["frequency_caps"],
                        jurisdiction.place_of(hcp),
                    ),
                )
            )
    return out


# --- Scoring -----------------------------------------------------------------


def score_patient_candidates(db: Session, candidates: list[Candidate], settings: dict) -> None:
    if not candidates:
        return
    rows = [c.features for c in candidates]
    engage_model = propensity.load_active(db, pipeline.PATIENT_ENGAGE.name)
    fill_model = propensity.load_active(db, pipeline.PATIENT_FILL.name)
    # Without a trained model the smoothed historical rates stand in for it.
    p_engage = (
        propensity.predict(engage_model, pipeline.PATIENT_ENGAGE, rows)
        if engage_model
        else [r["rate_channel"] for r in rows]
    )
    p_fill = (
        propensity.predict(fill_model, pipeline.PATIENT_FILL, rows)
        if fill_model
        else [r["fill_rate_action"] for r in rows]
    )
    cost = settings["nba_channel_cost"]
    for c, pe, pf in zip(candidates, p_engage, p_fill, strict=True):
        c.p_engage, c.p_outcome = float(pe), float(pf)
        c.score = round(
            100 * (0.8 * c.p_outcome + 0.2 * c.p_engage) - cost.get(c.channel, 0),
            2,
        )


def support_signal(panels: dict | None, c: Candidate) -> dict | None:
    """The de-identified group figure that favours this candidate, if any."""
    if not panels or c.content.action_type not in SUPPORT_ACTIONS:
        return None
    panel = panels.get(c.target_id)
    return panel_adherence.below_target(panel, c.content.measure) if panel else None


def hcp_panels(pop: Population, settings: dict, hcp_ids) -> dict[str, dict]:
    """De-identified panel adherence for each HCP, computed once per cycle."""
    pts = panel_adherence.points_from_population(pop, settings)
    return {
        h: panel_adherence.panel(pop.hcps[h], pop.hcp_patients.get(h, set()), pts, settings)
        for h in hcp_ids
    }


def score_hcp_candidates(
    db: Session,
    pop: Population,
    candidates: list[Candidate],
    settings: dict,
    panels: dict | None = None,
) -> None:
    if not candidates:
        return
    rows = [c.features for c in candidates]
    model = propensity.load_active(db, pipeline.HCP_ENGAGE.name)
    p_engage = (
        propensity.predict(model, pipeline.HCP_ENGAGE, rows)
        if model
        else [r["rate_channel"] for r in rows]
    )
    cost = settings["nba_channel_cost"]
    repeat_after = pop.as_of - timedelta(days=settings["nba_repeat_content_days"])
    recently_sent: dict[str, set] = {}
    evidence: dict[str, bool] = {}
    for c, pe in zip(candidates, p_engage, strict=True):
        if c.target_id not in evidence:
            evidence[c.target_id] = wants_evidence(pop, c.target_id)
        if c.target_id not in recently_sent:
            recently_sent[c.target_id] = {
                i.content_id
                for i in pop.interactions.get((TargetType.HCP, c.target_id), [])
                if i.int_ts.date() >= repeat_after
            }
        c.p_engage = c.p_outcome = float(pe)
        score = 100 * c.p_engage - cost.get(c.channel, 0)
        if c.content.content_id in recently_sent[c.target_id]:
            score *= 0.5
        # An HCP who asked for more information or evidence: answer with study or education
        # material first.
        if evidence[c.target_id] and c.content.action_type in EVIDENCE_ACTIONS:
            score *= 1.15
        # The HCP's consenting patients (as a de-identified group) are below the adherence
        # target in this measure: adherence-support material first. Never overrides a gate.
        if support_signal(panels, c):
            score *= SUPPORT_BOOST
        c.score = round(score, 2)


def rank(candidates: list[Candidate]) -> list[Candidate]:
    """Best first. Ties go to measure-specific content, then to the lower content id."""
    return sorted(
        candidates,
        key=lambda c: (-c.score, c.content.measure is None, c.content.content_id, c.channel),
    )


def _before_timing(reasons: list[dict], extra: list[dict]) -> list[dict]:
    """Context reasons read after the action and channel, before timing and compliance."""
    at = next((i for i, r in enumerate(reasons) if r["kind"] == "timing"), len(reasons))
    return reasons[:at] + extra + reasons[at:]


def prescriber_context(pop: Population, therapy: PatientTherapy) -> list[dict]:
    """The patient's prescriber recently engaged with MLR-approved education on the same
    measure. Context for the care team only: it does not change the score or the choice."""
    hcp_id = therapy.prescriber_hcp_id
    if not hcp_id or hcp_id not in pop.hcps:
        return []
    since = pop.as_of - timedelta(days=PRESCRIBER_CONTEXT_DAYS)
    engaged = []
    for i in pop.interactions.get((TargetType.HCP, hcp_id), []):
        content = pop.contents.get(i.content_id)
        if (
            i.int_ts.date() >= since
            and (eng.is_engaged(i.outcome) or i.intent in ("interested", "request_meeting"))
            and content is not None
            and content.measure == therapy.measure
            and content.action_type in (*EVIDENCE_ACTIONS, ActionType.PROGRAM_INFO)
        ):
            engaged.append(i)
    if not engaged:
        return []
    last = max(engaged, key=lambda i: i.int_ts)
    label = panel_adherence._lower_first(
        panel_adherence.MEASURE_LABEL.get(therapy.measure, "this medicine")
    )
    return [
        rationale._reason(
            "context",
            "prescriber_education",
            f"The prescriber engaged with MLR-approved education on {label} on "
            f"{clock.day_label(last.int_ts, year=False)}: this outreach supports the same goal "
            "(context only; it did not change the choice)",
        )
    ]


def schedule_deferred(
    pop: Population,
    candidates: list[Candidate],
    target_type: str,
    state: eng.EngagementState,
    consents: list,
    country: str | None,
    settings: dict,
    min_score: float = 0.0,
):
    """An HCP held back only by the contact limits: the recommendation for the first day
    the limits allow, if that day is within the scheduling horizon. Every gate is evaluated
    for that day here, and again at approval and at send. Patients are not scheduled this way:
    their next cycle re-decides with fresh fills (a refill often makes the contact pointless)."""
    horizon = settings["nba_schedule_ahead_days"]
    cap = settings["frequency_caps"][target_type]
    day = gates.next_allowed_day(state, pop.as_of, cap, horizon) if horizon else None
    if day is None or day == pop.as_of:
        return None
    for c in candidates:
        c.failures = gates.evaluate(
            target_type, c.content, c.channel, day, consents, state,
            settings["frequency_caps"], country,
        )  # fmt: skip
    decision = decide(candidates, settings, min_score=min_score)
    return (day, decision) if decision.outcome == "ready" else None


# --- Selection ---------------------------------------------------------------


@dataclass
class Decision:
    chosen: Candidate | None
    status: str | None
    withheld: dict | None
    ranked: list[Candidate]
    outcome: str  # ready | blocked | deferred | none


def decide(candidates: list[Candidate], settings: dict, min_score: float = 0.0) -> Decision:
    ranked = rank(candidates)
    if not ranked:
        return Decision(None, None, None, ranked, "none")
    # Contact limits apply to the target, not the message: wait, and say nothing is blocked.
    if all(gates.frequency_limited(c.failures) for c in ranked):
        return Decision(None, None, None, ranked, "deferred")
    eligible = [c for c in ranked if c.eligible]
    top = ranked[0]

    if not eligible:
        # Nothing may be sent. Record the best option and why it is blocked.
        return Decision(top, NbaStatus.BLOCKED, None, ranked, "blocked")

    best = eligible[0]
    if best.score < min_score:
        return Decision(None, None, None, ranked, "none")

    withheld = None
    if not top.eligible and top.score >= best.score * settings["nba_withheld_margin"]:
        withheld = {
            "content_id": top.content.content_id,
            "title": top.content.title,
            "action": str(top.action),
            "channel": str(top.channel),
            "score": top.score,
            "failures": top.failures,
        }
    return Decision(best, NbaStatus.READY_FOR_REVIEW, withheld, ranked, "ready")


# --- Persistence -------------------------------------------------------------


def model_drivers(db: Session, c: "Candidate") -> dict | None:
    """What moved the model's estimates for the chosen option (recommendation page). The
    estimates rank eligible options only; they never decide eligibility.

    Not computed inside a forward simulation (F10): the explanation is shown only to a
    reviewer, never feeds a decision or a projection metric, and was 37% of a simulated day.
    """
    if simtime.current() is not None:
        return None
    specs = (
        (("refill", pipeline.PATIENT_FILL), ("response", pipeline.PATIENT_ENGAGE))
        if c.target_type == TargetType.PATIENT
        else (("response", pipeline.HCP_ENGAGE),)
    )
    found = {}
    for key, spec in specs:
        model = propensity.load_active(db, spec.name)
        if model is not None and c.features:
            found[key] = propensity.drivers(model, spec, c.features)
    return found or None


def _persist(
    db: Session,
    cycle: EngineCycle,
    decision: Decision,
    reasons: list[dict],
    scheduled_for: date,
    timing_note: str,
    priority: float,
    therapy_id: int | None,
    as_of: date,
    origin: str = "engine",
) -> Nba:
    c = decision.chosen
    blocked = decision.status == NbaStatus.BLOCKED
    block_reason = gates.describe(c.failures) if blocked else None
    nba = Nba(
        cycle_id=cycle.id,
        target_type=c.target_type,
        target_id=c.target_id,
        therapy_id=therapy_id,
        action=c.action,
        channel=c.channel,
        scheduled_for=scheduled_for,
        timing_note=timing_note,
        rationale=rationale.to_text(reasons),
        reason_codes=reasons,
        content_id=c.content.content_id,
        score=c.score,
        priority=round(priority, 2),
        predicted={
            "p_engage": round(c.p_engage, 4),
            "p_outcome": round(c.p_outcome, 4),
            "drivers": model_drivers(db, c),
        },
        withheld=decision.withheld,
        status=decision.status,
        block_reason=block_reason,
        as_of_date=as_of,
        origin=origin,
    )
    db.add(nba)
    db.flush()
    for position, cand in enumerate(decision.ranked[:CANDIDATES_KEPT], start=1):
        db.add(
            NbaCandidate(
                cycle_id=cycle.id,
                nba_id=nba.id,
                target_type=cand.target_type,
                target_id=cand.target_id,
                action=cand.action,
                channel=cand.channel,
                content_id=cand.content.content_id,
                eligible=cand.eligible,
                gate_failures=cand.failures,
                score=cand.score,
                rank=position,
            )
        )
    if origin == "rep":
        # A representative's proposal: its origin is the person, recorded by the caller as
        # `nba_proposed_by_rep` with the same gate result, never as engine-generated (F-08).
        return nba
    audit.record(
        db,
        "nba_blocked" if blocked else "nba_generated",
        "nba",
        nba.id,
        nba_id=nba.id,
        compliance_ok=gates.compliance_ok(c.failures),
        consent_ok=gates.consent_ok(c.failures),
        reason=block_reason or "All gates passed",
        detail={
            "target": f"{c.target_type}:{c.target_id}",
            "content_id": c.content.content_id,
            "channel": str(c.channel),
            "gate_failures": c.failures,
            "withheld": decision.withheld,
        },
    )
    return nba


# --- Cycle -------------------------------------------------------------------


def _expire_superseded(db: Session) -> int:
    """Earlier cycles' open recommendations make way for this cycle's. A representative's own
    proposal stays until they act on it (its gates are re-checked at approval and send)."""
    result = db.execute(
        update(Nba)
        .where(Nba.status.in_(SUPERSEDED), Nba.origin != "rep")
        .values(status=NbaStatus.EXPIRED)
    )
    return result.rowcount or 0


def open_hcp_recommendation(db: Session, hcp_id: str) -> int | None:
    """An open recommendation a representative proposed or already approved for this HCP."""
    return db.scalar(
        select(Nba.id).where(
            Nba.target_type == TargetType.HCP,
            Nba.target_id == hcp_id,
            or_(
                Nba.status == NbaStatus.APPROVED,
                and_(Nba.status == NbaStatus.READY_FOR_REVIEW, Nba.origin == "rep"),
            ),
        )
    )


def run_cycle(db: Session, pop: Population | None = None) -> CycleResult:
    """Generates one recommendation per target that needs one. Caller commits."""
    pop = pop or load_population(db)
    settings = pipeline.engine_settings(db)
    stats: Counter = Counter()
    stats["expired_superseded"] = _expire_superseded(db)
    # The institution's domains and data sharing (BIZ-03): a switched-off domain gets no
    # recommendations, and no data crosses between the domains unless recorded.
    care_on, pharma_on = institution.enabled(db, "care"), institution.enabled(db, "pharma")
    care_for_pharma = institution.sharing(db, "care_data_for_pharma")
    pharma_for_care = institution.sharing(db, "pharma_data_for_care")

    cycle = EngineCycle(as_of_date=pop.as_of)
    db.add(cycle)
    db.flush()

    # In flight: an approved recommendation not yet sent (per HCP, and per patient therapy, so
    # one therapy's pending send never holds back another's), or a representative's proposal.
    rows_in_flight = db.execute(
        select(Nba.target_type, Nba.target_id, Nba.therapy_id).where(
            or_(
                Nba.status.in_(IN_FLIGHT),
                and_(Nba.status == NbaStatus.READY_FOR_REVIEW, Nba.origin == "rep"),
            )
        )
    ).all()
    in_flight = {(t, i) for t, i, _ in rows_in_flight}
    therapy_in_flight = {(i, th) for t, i, th in rows_in_flight if t == TargetType.PATIENT}

    # Patients: one recommendation per therapy that needs action (each with its own lifecycle),
    # built and scored in one batch, then decided per therapy.
    contexts: dict[tuple[str, int], PatientContext] = {}
    by_patient: dict[tuple[str, int], list[Candidate]] = {}
    holdout_config = settings["holdout"]
    for pid in pop.patients if care_on else ():
        if holdout.in_holdout(pop.patients[pid], holdout_config):
            # Randomised holdout (synthetic patients only): no engine outreach this cycle.
            stats["patient_holdout"] += 1
            continue
        found = patient_contexts(pop, pid, settings)
        if not found:
            stats["patient_no_action_needed"] += 1
            continue
        for ctx in found:
            if (pid, ctx.therapy.id) in therapy_in_flight:
                stats["patient_in_flight"] += 1
                continue
            contexts[(pid, ctx.therapy.id)] = ctx
            by_patient[(pid, ctx.therapy.id)] = patient_candidates(pop, pid, ctx, settings)
    stats["patients_with_recommendations"] = len({pid for pid, _ in by_patient})
    score_patient_candidates(db, [c for cs in by_patient.values() for c in cs], settings)

    for (pid, _therapy_id), candidates in by_patient.items():
        ctx = contexts[(pid, _therapy_id)]
        decision = decide(candidates, settings)
        stats[f"patient_{decision.outcome}"] += 1
        if decision.chosen is None:
            continue
        c = decision.chosen
        preferred = pop.patients[pid].preferred_channel
        if (
            decision.outcome == "ready"
            and decision.withheld is None
            and preferred
            and preferred != c.channel
            and not gates.has_consent(pop.consents.get(pid, []), preferred, pop.as_of)
        ):
            # The patient asked for a channel they have not consented to: say so explicitly.
            decision.withheld = {
                "kind": "preferred_channel",
                "channel": str(preferred),
                "failures": [gates.CONSENT_MISSING],
            }
        scheduled_for, timing_note = rationale.patient_timing(
            ctx.adherence, pop.as_of, ctx.runout, settings["refill_lead_days"], c.action
        )
        predicted = {"p_engage": c.p_engage, "p_outcome": c.p_outcome}
        reasons = rationale.patient_reasons(
            drug=ctx.therapy.drug_name,
            adherence=ctx.adherence,
            risk=ctx.risk,
            state=ctx.state,
            action=c.action,
            channel=c.channel,
            preferred_channel=pop.patients[pid].preferred_channel,
            copay=ctx.therapy.copay,
            content=c.content,
            predicted=predicted,
            timing_note=timing_note,
            withheld=decision.withheld,
            eligible=c.eligible,
        )
        if pharma_for_care:
            reasons = _before_timing(reasons, prescriber_context(pop, ctx.therapy))
        priority = ctx.risk.score * max(c.p_outcome, 0.01)
        _persist(
            db, cycle, decision, reasons, scheduled_for, timing_note, priority,
            ctx.therapy.id, pop.as_of,
        )  # fmt: skip
        stats["patient_withheld"] += decision.withheld is not None

    # HCPs.
    states = {hcp_id: eng.hcp_state(pop, hcp_id) for hcp_id in pop.hcps}
    by_hcp: dict[str, list[Candidate]] = {}
    for hcp_id in pop.hcps if pharma_on else ():
        if (TargetType.HCP, hcp_id) in in_flight:
            stats["hcp_in_flight"] += 1
            continue
        if pop.hcp_open_work.get(hcp_id):
            # The representative owes this HCP a requested reply, a follow-up or a meeting:
            # that is the next action, so no other outreach is proposed meanwhile.
            stats["hcp_followup_pending"] += 1
            continue
        by_hcp[hcp_id] = hcp_candidates(pop, hcp_id, states[hcp_id], settings)
    panels = hcp_panels(pop, settings, by_hcp) if care_for_pharma else {}
    score_hcp_candidates(db, pop, [c for cs in by_hcp.values() for c in cs], settings, panels)

    for hcp_id, candidates in by_hcp.items():
        hcp, state = pop.hcps[hcp_id], states[hcp_id]
        min_score = settings["nba_hcp_min_score"]
        decision = decide(candidates, settings, min_score=min_score)
        scheduled = None
        if decision.outcome == "deferred":
            scheduled = schedule_deferred(
                pop,
                candidates,
                TargetType.HCP,
                state,
                pop.hcp_contact.get(hcp_id, []),
                jurisdiction.place_of(hcp),
                settings,
                min_score,
            )
            if scheduled:
                decision = scheduled[1]
        stats[f"hcp_{'scheduled' if scheduled else decision.outcome}"] += 1
        if decision.chosen is None:
            continue
        c = decision.chosen
        scheduled_for, timing_note = rationale.hcp_timing(state, pop.as_of)
        if scheduled:
            scheduled_for, timing_note = scheduled[0], rationale.limit_timing(scheduled[0])
        measure, subtopic = eng.topic_parts(c.content)
        reasons = rationale.hcp_reasons(
            hcp=hcp,
            state=state,
            channel=c.channel,
            content=c.content,
            measure=measure,
            subtopic=subtopic,
            predicted={"p_engage": c.p_engage},
            timing_note=timing_note,
            withheld=decision.withheld,
            eligible=c.eligible,
        ) + intent_reasons(pop, hcp_id)
        signal = support_signal(panels, c)
        if signal:
            reasons = _before_timing(
                reasons,
                [
                    rationale._reason(
                        "context",
                        "panel_adherence",
                        panel_adherence.reason_text(signal, panels[hcp_id]),
                        level=signal["level"],
                        patients=signal["patients"],
                    )
                ],
            )
            stats["hcp_panel_signal"] += 1
        # An unrated (invited) HCP counts as mid-value: neither favoured nor buried.
        value = hcp.value_score if hcp.value_score is not None else 50.0
        priority = value * max(c.p_engage, 0.01)
        _persist(
            db, cycle, decision, reasons, scheduled_for, timing_note, priority, None, pop.as_of
        )
        stats["hcp_withheld"] += decision.withheld is not None

    cycle.finished_ts = utcnow()
    cycle.stats = dict(sorted(stats.items()))
    audit.record(
        db,
        "cycle_completed",
        "engine_cycle",
        cycle.id,
        reason=f"Cycle for {pop.as_of}",
        detail=cycle.stats,
    )
    db.flush()
    return CycleResult(cycle, cycle.stats)
