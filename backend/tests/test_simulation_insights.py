"""The simulation charts on the Engine page (GET /api/insights/simulation, 2026-10-31): engine
cycles, play-outs and engine-message outcomes, read from records that already exist. Only the
engine operator reads it, and reading it changes nothing."""

import pytest
from conftest import ApiClient, auth, engine_job, new_session
from context_world import table_hashes
from sqlalchemy import func, select

from app import cycle
from app.core.db import get_db
from app.datagen.generate import GenConfig, generate
from app.main import app
from app.models import EngineCycle, Interaction


@pytest.fixture(scope="module")
def env():
    db = new_session()
    generate(db, GenConfig(seed=73, n_patients=60, n_hcps=12, n_reps=2, n_care_managers=1))
    cycle.run(db)
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    yield ApiClient(app), db
    app.dependency_overrides.clear()
    db.close()


def test_cycles_play_outs_and_messages_come_from_the_records(env):
    client, db = env
    admin = auth(client, "admin")
    before = client.get("/api/insights/simulation", headers=admin).json()
    assert before["play_outs"] == []
    assert before["funnel"]["patients"]["sent"] == 0
    first = before["cycles"][-1]
    stats = db.scalar(select(EngineCycle).order_by(EngineCycle.id.desc())).stats
    assert first["ready"] == stats.get("patient_ready", 0) + stats.get("hcp_ready", 0)
    assert first["blocked"] == stats.get("patient_blocked", 0) + stats.get("hcp_blocked", 0)
    assert set(first["risk"]) == {"high", "medium", "low"}
    assert first["mean_pdc"] == stats["mean_pdc"]

    # Send, then play out: the funnel and the play-out chart follow the records.
    engine_job(env, client.post("/api/admin/bulk-send", json={"limit": 20}, headers=admin))
    engine_job(env, client.post("/api/admin/play-out", headers=admin))
    after = client.get("/api/insights/simulation", headers=admin).json()
    sent = db.scalar(
        select(func.count()).select_from(Interaction).where(Interaction.source == "nba")
    )
    funnel = after["funnel"]
    assert funnel["patients"]["sent"] + funnel["hcps"]["sent"] == sent > 0
    for side in ("patients", "hcps"):
        assert funnel[side]["responded"] + funnel[side]["waiting"] <= funnel[side]["sent"]
    assert len(after["play_outs"]) == 1
    play = after["play_outs"][0]
    assert {"refilled", "responded", "no_response", "self_refills"} <= set(play)
    # Each play-out runs a new cycle, which joins the cycle chart.
    assert len(after["cycles"]) == len(before["cycles"]) + 1
    assert play["cycle_id"] == after["cycles"][-1]["cycle_id"]


def test_only_the_engine_operator_reads_it_and_reading_changes_nothing(env):
    client, db = env
    for who in ("rep01", "cm01", "hcp0001"):
        assert client.get("/api/insights/simulation", headers=auth(client, who)).status_code == 403
    admin = auth(client, "admin")  # signing in writes its own bookkeeping first
    before = table_hashes(db)
    assert client.get("/api/insights/simulation", headers=admin).status_code == 200
    db.expire_all()
    assert table_hashes(db) == before
