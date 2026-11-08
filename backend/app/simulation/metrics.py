"""What a projection measures each simulated day, and how it is summarised (F10).

Every metric has one classification, carried in storage, API and export:

- `observed`: what the software did inside the sandbox (recommendations, blocks, queues,
  sends). A mechanical consequence of the rules: reliable as a statement about the software.
- `simulated`: follows from the invented behaviour traits (`sim_latent`) and the stated
  assumptions (responses, refills, adherence). Reliable only as a consequence of those.
- `derived` (summaries only): differences between scenarios and figures across seeds.

No metric names, counts or describes an individual. No clinical outcome is produced.

Aggregation over the horizon: `sum` for flows (events per day), `last` for states (the value
on the last simulated day).
"""

import re
from collections import Counter
from datetime import date, datetime, time, timedelta
from statistics import fmean

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Interaction, Nba, NbaCandidate
from app.models.enums import NbaStatus, TargetType

OBSERVED, SIMULATED, DERIVED = "observed", "simulated", "derived"
SUM, LAST = "sum", "last"

# key: (label, classification, aggregation)
CATALOGUE: dict[str, tuple[str, str, str]] = {
    "recommendations_generated": ("Recommendations generated", OBSERVED, SUM),
    "patients_with_recommendations": ("Patients with a live recommendation", OBSERVED, LAST),
    "patient_ready": ("Patient recommendations ready for review", OBSERVED, LAST),
    "patient_blocked": ("Patient recommendations blocked by a safeguard", OBSERVED, LAST),
    "patient_withheld": ("Patient actions withheld", OBSERVED, LAST),
    "patient_deferred": ("Patient recommendations deferred", OBSERVED, LAST),
    "hcp_ready": ("HCP recommendations ready for review", OBSERVED, LAST),
    "hcp_scheduled": ("HCP follow-ups scheduled", OBSERVED, LAST),
    "hcp_withheld": ("HCP actions withheld", OBSERVED, LAST),
    "review_queue_patient": ("Patient review queue (care managers)", OBSERVED, LAST),
    "review_queue_hcp": ("HCP review queue (representatives)", OBSERVED, LAST),
    "outreach_sends": ("Outreach sent in the sandbox", OBSERVED, SUM),
    "patients_reached": ("Synthetic patients reached", OBSERVED, LAST),
    "hcps_reached": ("Synthetic HCPs reached", OBSERVED, LAST),
    "reviews_done": ("Reviews done in the sandbox", OBSERVED, SUM),
    "review_completed": ("Reviews approved and sent", OBSERVED, SUM),
    "review_blocked": ("Reviews blocked by a safeguard at review or send", OBSERVED, SUM),
    "review_skipped": ("Reviews deferred by contact limits", OBSERVED, SUM),
    "review_failed": ("Reviews that failed (nothing sent)", OBSERVED, SUM),
    "review_left_capacity": ("Due recommendations left by review capacity", OBSERVED, LAST),
    "review_left_no_reviewer": ("Due recommendations with no eligible reviewer", OBSERVED, LAST),
    "patients_with_plan": ("Synthetic patients with a check-in plan", OBSERVED, LAST),
    "reminders_sent": ("Missed check-in reminders sent", OBSERVED, SUM),
    "simulated_checkins_completed": ("Simulated check-ins completed", SIMULATED, SUM),
    "simulated_checkins_missed": ("Simulated check-ins missed", SIMULATED, SUM),
    "routing_conditions": ("Confirmed conditions considered for HCP routing", OBSERVED, LAST),
    "routing_covered": ("Conditions with an eligible HCP", OBSERVED, LAST),
    "routing_local": ("Conditions with a same-country HCP", OBSERVED, LAST),
    "routing_remote_only": ("Conditions covered only by remote care", OBSERVED, LAST),
    "routing_no_match": ("Conditions with no eligible HCP", OBSERVED, LAST),
    "simulated_engaged": ("Simulated responses (engaged)", SIMULATED, SUM),
    "simulated_no_response": ("Simulated non-responses", SIMULATED, SUM),
    "simulated_refills": ("Simulated refills", SIMULATED, SUM),
    "simulated_mean_pdc": ("Simulated adherence (assumption-driven)", SIMULATED, LAST),
    "simulated_adherent_share": (
        "Simulated share adherent (assumption-driven)", SIMULATED, LAST,
    ),
}  # fmt: skip
EXTRA_KEYS = (
    "reviews_done", "review_completed", "review_blocked", "review_skipped", "review_failed",
    "review_left_capacity", "review_left_no_reviewer", "patients_with_plan", "reminders_sent",
    "simulated_checkins_completed", "simulated_checkins_missed",
)  # fmt: skip
GATE_PREFIX = "gate:"
ROUTING_PREFIX = "routing_excluded:"
_GATE_CODE = re.compile(r"^[a-z][a-z0-9_]{0,40}$")


def info(key: str) -> tuple[str, str, str]:
    """Label, classification and aggregation of a metric key."""
    if key in CATALOGUE:
        return CATALOGUE[key]
    if key.startswith(GATE_PREFIX):
        return (f"Blocked by safeguard: {key[len(GATE_PREFIX) :]}", OBSERVED, LAST)
    if key.startswith(ROUTING_PREFIX) and _GATE_CODE.match(key[len(ROUTING_PREFIX) :]):
        return (f"Suitable HCPs left out: {key[len(ROUTING_PREFIX) :]}", OBSERVED, LAST)
    raise KeyError(key)


def _day_bounds(day: date) -> tuple[datetime, datetime]:
    start = datetime.combine(day, time.min)
    return start, start + timedelta(days=1)


def collect(
    sdb: Session, day: date, first_day: date, cycle_id: int, stats: dict, responses: Counter,
    natural_fills: int, extra: dict | None = None,
) -> dict[str, float]:  # fmt: skip
    """The day's metrics from the sandbox after its cycle. Counts only."""
    begin, end = _day_bounds(day)
    since, _ = _day_bounds(first_day)
    out: dict[str, float] = {
        "recommendations_generated": sdb.scalar(
            select(func.count()).select_from(Nba).where(Nba.cycle_id == cycle_id)
        ),
        **{
            k: stats.get(k, 0)
            for k in (
                "patients_with_recommendations",
                "patient_ready",
                "patient_blocked",
                "patient_withheld",
                "patient_deferred",
                "hcp_ready",
                "hcp_scheduled",
                "hcp_withheld",
            )
        },  # fmt: skip
    }
    queues = ((TargetType.PATIENT, "review_queue_patient"), (TargetType.HCP, "review_queue_hcp"))
    for target, key in queues:
        out[key] = sdb.scalar(
            select(func.count())
            .select_from(Nba)
            .where(Nba.status == NbaStatus.READY_FOR_REVIEW, Nba.target_type == target)
        )
    out["outreach_sends"] = sdb.scalar(
        select(func.count())
        .select_from(Interaction)
        .where(
            Interaction.int_ts >= begin, Interaction.int_ts < end, Interaction.nba_id.is_not(None)
        )
    )
    reached = ((TargetType.PATIENT, "patients_reached"), (TargetType.HCP, "hcps_reached"))
    for target, key in reached:
        out[key] = sdb.scalar(
            select(func.count(func.distinct(Interaction.target_id))).where(
                Interaction.target_type == target,
                Interaction.int_ts >= since,
                Interaction.nba_id.is_not(None),
            )
        )
    blocks: Counter = Counter()
    for failures in sdb.scalars(
        select(NbaCandidate.gate_failures).where(
            NbaCandidate.cycle_id == cycle_id, NbaCandidate.eligible.is_(False)
        )
    ):
        for code in failures or []:
            if isinstance(code, str) and _GATE_CODE.match(code):
                blocks[code] += 1
    out.update({f"{GATE_PREFIX}{code}": n for code, n in sorted(blocks.items())})
    extra = extra or {}
    for key in EXTRA_KEYS:
        out[key] = extra.get(key, 0)
    out["simulated_engaged"] = (
        responses["patient_engaged"] + responses["hcp_engaged"] + responses["patient_filled"]
    )
    out["simulated_no_response"] = responses["patient_no_response"] + responses["hcp_no_response"]
    out["simulated_refills"] = natural_fills + responses["patient_filled"]
    out["simulated_mean_pdc"] = float(stats.get("mean_pdc") or 0.0)
    out["simulated_adherent_share"] = float(stats.get("adherent_share") or 0.0)
    return {k: float(v or 0) for k, v in out.items()}


def horizon_value(key: str, days: list[dict[str, float]]) -> float:
    """One seed's figure for the whole horizon: total of a flow, last value of a state."""
    _, _, aggregation = info(key)
    values = [d.get(key, 0.0) for d in days]
    return float(sum(values)) if aggregation == SUM else float(values[-1] if values else 0.0)


def summarise(per_seed: dict[str, list[float]], baseline: dict[str, list[float]] | None) -> dict:
    """Per metric: mean, observed minimum and maximum across seeds, and for an alternative
    scenario the difference from the baseline mean. "No clear difference" when the difference
    is no larger than the larger of the two observed ranges across seeds."""
    out = {}
    for key, values in sorted(per_seed.items()):
        lo, hi = min(values), max(values)
        # Floating-point averaging must not put the mean outside the observed range.
        mean = min(max(fmean(values), lo), hi)
        row = {"mean": mean, "observed_min": lo, "observed_max": hi}
        if baseline is not None:
            base = baseline.get(key) or [0.0]
            delta = round(mean - fmean(base), 9)
            spread = max(hi - lo, max(base) - min(base))
            row.update(baseline_delta=delta, no_clear_difference=abs(delta) <= spread)
        else:
            row.update(baseline_delta=None, no_clear_difference=None)
        out[key] = row
    return out
