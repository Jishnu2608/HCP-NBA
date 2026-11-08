"""Forward simulation (F10), phase 3: scenarios, review policies, capacity, behaviour
sensitivity, the check-in model and common random numbers."""

from collections import Counter
from datetime import timedelta
from statistics import fmean

import pytest
from conftest import seeded_session
from sqlalchemy import func, select

from app import cycle
from app.core import clock
from app.datagen.generate import GenConfig
from app.dbcopy import table_digest
from app.models import (
    AuditLog,
    CareManagerPatient,
    CarePlan,
    Content,
    Interaction,
    Nba,
    Patient,
    RepHcp,
    User,
)
from app.models.enums import AccountStatus, NbaStatus, Role
from app.models.tables import utcnow
from app.simulation import checkins, isolation, policy, runner, scenarios, snapshot

WORLD = GenConfig(seed=37, n_patients=60, n_hcps=12, n_reps=2, n_care_managers=2)


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    db = seeded_session(tmp_path_factory.mktemp("models"), WORLD)
    # Staff who must not count: a disabled representative and an unverified care manager.
    base = {"password_hash": "!", "display_name": "Not counted", "source": "system"}
    db.add_all([
        User(username="gone@nba.demo", email="gone@nba.demo", role=Role.MEDICAL_REP,
             status=AccountStatus.DISABLED, verified=True, **base),
        User(username="new@nba.demo", email="new@nba.demo", role=Role.CARE_MANAGER,
             status=AccountStatus.PENDING, verified=False, **base),
    ])  # fmt: skip
    # Check-in plans for the synthetic patients who have an account (no plan is invented).
    with_account = db.scalars(select(User.patient_id).where(User.patient_id.is_not(None))).all()
    for pid in with_account:
        db.add(CarePlan(patient_id=pid, checkin_quota=1, medication_check=True,
                        created_at=utcnow() - timedelta(days=10)))  # fmt: skip
    db.commit()
    yield db
    db.close()
    db.get_bind().dispose()


@pytest.fixture(scope="module")
def template(world):
    snap = snapshot.build(world)
    world.commit()
    yield snap
    snap.dispose()


def _alt(**body):
    return scenarios.clean_scenarios([body])[1]["overrides"]


# --- Validation ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        {"template": "nope"},
        {"template": "no_outreach", "extra": 1},
        {"template": "no_outreach", "review_policy": "approve_everything"},
        {"template": "review_capacity", "capacity": {"care_manager": 0}},
        {"template": "review_capacity", "capacity": {"care_manager": 501}},
        {"template": "review_capacity", "capacity": {"care_manager": 2.5}},
        {"template": "review_capacity", "capacity": {"hcp": 5}},
        {"template": "no_outreach", "capacity": {"care_manager": 5}},
        {"template": "behaviour_sensitivity", "behaviour": {"response_multiplier": 1.6}},
        {"template": "behaviour_sensitivity", "behaviour": {"refill_multiplier": 0.4}},
        {"template": "behaviour_sensitivity", "behaviour": {"checkin_mean": 0.99}},
        {"template": "behaviour_sensitivity", "behaviour": {"reminder_uplift": 0.5}},
        {"template": "behaviour_sensitivity", "behaviour": {"kappa": 20}},
        {"template": "behaviour_sensitivity", "behaviour": {"response_multiplier": True}},
        {"template": "no_outreach", "name": "<b>x</b>"},
        {"template": "no_outreach", "name": "see https://example.org"},
        {"template": "no_outreach", "name": "Current configuration"},
    ],
)
def test_invalid_scenarios_are_refused(body):
    with pytest.raises(scenarios.InvalidScenario):
        scenarios.clean_scenarios([body])


def test_scenario_limits_and_defaults():
    with pytest.raises(scenarios.InvalidScenario):
        scenarios.clean_scenarios([{"template": "no_outreach", "name": f"S{n}"} for n in range(5)])
    with pytest.raises(runner.InvalidRequest):
        runner.clean_params({"scenarios": [{"template": "x"}]})
    base, cap = scenarios.clean_scenarios([{"template": "review_capacity"}])
    assert base["is_baseline"] and base["overrides"]["review_policy"] == "approve_all_eligible"
    assert base["overrides"]["behaviour"] == scenarios.DEFAULT_BEHAVIOUR
    assert cap["overrides"]["capacity"] == {r: 20 for r in scenarios.CAPACITY_ROLES}
    assert scenarios.CAPACITY_ROLES and "medical_rep" in scenarios.REVIEW_ROLES["hcp"]


# --- Staffing and people in the sandbox ------------------------------------------------------


def test_staffing_counts_only_active_verified_reviewers_and_ownership_maps_to_slots(
    world, template
):
    for role in scenarios.CAPACITY_ROLES:
        expected = world.scalar(
            select(func.count())
            .select_from(User)
            .where(User.role == role, User.status == AccountStatus.ACTIVE, User.verified.is_(True))
        )
        assert template.staffing[role] == expected
    # The disabled rep and the unverified care manager are not counted.
    assert template.staffing["medical_rep"] == WORLD.n_reps
    assert template.staffing["care_manager"] == WORLD.n_care_managers
    with template.session() as s:
        for model, column in (
            (CareManagerPatient, "care_manager_user_id"),
            (RepHcp, "rep_user_id"),
        ):
            ids = set(s.scalars(select(getattr(model, column))))
            assert ids and all(i > snapshot.SLOT_BASE for i in ids)


def test_capacity_record_uses_active_staff_times_allowance(template):
    overrides = _alt(template="review_capacity", capacity={"care_manager": 7, "medical_rep": 3})
    record = runner.staffing_record(template, overrides)
    cm = record["reviewers"]["care_manager"]
    assert cm == {"active_eligible": WORLD.n_care_managers, "capacity_per_person": 7,
                  "daily_total": WORLD.n_care_managers * 7}  # fmt: skip
    assert record["reviewers"]["medical_rep"]["daily_total"] == WORLD.n_reps * 3


# --- Review policies -------------------------------------------------------------------------


def _policy_day(template, overrides, seed=5):
    """One simulated day: cycle, then the policy. Returns the policy counts and the sandbox's
    sends by reviewer."""
    sandbox = template.clone()
    try:
        day = clock.today() + timedelta(days=1)
        with isolation.sandboxed(day, seed), sandbox.session() as sdb:
            cycle.run(sdb, retrain=False)
            content_before = table_digest(sdb.connection(), Content.__table__)
            stats = policy.apply(
                sdb, day, overrides["review_policy"], sandbox.slots, sandbox.staffing,
                overrides.get("capacity"),
            )  # fmt: skip
            sends = Counter(
                sdb.scalars(select(Interaction.actor_user_id).where(Interaction.source == "nba"))
            )
            sent_audits = sdb.scalar(
                select(func.count()).select_from(AuditLog).where(AuditLog.action == "nba_sent")
            )
            content_after = table_digest(sdb.connection(), Content.__table__)
            sent_nbas = sdb.scalars(select(Nba.status).where(Nba.id.in_(
                select(Interaction.nba_id).where(Interaction.source == "nba")
            ))).all()  # fmt: skip
            sdb.rollback()
    finally:
        sandbox.engine.dispose()
    return stats, sends, sent_audits, content_before == content_after, sent_nbas


def test_none_sends_nothing(template):
    stats, sends, audits, _, _ = _policy_day(template, _alt(template="no_outreach"))
    assert sum(sends.values()) == 0 and audits == 0 and stats["reviews_done"] == 0


def test_approve_all_sends_through_the_real_path_and_never_touches_mlr(template):
    stats, sends, audits, content_unchanged, statuses = _policy_day(
        template, scenarios.baseline()["overrides"]
    )
    total = sum(sends.values())
    assert total > 0 and total == stats["review_completed"] == audits
    assert all(s == NbaStatus.SENT for s in statuses)
    # The sandbox approves recommendations only: no content row changes.
    assert content_unchanged
    assert all(uid > snapshot.SLOT_BASE for uid in sends)


def test_capacity_is_per_person_across_all_their_queues(template):
    overrides = _alt(template="review_capacity", capacity={r: 1 for r in scenarios.CAPACITY_ROLES})
    stats, sends, _, _, _ = _policy_day(template, overrides)
    counted = sum(template.staffing.values())
    assert stats["reviews_done"] <= counted
    assert all(n <= 1 for n in sends.values())
    assert stats["review_left_capacity"] > 0
    # Uncounted slots (a role with nobody eligible) never review.
    uncounted = {u for role, ids in template.slots.items() for u in ids[template.staffing[role] :]}
    assert not set(sends) & uncounted


# --- Behaviour sensitivity and common random numbers -----------------------------------------


def test_same_scenario_twice_is_identical_and_alternatives_share_draws(template):
    start = clock.today()
    base = scenarios.baseline()["overrides"]
    a = runner.play_seed(template, 3, start, 3, overrides=base)
    b = runner.play_seed(template, 3, start, 3, overrides=base)
    assert a == b
    more = _alt(template="behaviour_sensitivity", behaviour={"response_multiplier": 1.5})
    c = runner.play_seed(template, 3, start, 3, overrides=more)
    # Day 1 has no responses to resolve yet: the engine and the policy did exactly the same.
    assert a[0]["outreach_sends"] == c[0]["outreach_sends"]
    assert a[0]["recommendations_generated"] == c[0]["recommendations_generated"]


def test_multipliers_scale_effective_probabilities_and_are_recorded(template):
    effects: Counter = Counter()
    overrides = _alt(
        template="behaviour_sensitivity",
        behaviour={"response_multiplier": 1.5, "refill_multiplier": 0.5},
    )
    runner.play_seed(template, 8, clock.today(), 4, overrides=overrides, effects=effects)
    record = runner.behaviour_record(overrides, effects)
    patient = record["patient_response"]
    assert patient["draws"] > 0 and patient["mean_effective"] > patient["mean_original"]
    assert patient["mean_effective"] <= min(1.0, patient["mean_original"] * 1.5) + 1e-9
    assert record["settings"]["response_multiplier"] == 1.5
    if "discontinue" in record:  # a halved refill propensity doubles the stopping hazard
        d = record["discontinue"]
        assert d["mean_effective"] >= d["mean_original"]


# --- Check-in model --------------------------------------------------------------------------


def test_beta_check_in_model_mean_rank_and_reproducibility():
    assert checkins.parameters(0.70) == pytest.approx((7.0, 3.0))
    ids = [f"PAT_{n:06d}" for n in range(4000)]
    probs = [checkins.patient_probability(11, pid, 0.70) for pid in ids]
    assert all(0.0 <= p <= 1.0 for p in probs)
    assert fmean(probs) == pytest.approx(0.70, abs=0.01)
    assert checkins.patient_probability(11, ids[0], 0.70) == probs[0]
    # A higher mean moves every patient up and keeps their order (one fixed draw each).
    higher = [checkins.patient_probability(11, pid, 0.85) for pid in ids[:200]]
    assert all(h >= p for h, p in zip(higher, probs[:200], strict=True))
    order = sorted(range(200), key=lambda i: probs[i])
    assert order == sorted(range(200), key=lambda i: higher[i])


def test_check_ins_run_only_for_planned_patients_and_feed_the_reminder_policy(world, template):
    planned = world.scalar(
        select(func.count())
        .select_from(CarePlan)
        .join(Patient, Patient.patient_id == CarePlan.patient_id)
        .where(Patient.origin == "synthetic")
    )  # fmt: skip
    assert planned > 0 and template.patient_accounts >= planned
    days = runner.play_seed(template, 21, clock.today(), 5)
    assert all(d["patients_with_plan"] == planned for d in days)
    assert all(
        d["simulated_checkins_completed"] + d["simulated_checkins_missed"] == planned for d in days
    )
    assert sum(d["simulated_checkins_missed"] for d in days) > 0
    # A miss is followed by the real reminder policy on a later day.
    assert sum(d["reminders_sent"] for d in days) > 0


def test_assumptions_record_the_approved_check_in_model():
    a = runner.assumptions([1, 2, 3])
    model = a["checkin_model"]
    assert (model["distribution"], model["kappa"], model["mean"]) == ("beta", 10, 0.7)
    assert model["parameters"] == [7.0, 3.0] and "not a clinically validated" in model["note"]
    assert a["reminder_uplift"]["label"] == "Hypothetical uplift (assumption)"
    assert "never approves or rejects MLR content" in a["review_policies"]["mlr"]


# --- A full run with an alternative ------------------------------------------------------------


def test_a_run_with_an_alternative_stores_deltas_staffing_and_behaviour(world):
    from sqlalchemy.orm import sessionmaker

    from app import jobs
    from app.models import SimulationRun, SimulationScenario, SimulationSummary

    admin = world.scalar(select(User).where(User.role == Role.ADMIN))
    run = runner.request(
        world,
        admin,
        {"horizon_days": 30, "seeds": [1, 2, 3], "scenarios": [{"template": "no_outreach"}]},
    )
    factory = sessionmaker(bind=world.get_bind(), autoflush=False, expire_on_commit=False)
    assert jobs.run_pending(factory, worker_id="test-worker") == 1
    world.expire_all()
    run = world.get(SimulationRun, run.id)
    assert run.status == "succeeded", run.error
    assert run.scenario_count == 2 and run.engine_version == runner.ENGINE_VERSION
    base, alt = world.scalars(
        select(SimulationScenario)
        .where(SimulationScenario.run_id == run.id)
        .order_by(SimulationScenario.position)
    ).all()
    assert alt.overrides["review_policy"] == "none" and not alt.is_baseline
    assert base.staffing["reviewers"]["care_manager"]["active_eligible"] == WORLD.n_care_managers
    assert base.staffing["behaviour_effect"]["settings"]["response_multiplier"] == 1.0

    def summary(scenario, metric):
        return world.scalar(
            select(SimulationSummary).where(
                SimulationSummary.scenario_id == scenario.id, SimulationSummary.metric == metric
            )
        )

    sends = summary(alt, "outreach_sends")
    assert sends.mean == 0 and sends.baseline_delta < 0 and sends.no_clear_difference is False
    assert summary(base, "outreach_sends").mean > 0
    # Every metric is summarised for both scenarios.
    names = lambda s: set(  # noqa: E731
        world.scalars(select(SimulationSummary.metric).where(SimulationSummary.scenario_id == s.id))
    )
    assert names(base) == names(alt)
