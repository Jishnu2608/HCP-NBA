"""Forward simulation (F10), phase 5: the API. `engine:operate` only on every route, the cost
acknowledgement, one projection at a time, detail and series with the mandatory warning and
the seed-range label, aggregate-only CSV with formula protection, run again, and audited
deletion with typed confirmation."""

import csv
import io

import pytest
from conftest import ApiClient, auth, run_jobs, seeded_session
from sqlalchemy import func, select

from app.api.deps import get_db
from app.datagen.generate import GenConfig
from app.main import app
from app.models import (
    AuditLog,
    SimulationMetric,
    SimulationRun,
    SimulationScenario,
    SimulationSummary,
)
from app.simulation import views

WORLD = GenConfig(seed=43, n_patients=60, n_hcps=12, n_reps=2, n_care_managers=1)


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    db = seeded_session(tmp_path_factory.mktemp("models"), WORLD)
    app.dependency_overrides[get_db] = lambda: db
    yield ApiClient(app), db
    app.dependency_overrides.clear()
    db.close()


ROUTES = [
    ("get", "/api/simulations/options", None),
    ("post", "/api/simulations/estimate", {}),
    ("get", "/api/simulations", None),
    ("post", "/api/simulations", {}),
    ("get", "/api/simulations/1", None),
    ("get", "/api/simulations/1/series?metric=outreach_sends", None),
    ("get", "/api/simulations/1/export.csv", None),
    ("post", "/api/simulations/1/rerun", {}),
    ("post", "/api/simulations/1/delete", {"confirm": "DELETE PROJECTION 1"}),
]


@pytest.mark.parametrize("username", ["cm01", "rep01", "hcp0001", "pat00001"])
def test_every_route_is_refused_without_engine_operate(env, username):
    client, db = env
    headers = auth(client, username)
    before = db.scalar(select(func.count()).select_from(SimulationRun))
    for method, path, body in ROUTES:
        response = getattr(client, method)(
            path, headers=headers, **({"json": body} if body is not None else {})
        )
        assert response.status_code == 403, (username, path, response.status_code)
    assert db.scalar(select(func.count()).select_from(SimulationRun)) == before


def test_options_and_rough_estimate(env):
    client, _ = env
    admin = auth(client, "admin")
    options = client.get("/api/simulations/options", headers=admin).json()
    assert options["horizons"] == [30, 60, 90] and options["warning"] == views.WARNING
    assert options["behaviour"]["checkin_model"]["parameters_at_default"] == [7.0, 3.0]
    assert options["behaviour"]["uplift_label"] == "Hypothetical uplift (assumption)"
    est = client.post(
        "/api/simulations/estimate",
        json={"horizon_days": 30, "seeds": 3, "scenario_count": 2},
        headers=admin,
    ).json()
    assert est["basis"] == "rough" and est["basis_label"].startswith("Rough estimate")
    assert est["seconds"] > 0 and est["simulated_days"] == 180
    big = client.post(
        "/api/simulations/estimate",
        json={"horizon_days": 90, "seeds": 10, "scenario_count": 5},
        headers=admin,
    ).json()
    assert big["high_cost"] is True


def test_large_runs_need_the_cost_acknowledgement_and_one_runs_at_a_time(env):
    client, db = env
    admin = auth(client, "admin")
    refused = client.post("/api/simulations", json={"horizon_days": 60}, headers=admin)
    assert (
        refused.status_code == 409 and refused.json()["detail"]["code"] == "cost_not_acknowledged"
    )
    bad = client.post("/api/simulations", json={"scenarios": [{"template": "nope"}]}, headers=admin)
    assert bad.status_code == 422
    unknown = client.post("/api/simulations", json={"schedule": "daily"}, headers=admin)
    assert unknown.status_code == 422
    ok = client.post(
        "/api/simulations", json={"horizon_days": 60, "acknowledge_cost": True}, headers=admin
    )
    assert ok.status_code == 202, ok.text
    again = client.post("/api/simulations", json={}, headers=admin)
    assert again.status_code == 409 and again.json()["detail"]["code"] == "projection_active"
    # Not run here: released so the next test can queue its own.
    run = db.get(SimulationRun, ok.json()["id"])
    from app import jobs

    job = db.get(jobs.Job, run.job_id)
    job.status, job.lock_key, run.status = jobs.FAILED, None, "failed"
    db.commit()
    deleted = client.post(
        f"/api/simulations/{run.id}/delete",
        json={"confirm": f"DELETE PROJECTION {run.id}"},
        headers=admin,
    )
    assert deleted.status_code == 200


@pytest.fixture(scope="module")
def finished(env):
    client, db = env
    admin = auth(client, "admin")
    body = {
        "seeds": [1, 2, 3],
        "scenarios": [{"template": "no_outreach", "name": "=SUM(A1) no outreach"}],
    }
    created = client.post("/api/simulations", json=body, headers=admin)
    assert created.status_code == 202, created.text
    run_id = created.json()["id"]
    assert run_jobs(db) == 1
    return run_id


def test_detail_carries_the_warning_band_label_and_summaries(env, finished):
    client, _ = env
    d = client.get(f"/api/simulations/{finished}", headers=auth(client, "admin")).json()
    assert d["run"]["status"] == "succeeded" and d["run"]["estimated_seconds"] > 0
    assert d["warning"] == views.WARNING
    assert d["band_label"] == "Observed range across simulation seeds (minimum–maximum)"
    assert d["seed_warning"] and "not a confidence or prediction interval" in d["seed_warning"]
    base, alt = d["scenarios"]
    assert base["is_baseline"] and alt["name"] == "=SUM(A1) no outreach"
    sends = next(x for x in alt["summary"] if x["metric"] == "outreach_sends")
    assert sends["baseline_delta"] < 0 and sends["no_clear_difference"] is False
    assert {m["classification"] for m in d["metrics"]} <= {"observed", "simulated"}
    assert "PAT_" not in str(d) and "HCP_" not in str(d)


def test_series_is_mean_and_observed_range_per_day(env, finished):
    client, _ = env
    admin = auth(client, "admin")
    s = client.get(
        f"/api/simulations/{finished}/series?metric=simulated_mean_pdc", headers=admin
    ).json()
    assert (
        s["label"] == "Simulated adherence (assumption-driven)"
        and s["classification"] == "simulated"
    )
    for scenario in s["scenarios"]:
        assert len(scenario["points"]) == 30
        assert all(p["min"] <= p["mean"] <= p["max"] for p in scenario["points"])
    assert (
        client.get(
            f"/api/simulations/{finished}/series?metric=patient_name", headers=admin
        ).status_code
        == 404
    )
    assert client.get("/api/simulations/99999", headers=admin).status_code == 404


def test_csv_is_aggregate_only_and_formula_safe(env, finished):
    client, _ = env
    response = client.get(f"/api/simulations/{finished}/export.csv", headers=auth(client, "admin"))
    assert response.status_code == 200 and response.headers["content-type"].startswith("text/csv")
    text = response.text
    for marker in ("PAT_", "HCP_", "@", "Planted"):
        assert marker not in text, marker
    assert views.WARNING in text and "Hypothetical uplift (assumption)" in text
    rows = list(csv.reader(io.StringIO(text)))
    names = {r[1] for r in rows if r and r[0] == "summary" and len(r) > 2}
    assert "'=SUM(A1) no outreach" in names and "=SUM(A1) no outreach" not in names
    deltas = [r[8] for r in rows if r and r[0] == "summary" and r[8] not in ("", "baseline_delta")]
    assert any(d.startswith("-") for d in deltas)  # numbers stay numbers, even negative
    for field in ("engine_version", "snapshot_digest", "config_version", "assumptions_version"):
        assert any(r[:2] == ["run", field] for r in rows), field
    assert any(r[:2] == ["run", "seeds"] and r[2] == "1 2 3" for r in rows)


def test_estimate_uses_measured_runs_after_one_finished(env, finished):
    client, _ = env
    est = client.post(
        "/api/simulations/estimate",
        json={"horizon_days": 30, "seeds": 3, "scenario_count": 2},
        headers=auth(client, "admin"),
    ).json()
    assert est["basis"] == "benchmark" and est["basis_label"].startswith("Based on")


def test_run_again_is_a_new_audited_run_with_the_same_settings(env, finished):
    client, db = env
    admin = auth(client, "admin")
    again = client.post(f"/api/simulations/{finished}/rerun", headers=admin)
    assert again.status_code == 202, again.text
    new = db.get(SimulationRun, again.json()["id"])
    assert new.id != finished and new.seeds == [1, 2, 3] and new.scenario_count == 2
    kinds = [
        s.kind
        for s in db.scalars(
            select(SimulationScenario)
            .where(SimulationScenario.run_id == new.id)
            .order_by(SimulationScenario.position)
        )
    ]
    assert kinds == ["baseline", "no_outreach"]
    assert db.scalar(
        select(AuditLog).where(
            AuditLog.action == "simulation_rerun", AuditLog.entity_id == str(new.id)
        )
    )
    # A queued run cannot be deleted.
    queued = client.post(
        f"/api/simulations/{new.id}/delete",
        json={"confirm": f"DELETE PROJECTION {new.id}"},
        headers=admin,
    )
    assert queued.status_code == 409 and queued.json()["detail"]["code"] == "still_running"
    from app import jobs

    job = db.get(jobs.Job, new.job_id)
    job.status, job.lock_key, new.status = jobs.FAILED, None, "failed"
    db.commit()


def test_delete_needs_the_typed_phrase_removes_everything_and_is_audited(env, finished):
    client, db = env
    admin = auth(client, "admin")
    ids = [
        s.id
        for s in db.scalars(select(SimulationScenario).where(SimulationScenario.run_id == finished))
    ]
    wrong = client.post(
        f"/api/simulations/{finished}/delete", json={"confirm": "delete"}, headers=admin
    )
    assert wrong.status_code == 422 and wrong.json()["detail"]["code"] == "confirmation_mismatch"
    ok = client.post(
        f"/api/simulations/{finished}/delete",
        json={"confirm": f"DELETE PROJECTION {finished}"},
        headers=admin,
    )
    assert ok.status_code == 200
    db.expire_all()
    assert db.get(SimulationRun, finished) is None
    for model in (SimulationMetric, SimulationSummary):
        assert (
            db.scalar(select(func.count()).select_from(model).where(model.scenario_id.in_(ids)))
            == 0
        )
    assert (
        db.scalar(
            select(func.count())
            .select_from(SimulationScenario)
            .where(SimulationScenario.id.in_(ids))
        )
        == 0
    )
    audit = db.scalar(
        select(AuditLog).where(
            AuditLog.action == "simulation_deleted", AuditLog.entity_id == str(finished)
        )
    )
    assert audit is not None and "PAT_" not in str(audit.detail)
    assert client.get(f"/api/simulations/{finished}", headers=admin).status_code == 404
