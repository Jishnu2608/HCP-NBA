"""Scenario overrides applied to a sandbox, and HCP routing coverage (F10, phase 4).

Overrides change only the sandbox's own copy: engine settings through `engine_config
.set_config` on the sandbox session, remote-care availability on the sandbox's HCP rows. The
application's settings and HCPs are never touched (the run digests its settings before and
after).

Routing coverage asks the application's own routing (`care.hcp_options`, which applies
`care.country_match`: same country, or remote care the HCP offers for that country; never a
missing location; never a disabled HCP account; specialties suited to the condition) for every
synthetic patient's confirmed condition. Counts only: conditions considered, covered, covered
by a same-country HCP, covered only remotely, not covered, and the suitable HCPs left out by
reason. Routing does not change from day to day inside a run, so it is measured once per seed
and scenario, on the first simulated day.
"""

from collections import Counter

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.clinical import care
from app.core import engine_config
from app.models import Hcp, Patient, PatientCondition
from app.models.enums import ConditionStatus, PatientOrigin


def apply_overrides(sdb: Session, overrides: dict) -> None:
    for key, value in sorted((overrides.get("engine") or {}).items()):
        engine_config.set_config(sdb, key, value)
    routing = overrides.get("routing") or {}
    if routing.get("remote_care") == "off":
        sdb.execute(update(Hcp).values(remote_care=False))
    blocked = set(routing.get("blocked_countries") or [])
    if blocked:
        for h in sdb.scalars(select(Hcp).where(Hcp.remote_countries.is_not(None))):
            kept = [c for c in (h.remote_countries or []) if c not in blocked]
            if kept != (h.remote_countries or []):
                h.remote_countries = kept or None
    sdb.flush()


def coverage(sdb: Session) -> dict[str, float]:
    stats: Counter = Counter()
    rows = sdb.execute(
        select(Patient, PatientCondition)
        .join(PatientCondition, PatientCondition.patient_id == Patient.patient_id)
        .where(
            Patient.origin == PatientOrigin.SYNTHETIC,
            PatientCondition.status == ConditionStatus.CONFIRMED,
        )
        .order_by(Patient.patient_id, PatientCondition.id)
    ).all()
    for patient, condition in rows:
        stats["routing_conditions"] += 1
        options = care.hcp_options(sdb, patient, condition.id, limit=1)
        for item in options["excluded"]:
            stats[f"routing_excluded:{item['reason']}"] += item["count"]
        if options["no_match"]:
            stats["routing_no_match"] += 1
            continue
        stats["routing_covered"] += 1
        if options["local_match"]:
            stats["routing_local"] += 1
        else:
            stats["routing_remote_only"] += 1
    base = {k: 0 for k in ("routing_conditions", "routing_covered", "routing_local",
                           "routing_remote_only", "routing_no_match")}  # fmt: skip
    return {**base, **{k: float(v) for k, v in stats.items()}}
