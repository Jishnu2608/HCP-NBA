"""Simulated Health Plan check-ins (F10, phase 3; owner decisions D6 and D7, 2026-11-07).

Only patients who really have a check-in plan (a care plan with a daily quota) are simulated:
no plan is invented. Readings are never simulated (there is no clinical model), only whether
the day's check-ins were completed.

Each patient's own daily completion probability is drawn once per run seed from
Beta(mean x kappa, (1 - mean) x kappa), kappa fixed at 10, so Beta(7, 3) at the default mean
0.70. The draw is a quantile of one fixed uniform number per patient and seed, so every
scenario of a run gives the same patient the same rank, and a scenario that changes the mean
moves every patient the same way. Beta values lie in [0, 1], so the population mean is the
configured mean without any clamping. A simulation assumption, not a clinically validated
parameter or a claim about real patients.

The day's draw is also keyed by seed, patient and day only (common random numbers). A
reminder delivered that day adds the scenario's hypothetical uplift (default 0, always
labelled as an assumption), clamped to [0, 1].
"""

from datetime import date, datetime, time
from random import Random

from scipy.stats import beta as beta_distribution
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.clinical import reminders
from app.models import CarePlan, CarePlanMeasure, CheckIn, CheckinReminder, Patient
from app.models.enums import PatientOrigin

KAPPA = 10
MEDICINES_ITEM = "medicines"


def parameters(mean: float, kappa: float = KAPPA) -> tuple[float, float]:
    return mean * kappa, (1 - mean) * kappa


def patient_probability(seed: int, patient_id: str, mean: float) -> float:
    """The patient's own completion probability for this run seed and mean."""
    u = Random(f"{seed}:checkin-rank:{patient_id}").random()
    a, b = parameters(mean)
    return float(beta_distribution.ppf(u, a, b))


def _items(db: Session, plan: CarePlan) -> list[str]:
    items = [
        m.measure
        for m in db.scalars(
            select(CarePlanMeasure)
            .where(CarePlanMeasure.patient_id == plan.patient_id)
            .order_by(CarePlanMeasure.measure)
        )
    ]
    if plan.medication_check:
        items.append(MEDICINES_ITEM)
    return items


def simulate_day(db: Session, day: date, seed: int, behaviour: dict) -> dict[str, int]:
    """Completes or misses each planned patient's check-ins for the day. Counts only."""
    mean = float(behaviour.get("checkin_mean", 0.70))
    uplift = float(behaviour.get("reminder_uplift", 0.0))
    reminded = set(
        db.scalars(
            select(CheckinReminder.patient_id).where(
                CheckinReminder.status == reminders.SENT,
                CheckinReminder.sent_at >= datetime.combine(day, time.min),
            )
        )
    )
    stats = {"planned": 0, "completed": 0, "missed": 0, "reminded_today": len(reminded)}
    plans = db.scalars(
        select(CarePlan)
        .join(Patient, Patient.patient_id == CarePlan.patient_id)
        .where(Patient.origin == PatientOrigin.SYNTHETIC)
        .order_by(CarePlan.patient_id)
    ).all()
    for plan in plans:
        if plan.created_at.date() > day or (plan.checkin_quota or 0) < 1:
            continue
        stats["planned"] += 1
        p = patient_probability(seed, plan.patient_id, mean)
        if plan.patient_id in reminded:
            p = min(max(p + uplift, 0.0), 1.0)
        if Random(f"{seed}:checkin-day:{plan.patient_id}:{day.isoformat()}").random() >= p:
            stats["missed"] += 1
            continue
        items = _items(db, plan)[: plan.checkin_quota]
        done = set(
            db.scalars(
                select(CheckIn.item).where(
                    CheckIn.patient_id == plan.patient_id, CheckIn.day == day
                )
            )
        )
        for item in items:
            if item not in done:
                db.add(CheckIn(patient_id=plan.patient_id, day=day, item=item))
        reminders.cancel_pending(db, plan.patient_id, "checked_in")
        stats["completed"] += 1
    db.flush()
    return stats
