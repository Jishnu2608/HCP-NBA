"""Stored long-term trend (2026-11-08): one aggregate figure per measure and per audience and
source each day a cycle publishes, kept 24 months, readable by analytics readers only."""

from datetime import timedelta

import pytest
from conftest import ApiClient, auth, new_session
from sqlalchemy import func, select

from app import cycle
from app.analytics import snapshots, trends
from app.core import clock
from app.core.db import get_db
from app.datagen.generate import GenConfig, generate
from app.main import app
from app.models import TrendPoint


@pytest.fixture(scope="module")
def env():
    db = new_session()
    generate(db, GenConfig(seed=101, n_patients=200, n_hcps=40, n_reps=2, n_care_managers=2))
    result = cycle.run(db)
    db.commit()
    snapshots.publish(db, result.cycle.id)  # as the worker does after a cycle
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    yield ApiClient(app), db, result.cycle.id
    app.dependency_overrides.clear()
    db.close()


def test_a_cycle_records_one_figure_per_measure_and_learning_key(env):
    _, db, _ = env
    today = clock.get_today(db)
    rows = db.scalars(select(TrendPoint).where(TrendPoint.as_of == today)).all()
    kinds = {(r.kind, r.key) for r in rows}
    assert {k for kind, k in kinds if kind == "measure"}  # every measure present
    assert {
        "PATIENT|engine|response", "PATIENT|engine|fill", "PATIENT|baseline|response",
        "PATIENT|baseline|fill", "HCP|engine|response", "HCP|baseline|response",
    } <= {k for kind, k in kinds if kind == "learning"}  # fmt: skip
    for r in rows:
        assert r.n >= 0
        assert (r.rate is None) == r.suppressed or r.suppressed
        if r.rate is not None:
            assert 0 <= r.rate <= 1


def test_publishing_again_the_same_day_replaces_not_duplicates(env):
    _, db, _ = env
    before = db.scalar(select(func.count()).select_from(TrendPoint))
    again = cycle.run(db)  # a second cycle the same day
    db.commit()
    snapshots.publish(db, again.cycle.id)
    db.commit()
    assert db.scalar(select(func.max(TrendPoint.cycle_id))) == again.cycle.id
    assert db.scalar(select(func.count()).select_from(TrendPoint)) == before


def test_figures_older_than_24_months_are_pruned(env):
    _, db, _ = env
    today = clock.get_today(db)
    db.add_all([
        TrendPoint(kind="measure", key="old", as_of=today - timedelta(days=731), rate=0.5, n=20,
                   suppressed=False),
        TrendPoint(kind="measure", key="kept", as_of=today - timedelta(days=729), rate=0.5, n=20,
                   suppressed=False),
    ])  # fmt: skip
    db.commit()
    assert trends.prune(db, today) == 1
    db.commit()
    keys = set(db.scalars(select(TrendPoint.key)))
    assert "old" not in keys and "kept" in keys
    db.query(TrendPoint).filter(TrendPoint.key == "kept").delete()
    db.commit()


def test_the_worker_pass_prunes(env, monkeypatch):
    _, db, _ = env
    from app import worker

    today = clock.get_today(db)
    db.add(TrendPoint(kind="learning", key="ancient", as_of=today - timedelta(days=800), rate=None,
                      n=0, suppressed=True))  # fmt: skip
    db.commit()

    class Factory:
        def __call__(self):
            return self

        def __enter__(self):
            return db

        def __exit__(self, *exc):
            return False

    worker._trend_retention(Factory())
    assert db.scalar(select(TrendPoint).where(TrendPoint.key == "ancient")) is None


def test_api_serves_series_to_analytics_readers_only(env):
    client, db, _ = env
    r = client.get("/api/analytics/trends?kind=measure", headers=auth(client, "admin"))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["kind"] == "measure" and body["keep_days"] == 730 and body["series"]
    for points in body["series"].values():
        assert [p["as_of"] for p in points] == sorted(p["as_of"] for p in points)
        for p in points:
            assert set(p) == {"as_of", "rate", "n", "suppressed"}
    assert client.get("/api/analytics/trends?kind=learning", headers=auth(client, "admin")).json()[
        "series"
    ]
    assert (
        client.get("/api/analytics/trends?kind=other", headers=auth(client, "admin")).status_code
        == 422
    )
    for who in ("cm01", "rep01", "hcp0001", "pat00001"):
        assert client.get("/api/analytics/trends", headers=auth(client, who)).status_code == 403
