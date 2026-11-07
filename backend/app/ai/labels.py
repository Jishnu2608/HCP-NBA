"""Readable labels for the engine's reason and gate codes in AI context items (audit AI-03).

A model never sees a snake_case code, so it can never write one: item text carries the label,
and the shared checks refuse any code in model prose (`raw_code`). The codes themselves stay in
the record, the context facts and the audit trail; only the text a model reads is labelled.
Labels are short phrases rather than the reader-facing gate sentences (`nba.gates.GATE_TEXT`),
so an item stays one line.
"""

# Codes whose generic label (underscores to spaces, acronyms upper-cased) would read wrongly.
LABELS = {
    # Gate failures.
    "audience_mismatch": "content not intended for this audience",
    "channel_not_allowed": "content not cleared for this channel",
    "mlr_draft": "content still a draft, not submitted to MLR",
    "mlr_pending": "content pending MLR review",
    "mlr_changes_requested": "MLR asked for changes",
    "mlr_rejected": "rejected by MLR review",
    "mlr_withdrawn": "withdrawn by MLR",
    "mlr_superseded": "replaced by a newer approved version",
    "mlr_not_effective": "MLR approval not yet effective",
    "mlr_expired": "MLR approval expired",
    "jurisdiction_mismatch": "content not cleared where the recipient is",
    "consent_missing": "no consent on this channel",
    "hcp_opted_out": "HCP opted out of this channel",
    "hcp_opt_in_missing": "HCP opt-in missing for this channel",
    "frequency_cap": "contact frequency cap reached",
    "min_gap": "too soon after the previous contact",
    "therapy_inactive": "medication no longer active",
    "processing_restricted": "processing of this patient's data is restricted",
    "product_missing": "promotional content names no product",
    "jurisdiction_missing": "content cleared for no country",
    "care_clearance_missing": "no hospital clearance for this place",
    "product_not_approved": "product not approved where the recipient is",
    # Reasons.
    "pdc_shortfall": "PDC shortfall",
    "mlr_approved": "MLR-approved content",
    "consent_verified": "consent verified on this channel",
    "model_estimate": "model estimate",
    "action_predicted": "predicted response to this action",
    "channel_history": "channel response history",
    "never_filled": "never filled",
    "rep_proposed": "proposed by the representative",
}
ACRONYMS = {"pdc": "PDC", "mlr": "MLR", "hcp": "HCP", "rx": "Rx", "sms": "SMS", "nba": "NBA"}


def code_label(code: str) -> str:
    """A readable label for an engine code: "pdc_shortfall" -> "PDC shortfall"."""
    code = str(code)
    if code in LABELS:
        return LABELS[code]
    return " ".join(ACRONYMS.get(w, w) for w in code.split("_"))
