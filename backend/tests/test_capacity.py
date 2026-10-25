"""Capacity safeguards from the load test (docs/monitoring-and-load-testing.md): the work queue
and the care insights read a page with a fixed number of queries, whatever its size; request
threads are no more than pooled connections; a request that finds no free connection is answered
503 with Retry-After instead of a 500."""

from datetime import date

import pytest
from conftest import ApiClient, auth, new_session
from sqlalchemy import event, select
from sqlalchemy.exc import TimeoutError as PoolTimeout

from app import cycle
from app.core import observability
from app.core.clock import override
from app.core.config import Settings
from app.core.db import get_db
from app.datagen.generate import GenConfig, generate
from app.main import app
from app.models import Nba
from app.models.enums import NbaStatus
from app.nba.revalidate import current_failures, current_failures_many
from app.services import serializers as out

TODAY = date(2026, 10, 20)


@pytest.fixture(scope="module")
def env():
    with override(TODAY):
        db = new_session()
        generate(db, GenConfig(seed=41, n_patients=300, n_hcps=40, n_reps=2, n_care_managers=2))
        cycle.run(db)
        db.commit()
    app.dependency_overrides[get_db] = lambda: db
    yield ApiClient(app), db
    app.dependency_overrides.clear()
    db.close()


def statements(client, db, path, headers) -> int:
    count = [0]

    def tick(*_):
        count[0] += 1

    event.listen(db.get_bind(), "before_cursor_execute", tick)
    try:
        with override(TODAY):
            response = client.get(path, headers=headers)
    finally:
        event.remove(db.get_bind(), "before_cursor_execute", tick)
    assert response.status_code == 200, response.text
    return count[0]


@pytest.mark.parametrize("user", ["cm01", "rep01", "admin"])
def test_the_work_queue_costs_the_same_queries_for_any_page_size(env, user):
    client, db = env
    headers = auth(client, user)
    small = statements(client, db, "/api/nba?limit=5", headers)
    large = statements(client, db, "/api/nba?limit=200", headers)
    # A few batched lookups appear only when the page holds that kind of row (HCPs, therapies).
    assert large <= small + 6, (small, large)
    assert large <= 30


def test_care_insights_use_a_fixed_number_of_queries(env):
    client, db = env
    assert statements(client, db, "/api/insights/care", auth(client, "cm01")) <= 25


def test_a_batched_page_matches_one_by_one(env):
    _, db = env
    rows = db.scalars(select(Nba).order_by(Nba.id).limit(300)).all()
    assert {n.status for n in rows} & {NbaStatus.READY_FOR_REVIEW, NbaStatus.APPROVED}
    with override(TODAY):
        batched = out.nba_summaries(db, rows, viewer=None)
        single = [out.nba_summary(db, n, viewer=None) for n in rows]
        assert batched == single
        for frequency in (True, False):
            many = current_failures_many(db, rows, include_frequency=frequency)
            assert many == {
                n.id: current_failures(db, n, include_frequency=frequency) for n in rows
            }
    assert any(code for codes in many.values() for code in codes)  # not a trivial comparison


def test_request_threads_are_no_more_than_pooled_connections():
    pg = "postgresql+psycopg://u@localhost/db"
    worker = Settings(database_url=pg, db_pool_size=10, db_max_overflow=10, worker_mode="embedded")
    assert worker.request_threads == 19  # one connection is the embedded worker's
    alone = Settings(database_url=pg, db_pool_size=8, db_max_overflow=4, worker_mode="external")
    assert alone.request_threads == 12
    assert Settings(database_url="sqlite:///x.db", database_profile="").request_threads is None


def test_no_free_connection_is_a_quick_503_with_retry_after(env):
    client, _ = env

    def exhausted():
        raise PoolTimeout("QueuePool limit of size 10 overflow 10 reached")
        yield  # pragma: no cover

    before = observability.METRICS.pool_timeouts
    app.dependency_overrides[get_db] = exhausted
    try:
        response = client.get("/api/auth/me", headers=auth(client, "cm01"))
    finally:
        app.dependency_overrides[get_db] = lambda: env[1]
    assert response.status_code == 503
    assert response.headers["Retry-After"] == "5"
    assert response.json()["detail"]["code"] == "busy"
    assert "QueuePool" not in response.text
    assert observability.METRICS.pool_timeouts == before + 1
    assert "nba_db_pool_timeouts_total" in observability.METRICS.render()
