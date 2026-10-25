"""Structured logs and the metrics endpoint: useful numbers, and never personal or secret data."""

import json
import logging

import pytest
from conftest import ApiClient, auth, new_session
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core import observability
from app.core.config import get_settings
from app.core.db import get_db
from app.datagen.generate import GenConfig, generate
from app.main import app


@pytest.fixture(scope="module")
def env():
    db = new_session()
    generate(db, GenConfig(seed=97, n_patients=60, n_hcps=12, n_reps=1, n_care_managers=1))
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    yield ApiClient(app), db
    app.dependency_overrides.clear()
    db.close()


def test_metrics_are_for_operators_only(env, monkeypatch):
    client, _ = env
    assert client.get("/api/metrics").status_code == 401
    assert client.get("/api/metrics", headers=auth(client, "cm01")).status_code == 403
    ok = client.get("/api/metrics", headers=auth(client, "admin"))
    assert ok.status_code == 200 and ok.headers["content-type"].startswith("text/plain")
    monkeypatch.setattr(get_settings(), "metrics_token", "scraper-test-value-0123456789")
    assert (
        client.get(
            "/api/metrics", headers={"Authorization": "Bearer scraper-test-value-0123456789"}
        ).status_code
        == 200
    )
    assert client.get("/api/metrics", headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_metrics_label_routes_by_template_and_never_carry_ids_or_search_text(env):
    client, db = env
    from sqlalchemy import select

    from app.models import Patient

    patient = db.scalar(select(Patient).order_by(Patient.patient_id))
    admin = auth(client, "admin")
    client.get(f"/api/patients/{patient.patient_id}", headers=admin)
    client.get(f"/api/patients?q={patient.first_name}", headers=admin)
    text = client.get("/api/metrics", headers=admin).text
    assert 'route="/api/patients/{patient_id}"' in text
    assert patient.patient_id not in text and patient.first_name not in text
    assert "nba_http_request_duration_seconds_bucket" in text
    assert "nba_db_up 1" in text and "nba_jobs{" in text
    assert "@" not in text  # no email anywhere


def test_requests_get_an_id_and_only_plain_client_ids_are_kept(env):
    client, _ = env
    generated = client.get("/api/health").headers["x-request-id"]
    assert len(generated) == 32
    kept = client.get("/api/health", headers={"X-Request-ID": "trace-1234abcd"})
    assert kept.headers["x-request-id"] == "trace-1234abcd"
    forged = client.get("/api/health", headers={"X-Request-ID": "<script>alert(1)</script>"})
    assert forged.headers["x-request-id"] != "<script>alert(1)</script>"


def test_the_access_log_has_route_status_timing_and_no_personal_data(env, caplog):
    client, db = env
    from sqlalchemy import select

    from app.models import Patient

    patient = db.scalar(select(Patient).order_by(Patient.patient_id))
    caplog.set_level(logging.INFO, logger="nba.access")
    client.get(
        f"/api/patients/{patient.patient_id}?q={patient.last_name}", headers=auth(client, "admin")
    )
    record = [r for r in caplog.records if r.name == "nba.access"][-1]
    assert record.route == "/api/patients/{patient_id}"
    assert record.status == 200 and record.duration_ms >= 0 and record.db_queries > 0
    line = observability.JsonFormatter().format(record)
    data = json.loads(line)
    assert {"ts", "level", "logger", "msg", "route", "status", "duration_ms", "db_queries"} <= set(
        data
    )
    for value in (patient.patient_id, patient.last_name, patient.first_name):
        assert value not in line


@pytest.mark.parametrize(
    ("raw", "forbidden"),
    [
        ("lookup for jane.doe@example.org failed", "jane.doe@example.org"),
        ("GET /api/patients?q=Gayatri+Saikia HTTP/1.1", "Gayatri"),
        ("opened PAT_00042 and HCP_0007", "PAT_00042"),
        ("GET /invite/Zm9vYmFyYmF6cXV4MTIzNDU2Nzg5MA HTTP/1.1", "Zm9vYmFyYmF6cXV4MTIzNDU2Nzg5MA"),
        ("Authorization: Bearer abc.def.ghi", "abc.def.ghi"),
        ("password=hunter2&next=/", "hunter2"),
        ("session " + "Q" * 43, "Q" * 43),
    ],
)
def test_every_log_line_is_redacted(raw, forbidden):
    record = logging.LogRecord("nba.test", logging.INFO, __file__, 1, raw, None, None)
    observability.RedactFilter().filter(record)
    assert forbidden not in record.getMessage()


def test_uvicorn_style_arguments_are_redacted_too():
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:5000", "GET", "/api/patients?q=Saikia", "1.1", 200),
        None,
    )
    observability.RedactFilter().filter(record)
    assert "Saikia" not in record.getMessage() and record.args == ()


def test_server_errors_are_counted_and_logged_at_error_level(caplog):
    tiny = FastAPI()

    @tiny.get("/api/boom")
    def boom():
        raise RuntimeError("synthetic failure")

    tiny.add_middleware(observability.ObservabilityMiddleware)
    before = observability.METRICS.render()
    caplog.set_level(logging.INFO, logger="nba.access")
    response = TestClient(tiny, raise_server_exceptions=False).get("/api/boom")
    assert response.status_code == 500
    after = observability.METRICS.render()
    assert 'route="/api/boom",status="5xx"' in after and before != after
    assert any(r.levelno == logging.ERROR and r.name == "nba.access" for r in caplog.records)
