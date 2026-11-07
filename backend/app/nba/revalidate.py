"""Re-runs the hard gates for stored recommendations, against the database as it is now.

Used at approval and again at send: an MLR approval can lapse and a consent can be
withdrawn between the moment a recommendation was generated and the moment someone acts.
The work queue re-checks a whole page at once (`current_failures_many`), with one query per
kind of record instead of several per recommendation.
"""

from collections import defaultdict
from datetime import date

from sqlalchemy import select, tuple_
from sqlalchemy.orm import Session

from app.core import clock, jurisdiction
from app.core.engine_config import get_config
from app.features.engagement import EngagementState
from app.features.population import hcp_contact_preferences
from app.models import Consent, Content, Hcp, Interaction, Nba, Patient, PatientTherapy
from app.models.enums import ReviewStatus, TargetType
from app.nba import gates


def _by_id(db: Session, model, column, ids: set) -> dict:
    ids.discard(None)
    if not ids:
        return {}
    return {
        getattr(row, column.key): row for row in db.scalars(select(model).where(column.in_(ids)))
    }


def current_failures_many(
    db: Session, nbas: list[Nba], *, include_frequency: bool = True
) -> dict[int, list[str]]:
    """Gate failures now, per recommendation id. Contact-limit codes depend on the touch
    history, which is read only when `include_frequency` asks for them."""
    if not nbas:
        return {}
    today = clock.get_today(db)
    caps = get_config(db, "frequency_caps")
    patient_ids = {n.target_id for n in nbas if n.target_type == TargetType.PATIENT}
    hcp_ids = {n.target_id for n in nbas if n.target_type == TargetType.HCP}
    contents = _by_id(db, Content, Content.content_id, {n.content_id for n in nbas})
    patients = _by_id(db, Patient, Patient.patient_id, {n.target_id for n in nbas} - hcp_ids)
    hcps = _by_id(db, Hcp, Hcp.hcp_id, set(hcp_ids))
    therapies = _by_id(db, PatientTherapy, PatientTherapy.id, {n.therapy_id for n in nbas})
    consents: dict[str, list[Consent]] = defaultdict(list)
    if patient_ids:
        for c in db.scalars(select(Consent).where(Consent.patient_id.in_(patient_ids))):
            consents[c.patient_id].append(c)
    if hcp_ids:
        consents.update(hcp_contact_preferences(db, hcp_ids))
    from app.legal import restriction

    restricted = restriction.restricted_ids(db) if patient_ids else set()
    states: dict[tuple[str, str], EngagementState] = defaultdict(EngagementState)
    if include_frequency:
        targets = {(n.target_type, n.target_id) for n in nbas}
        for i in db.scalars(
            select(Interaction)
            .where(tuple_(Interaction.target_type, Interaction.target_id).in_(targets))
            .order_by(Interaction.int_ts)
        ):
            states[(i.target_type, i.target_id)].touch(i.int_ts.date())
    result = {}
    for nba in nbas:
        if nba.target_type == TargetType.HCP:
            target = hcps.get(nba.target_id)
        else:
            target = patients.get(nba.target_id)
        failures = gates.evaluate(
            nba.target_type,
            contents.get(nba.content_id),
            nba.channel,
            today,
            consents.get(nba.target_id, []),
            states[(nba.target_type, nba.target_id)],
            caps,
            jurisdiction.place_of(target) if target else None,
        )
        if not include_frequency:
            failures = [f for f in failures if f not in gates.FREQUENCY_CODES]
        therapy = therapies.get(nba.therapy_id)
        if therapy is not None and therapy.review_status != ReviewStatus.CONFIRMED:
            failures.append(gates.THERAPY_INACTIVE)
        if nba.target_type == TargetType.PATIENT and nba.target_id in restricted:
            # Restriction of processing (F8): no outreach of any kind.
            failures.append(restriction.GATE)
        result[nba.id] = failures
    return result


def current_failures(db: Session, nba: Nba, *, include_frequency: bool = True) -> list[str]:
    return current_failures_many(db, [nba], include_frequency=include_frequency)[nba.id]


def next_allowed(db: Session, nba: Nba, day: date) -> date | None:
    """The first day the person's contact limits allow another touch (within 60 days), across
    every recommendation for them."""
    caps = get_config(db, "frequency_caps")
    state = EngagementState()
    for i in db.scalars(
        select(Interaction)
        .where(Interaction.target_type == nba.target_type, Interaction.target_id == nba.target_id)
        .order_by(Interaction.int_ts)
    ):
        state.touch(i.int_ts.date())
    return gates.next_allowed_day(state, day, caps[nba.target_type], 60)
