"""Forward simulation (F10), phase 4: operational scenarios. Contact limits, prioritisation and
the reminder policy through the settings validator, HCP routing through the application's own
routing rules, and content validity over the simulated horizon. Every override stays in the
sandbox."""

from datetime import timedelta

import pytest
from conftest import seeded_session
from sqlalchemy import select, update

from app.core import clock, engine_config
from app.datagen.generate import GenConfig
from app.dbcopy import table_digest
from app.models import CarePlan, Content, EngineConfig, Hcp, Patient, User
from app.models.tables import utcnow
from app.simulation import routing, runner, scenarios, snapshot

WORLD = GenConfig(seed=41, n_patients=60, n_hcps=12, n_reps=2, n_care_managers=2)


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    db = seeded_session(tmp_path_factory.mktemp("models"), WORLD)
    # Test world only: the generator records no country for synthetic patients, so routing
    # could never match them. Give them one so the routing mechanics can be exercised: most
    # in the US, every fifth in the UK (served by UK practices or US practices offering remote
    # care to the UK).
    for n, p in enumerate(db.scalars(select(Patient).order_by(Patient.patient_id))):
        p.country = "GB" if n % 5 == 0 else "US"
    for pid in db.scalars(select(User.patient_id).where(User.patient_id.is_not(None))):
        db.add(
            CarePlan(
                patient_id=pid,
                checkin_quota=1,
                medication_check=True,
                created_at=utcnow() - timedelta(days=10),
            )
        )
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


def _alt(world, **body):
    return scenarios.clean_scenarios([body], engine_config.all_config(world))[1]["overrides"]


def _total(days, key):
    return sum(d.get(key, 0) for d in days)


# --- Validation of engine and routing overrides ----------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        {"template": "contact_limits", "engine": {"holdout": {"enabled": True, "share": 0.5}}},
        {"template": "contact_limits", "engine": {"auto_cycle": {"enabled": True, "hour_utc": 1}}},
        {"template": "contact_limits", "engine": {"mlr_approval_valid_days": 30}},
        {
            "template": "contact_limits",
            "engine": {"frequency_caps": {"PATIENT": {"max_touches": -1}}},
        },
        {"template": "contact_limits", "engine": {"frequency_caps": {"PATIENT": {"extra": 1}}}},
        {"template": "prioritisation", "engine": {"risk_cutoffs": {"high": 10, "medium": 20}}},
        {"template": "prioritisation", "engine": {"risk_weights": {"pdc_shortfall": "a lot"}}},
        {"template": "reminder_policy", "engine": {"checkin_reminders": {"max_attempts": 3}}},
        {"template": "reminder_policy", "engine": {"checkin_reminders": {"cooldown_hours": 2}}},
        {"template": "routing", "routing": {"remote_care": "sometimes"}},
        {"template": "routing", "routing": {"blocked_countries": ["usa"]}},
        {
            "template": "routing",
            "routing": {"blocked_countries": [f"A{c}" for c in "ABCDEFGHIJKLMNOPQRSTU"]},
        },
        {"template": "routing", "routing": {"specialty_map": {}}},
    ],
)
def test_invalid_operational_overrides_are_refused(world, body):
    with pytest.raises(scenarios.InvalidScenario):
        scenarios.clean_scenarios([body], engine_config.all_config(world))


def test_partial_settings_are_merged_into_current_values_and_validated(world):
    overrides = _alt(
        world, template="contact_limits", engine={"frequency_caps": {"PATIENT": {"max_touches": 1}}}
    )
    caps = overrides["engine"]["frequency_caps"]
    current = engine_config.get_config(world, "frequency_caps")
    assert caps["PATIENT"]["max_touches"] == 1
    assert caps["PATIENT"]["window_days"] == current["PATIENT"]["window_days"]
    assert caps["HCP"] == current["HCP"]
    assert engine_config.validate_value("frequency_caps", caps) is None
    assert overrides["routing"] == scenarios.DEFAULT_ROUTING


# --- Overrides stay in the sandbox -----------------------------------------------------------


def test_overrides_change_the_sandbox_copy_only(world, template):
    app_config = table_digest(world.connection(), EngineConfig.__table__)
    app_hcps = table_digest(world.connection(), Hcp.__table__)
    overrides = _alt(
        world,
        template="routing",
        routing={"remote_care": "off"},
        engine={"nba_hcp_min_score": 20.0},
    )
    sandbox = template.clone()
    try:
        with sandbox.session() as sdb:
            routing.apply_overrides(sdb, overrides)
            assert engine_config.get_config(sdb, "nba_hcp_min_score") == 20.0
            assert not any(sdb.scalars(select(Hcp.remote_care)))
            sdb.rollback()
    finally:
        sandbox.engine.dispose()
    assert table_digest(world.connection(), EngineConfig.__table__) == app_config
    assert table_digest(world.connection(), Hcp.__table__) == app_hcps


# --- Contact limits, prioritisation, reminders -----------------------------------------------


def test_tighter_contact_limits_send_less_through_the_same_gates(world, template):
    start = clock.today()
    base = runner.play_seed(template, 6, start, 8)
    tight = runner.play_seed(
        template,
        6,
        start,
        8,
        overrides=_alt(
            world,
            template="contact_limits",
            engine={"frequency_caps": {"PATIENT": {"max_touches": 1, "min_gap_days": 7}}},
        ),
    )
    assert _total(base, "outreach_sends") > 0
    assert _total(tight, "outreach_sends") < _total(base, "outreach_sends")
    # Day 1 is the same world with the same draws: the tighter limit can only send less.
    assert tight[0]["outreach_sends"] <= base[0]["outreach_sends"]


def test_prioritisation_settings_reach_the_engine(world, template):
    start = clock.today()
    base = runner.play_seed(template, 6, start, 2)
    strict = runner.play_seed(
        template,
        6,
        start,
        2,
        overrides=_alt(
            world, template="prioritisation", engine={"risk_cutoffs": {"high": 95, "medium": 90}}
        ),
    )
    # Almost nobody is high or medium risk any more: fewer patients need an action.
    assert strict[0]["patient_ready"] <= base[0]["patient_ready"]
    assert strict[0] != base[0]


def test_reminder_policy_off_sends_no_reminders(world, template):
    start = clock.today()
    on = runner.play_seed(template, 21, start, 5)
    off_settings = dict(engine_config.get_config(world, "checkin_reminders"), enabled=False)
    off = runner.play_seed(
        template,
        21,
        start,
        5,
        overrides=_alt(
            world, template="reminder_policy", engine={"checkin_reminders": off_settings}
        ),
    )
    assert _total(on, "reminders_sent") > 0
    assert _total(off, "reminders_sent") == 0
    # The same patients still check in or miss, by the same draws.
    assert [d["simulated_checkins_missed"] for d in off][:1] == [
        d["simulated_checkins_missed"] for d in on
    ][:1]


# --- HCP routing -----------------------------------------------------------------------------


def test_routing_coverage_uses_the_application_rules(world, template):
    days = runner.play_seed(template, 2, clock.today(), 2)
    first = days[0]
    assert first["routing_conditions"] > 0
    assert first["routing_covered"] + first["routing_no_match"] == first["routing_conditions"]
    assert first["routing_local"] + first["routing_remote_only"] == first["routing_covered"]
    # Measured once per seed: the same figures every day.
    assert days[1]["routing_covered"] == first["routing_covered"]


def test_turning_remote_care_off_never_increases_coverage(world, template):
    start = clock.today()
    base = runner.play_seed(template, 2, start, 1)[0]
    off = runner.play_seed(
        template,
        2,
        start,
        1,
        overrides=_alt(world, template="routing", routing={"remote_care": "off"}),
    )[0]
    assert off["routing_remote_only"] == 0
    assert off["routing_covered"] <= base["routing_covered"]
    assert off["routing_no_match"] >= base["routing_no_match"]
    blocked = runner.play_seed(
        template,
        2,
        start,
        1,
        overrides=_alt(world, template="routing", routing={"blocked_countries": ["GB"]}),
    )[0]
    assert blocked["routing_covered"] <= base["routing_covered"]


# --- Content validity over the horizon -------------------------------------------------------


def test_content_expiring_mid_run_stops_being_used_from_that_day(world):
    snap = snapshot.build(world)
    world.commit()
    try:
        with snap.engine.begin() as conn:
            conn.execute(update(Content).values(expiry_date=clock.today() + timedelta(days=2)))
        days = runner.play_seed(snap, 4, clock.today(), 4)
    finally:
        snap.dispose()
    assert days[0]["outreach_sends"] > 0
    # From the day after expiry no recommendation can be sent with that content.
    assert all(d["outreach_sends"] == 0 for d in days[2:])
    assert all(d.get("gate:mlr_expired", 0) > 0 for d in days[2:])
    # The application's content is untouched.
    assert all(
        c.expiry_date != clock.today() + timedelta(days=2) for c in world.scalars(select(Content))
    )
