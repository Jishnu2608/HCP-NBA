"""The simulation loop at a glance, for the Engine page (2026-10-31): what each engine cycle
produced, how the synthetic population's adherence moved from cycle to cycle, what each play-out
of simulated responses did, and how far engine-sent messages got.

Everything here is read from records that already exist (engine_cycle.stats, the play-out jobs'
results, interactions). It is the simulated world, labelled as such on the page: these figures
describe the simulator's assumptions, never evidence about real people (Master_Build rule 28).
"""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.features.engagement import QUIET
from app.models import EngineCycle, Interaction, Job
from app.models.enums import Outcome, TargetType

CYCLES = 20  # the most recent finished cycles shown
PLAY_OUTS = 12  # the most recent finished play-outs shown


def _n(stats: dict, *keys: str) -> int:
    return sum(int(stats.get(k) or 0) for k in keys)


def cycles(db: Session) -> list[dict]:
    """The latest finished cycles, oldest first: recommendations made ready, stopped by a
    safeguard, held back for a better option a gate stopped, and deferred or scheduled by the
    contact limits; with the population's adherence and risk mix that day."""
    rows = db.scalars(
        select(EngineCycle)
        .where(EngineCycle.finished_ts.is_not(None))
        .order_by(EngineCycle.id.desc())
        .limit(CYCLES)
    ).all()
    out = []
    for c in reversed(rows):
        s = c.stats or {}
        risk = s.get("patients_by_risk") or {}
        out.append(
            {
                "cycle_id": c.id,
                "as_of_date": c.as_of_date,
                "ready": _n(s, "patient_ready", "hcp_ready"),
                "blocked": _n(s, "patient_blocked", "hcp_blocked"),
                "held_back": _n(s, "patient_withheld", "hcp_withheld"),
                "deferred": _n(s, "patient_deferred", "hcp_deferred", "hcp_scheduled"),
                "mean_pdc": s.get("mean_pdc"),
                "adherent_share": s.get("adherent_share"),
                "risk": {k: int(risk.get(k) or 0) for k in ("high", "medium", "low")},
            }
        )
    return out


def play_outs(db: Session) -> list[dict]:
    """The latest finished play-outs, oldest first: how the simulated people answered what was
    sent (a refill they were prompted to make, a response, no response), and the refills the
    synthetic population made on its own in the same catch-up."""
    jobs = db.scalars(
        select(Job)
        .where(Job.kind == "play_out", Job.status == "succeeded")
        .order_by(Job.id.desc())
        .limit(PLAY_OUTS)
    ).all()
    out = []
    for j in reversed(jobs):
        result = j.result or {}
        r = result.get("responses") or {}
        out.append(
            {
                "job_id": j.id,
                "cycle_id": result.get("cycle_id"),
                "finished_at": j.finished_at,
                "refilled": _n(r, "patient_filled"),
                "responded": _n(r, "patient_engaged", "hcp_engaged"),
                "no_response": _n(r, "patient_no_response", "hcp_no_response"),
                "self_refills": _n(r, "natural_fills"),
            }
        )
    return out


def funnel(db: Session) -> dict:
    """Engine-sent messages (source "nba"), by audience: sent, answered in any way, and (for
    patients) followed by a refill. Messages still waiting for an answer are counted apart."""
    counts: dict = {}
    for target, outcome, n in db.execute(
        select(Interaction.target_type, Interaction.outcome, func.count())
        .where(Interaction.source == "nba")
        .group_by(Interaction.target_type, Interaction.outcome)
    ):
        counts.setdefault(target, {})[outcome] = n
    result = {}
    for target in (TargetType.PATIENT, TargetType.HCP):
        by = counts.get(target, {})
        sent = sum(by.values())
        result["patients" if target == TargetType.PATIENT else "hcps"] = {
            "sent": sent,
            "waiting": by.get(Outcome.PENDING, 0),
            "responded": sum(n for o, n in by.items() if o not in QUIET),
            "refilled": by.get(Outcome.FILLED, 0) if target == TargetType.PATIENT else None,
        }
    return result


def overview(db: Session) -> dict:
    return {"cycles": cycles(db), "play_outs": play_outs(db), "funnel": funnel(db)}
