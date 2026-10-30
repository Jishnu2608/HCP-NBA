"""The recommendation page shows what moved the model's estimates for the chosen option
(2026-10-31). Stored with the recommendation: a readable label, and the direction and size of
each input's push, never the input's value (a category only for channel, action, therapy area,
specialty and content type)."""

import pytest
from conftest import ApiClient, auth, seeded_session
from sqlalchemy import select

from app import cycle
from app.core.db import get_db
from app.datagen.generate import GenConfig
from app.main import app
from app.models import Nba
from app.models.enums import TargetType
from app.scoring.propensity import DRIVER_LABELS, SHOWN_CATEGORIES


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    db = seeded_session(
        tmp_path_factory.mktemp("drivers_models"),
        GenConfig(seed=71, n_patients=200, n_hcps=24, n_reps=2, n_care_managers=1),
    )
    cycle.run(db)
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    yield ApiClient(app), db
    app.dependency_overrides.clear()
    db.close()


def test_a_recommendation_carries_what_moved_its_estimates(env):
    client, db = env
    patient = db.scalar(select(Nba).where(Nba.target_type == TargetType.PATIENT))
    hcp = db.scalar(select(Nba).where(Nba.target_type == TargetType.HCP))
    assert set(patient.predicted["drivers"]) == {"refill", "response"}
    assert set(hcp.predicted["drivers"]) == {"response"}
    readable = set(DRIVER_LABELS.values())
    for nba in (patient, hcp):
        for items in nba.predicted["drivers"].values():
            assert 0 < len(items) <= 4
            for d in items:
                assert set(d) == {"label", "effect"}  # never the input's value
                assert d["label"].split(":")[0] in readable
                assert isinstance(d["effect"], float)
            # Largest push first.
            assert [abs(d["effect"]) for d in items] == sorted(
                (abs(d["effect"]) for d in items), reverse=True
            )


def test_only_harmless_categories_are_named(env):
    _, db = env
    named = {
        label.split(":")[0]
        for nba in db.scalars(select(Nba))
        for items in (nba.predicted or {}).get("drivers", {}).values()
        for d in items
        if ":" in (label := d["label"])
    }
    allowed = {DRIVER_LABELS[c] for c in SHOWN_CATEGORIES}
    assert named <= allowed, named - allowed  # never a plan type, age or copay value


def test_the_recommendation_page_receives_them(env):
    client, db = env
    nba = db.scalar(select(Nba).where(Nba.target_type == TargetType.PATIENT))
    detail = client.get(f"/api/nba/{nba.id}", headers=auth(client, "admin"))
    assert detail.status_code == 200, detail.text
    assert detail.json()["predicted"]["drivers"]["refill"]
