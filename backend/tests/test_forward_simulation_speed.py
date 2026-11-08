"""Forward simulation (F10) speed-ups: the reviewer explanation is skipped inside the sandbox,
ORM deletes in the sandbox synchronise by "fetch", and routing coverage is measured once per
scenario. Each must leave the projected results unchanged."""

from datetime import date
from types import SimpleNamespace

import pytest
from conftest import seeded_session
from sqlalchemy import delete, event, select

from app import cycle
from app.datagen.generate import GenConfig
from app.models import MessageDraft
from app.models.enums import TargetType
from app.nba import engine
from app.simulation import isolation, routing, runner, scenarios, snapshot

WORLD = GenConfig(seed=41, n_patients=50, n_hcps=12, n_reps=2, n_care_managers=1)
START = date(2026, 11, 1)


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    db = seeded_session(tmp_path_factory.mktemp("models"), WORLD)
    yield db
    db.close()
    db.get_bind().dispose()


@pytest.fixture(scope="module")
def template(world):
    snap = snapshot.build(world)
    world.commit()
    yield snap
    snap.dispose()


def test_reviewer_explanation_is_computed_outside_and_skipped_inside_the_sandbox(
    world, monkeypatch
):
    calls = []
    monkeypatch.setattr(engine.propensity, "load_active", lambda db, name: object())
    monkeypatch.setattr(
        engine.propensity, "drivers",
        lambda model, spec, row: calls.append(spec.name) or [{"label": "x", "effect": 1.0}],
    )  # fmt: skip
    c = SimpleNamespace(target_type=TargetType.PATIENT, features={"a": 1})
    assert engine.model_drivers(world, c) == {
        "refill": [{"label": "x", "effect": 1.0}],
        "response": [{"label": "x", "effect": 1.0}],
    }
    assert len(calls) == 2
    with isolation.sandboxed(START, 1, {}):
        assert engine.model_drivers(world, c) is None
    assert len(calls) == 2


def test_sandbox_delete_synchronises_by_fetch_and_keeps_session_state(template):
    sandbox = template.clone()
    try:
        with isolation.sandboxed(START, 1, {}), sandbox.session() as sdb:
            cycle.run(sdb, retrain=False)
            sdb.flush()
            draft = sdb.scalars(select(MessageDraft)).first()
            assert draft is not None
            nba = draft.nba_id
            loaded = sdb.scalars(select(MessageDraft).where(MessageDraft.nba_id == nba)).all()
            seen = []
            event.listen(
                sdb, "do_orm_execute",
                lambda s: seen.append(s.local_execution_options.get("synchronize_session"))
                if s.is_delete else None,
            )  # fmt: skip
            sdb.execute(delete(MessageDraft).where(MessageDraft.nba_id == nba))
            assert seen == ["fetch"]
            # The deleted objects left the session, exactly as with "evaluate".
            assert all(obj not in sdb for obj in loaded)
            sdb.rollback()
    finally:
        sandbox.engine.dispose()


def test_routing_coverage_is_measured_once_per_scenario_with_equal_results(template, monkeypatch):
    overrides = scenarios.clean_scenarios(
        [{"template": "routing", "routing": {"remote_care": "off"}}]
    )[1]["overrides"]
    plain = [runner.play_seed(template, seed, START, 1, overrides=overrides) for seed in (1, 2)]
    calls = []
    real = routing.coverage
    monkeypatch.setattr(routing, "coverage", lambda sdb: calls.append(1) or real(sdb))
    cache: dict = {}
    cached = [
        runner.play_seed(template, seed, START, 1, overrides=overrides, routing_cache=cache)
        for seed in (1, 2)
    ]
    assert len(calls) == 1
    assert cached == plain
