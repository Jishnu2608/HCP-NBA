"""Database selection, readiness, start-up upkeep and model files fail safe (audit P1-04, P1-05).

- Outside a local run only PostgreSQL is accepted: no SQLite file, no silent fallback.
- A profile names which database a PostgreSQL URL is (guards and labels), never another engine.
- /api/ready reports database and schema state, and 503 when either is wrong, without details.
- An unreachable database is reported as unavailable, never replaced by another one.
- Model files are used only when they match the SHA-256 recorded at training.
"""

import os

import joblib
import pytest
from conftest import ApiClient, new_session
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from app import startup
from app.core.config import Settings
from app.core.db import get_db, make_engine, startup_lock
from app.main import app

PG = "postgresql+psycopg://app@db.example.internal:5432/nba"


def settings(**kw) -> Settings:
    return Settings(_env_file=None, **kw)


@pytest.mark.parametrize("environment", ["production", "container", "staging"])
def test_outside_a_local_run_sqlite_is_refused(environment):
    with pytest.raises(ValidationError, match="PostgreSQL"):
        settings(environment=environment)  # no URL: would have meant a local SQLite file
    with pytest.raises(ValidationError, match="PostgreSQL"):
        settings(
            environment=environment, database_url="sqlite:///somewhere.db", database_profile=""
        )
    with pytest.raises(ValidationError, match="PostgreSQL"):
        settings(environment=environment, database_profile="ai")


def test_postgres_with_a_profile_keeps_the_url_and_labels_it():
    s = settings(environment="production", database_url=PG, database_profile="ai")
    assert s.database_url == PG and s.database_label == "ai" and s.database_backend == "postgresql"


@pytest.mark.parametrize(
    ("kw", "match"),
    [
        ({"database_url": "sqlite:///x.db", "database_profile": "ai"}, "not both"),
        ({"database_url": PG, "database_profile": "reporting"}, "must be one of"),
        ({"database_profile": "nonsense"}, "must be one of"),
    ],
)
def test_ambiguous_database_settings_are_refused(kw, match):
    with pytest.raises(ValidationError, match=match):
        settings(**kw)


def test_postgres_sessions_run_in_utc(monkeypatch):
    from app.core import db as core_db

    seen = {}
    monkeypatch.setattr(core_db, "create_engine", lambda url, **kw: seen.update(kw) or object())
    core_db.make_engine(PG, pool_pre_ping=True)
    assert "-c timezone=UTC" in seen["connect_args"]["options"]
    assert seen["pool_pre_ping"] is True


@pytest.mark.skipif(
    not os.environ.get("NBA_TEST_DATABASE_URL", "").startswith("postgresql"),
    reason="needs a PostgreSQL server",
)
def test_a_real_postgres_session_reports_utc():
    db = new_session()
    assert db.scalar(text("SHOW timezone")) == "UTC"
    db.close()


# --- Readiness ---------------------------------------------------------------------------


@pytest.fixture
def client(db):
    app.dependency_overrides[get_db] = lambda: db
    yield ApiClient(app)
    app.dependency_overrides.clear()


@pytest.mark.parametrize("profile", ["ai", "traditional"])
def test_ready_is_503_until_the_schema_is_at_this_code_s_revision(client, db, profile, monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "database_profile", profile)
    response = client.get("/api/ready")
    assert response.status_code == 503
    assert response.json()["database"] == "ok" and response.json()["schema"] == "unknown"
    db.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)"))
    db.execute(text("INSERT INTO alembic_version VALUES ('0000old')"))
    db.commit()
    behind = client.get("/api/ready")
    assert behind.status_code == 503 and behind.json()["schema"] == "behind"
    (head,) = startup.expected_heads()
    db.execute(text("UPDATE alembic_version SET version_num = :v"), {"v": head})
    db.commit()
    ready = client.get("/api/ready").json()
    assert ready["ready"] is True and ready["schema"] == "current"
    assert ready["profile"] == profile
    assert set(ready) == {"ready", "database", "schema", "backend", "profile"}  # no URL or host
    # The traditional database's own revision counts as current for it, and only for it.
    db.execute(text("UPDATE alembic_version SET version_num = :v"),
               {"v": startup.TRADITIONAL_REVISION})  # fmt: skip
    db.commit()
    expected = 200 if profile == "traditional" else 503
    assert client.get("/api/ready").status_code == expected


def test_liveness_needs_no_database(client):
    assert client.get("/api/health").json() == {"status": "ok"}


def test_an_unreachable_database_is_reported_never_replaced():
    engine = make_engine(
        "postgresql+psycopg://nobody@127.0.0.1:9/none", connect_args={"connect_timeout": 2}
    )
    db = sessionmaker(bind=engine)()
    state = startup.readiness(db)
    assert state["ready"] is False and state["database"] == "unavailable"
    db.close()


# --- Start-up upkeep ----------------------------------------------------------------------


def test_start_up_upkeep_runs_and_is_idempotent(db):
    from app.datagen.generate import GenConfig, generate

    generate(db, GenConfig(seed=93, n_patients=40, n_hcps=12, n_reps=1, n_care_managers=1))
    assert startup.run(db) is True
    assert startup.run(db) is True


@pytest.mark.skipif(
    not os.environ.get("NBA_TEST_DATABASE_URL", "").startswith("postgresql"),
    reason="advisory locks exist on PostgreSQL only",
)
def test_only_one_instance_runs_start_up_upkeep_at_a_time():
    first = new_session()
    second = sessionmaker(bind=first.get_bind())()
    assert startup_lock(first) is True  # held until `first` ends its transaction
    assert startup_lock(second) is False
    first.rollback()
    assert startup_lock(second) is True
    second.rollback()
    first.close()
    second.close()


# --- Model files ---------------------------------------------------------------------------


def test_a_model_file_that_changed_since_training_is_never_loaded(db, tmp_path, monkeypatch):
    from app.models import ModelVersion
    from app.scoring import propensity

    monkeypatch.setattr(propensity, "MODEL_DIR", tmp_path)
    path = tmp_path / "patient_fill_v1.joblib"
    joblib.dump({"model": "original"}, path)
    good = propensity._sha256(path)
    row = ModelVersion(name="patient_fill", version=1, algorithm="lr", as_of_date="2026-01-01",
                       metrics={"artifact_sha256": good}, features=[],
                       artifact_path="/some/other/machine/patient_fill_v1.joblib")  # fmt: skip
    row.as_of_date = __import__("datetime").date(2026, 1, 1)
    db.add(row)
    db.flush()
    # The recorded absolute path is from another machine: found by name in this MODEL_DIR.
    assert propensity.load_active(db, "patient_fill") == {"model": "original"}
    joblib.dump({"model": "tampered"}, path)
    assert propensity.load_active(db, "patient_fill") is None
