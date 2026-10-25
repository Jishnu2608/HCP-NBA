"""The whole Alembic chain on a real PostgreSQL server (audit FULL_AUDIT_v1, P1-05).

Runs only with NBA_TEST_DATABASE_URL pointing at a PostgreSQL server where the test role may
create databases. Each run creates its own scratch database, so nothing else is touched:
upgrade to head, `alembic check` (models and migrations agree), the history guards exist,
downgrade to base, upgrade again, then the scratch database is dropped.
"""

import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine, make_url, text
from sqlalchemy.pool import NullPool

URL = os.environ.get("NBA_TEST_DATABASE_URL", "")
BACKEND = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.skipif(
    not URL.startswith("postgresql"), reason="needs NBA_TEST_DATABASE_URL (PostgreSQL)"
)


@pytest.fixture
def scratch():
    name = f"nba_t_mig_{uuid.uuid4().hex[:10]}"
    admin = create_engine(URL, poolclass=NullPool, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    url = make_url(URL).set(database=name).render_as_string(hide_password=False)
    yield url
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
    admin.dispose()


def alembic(url: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "alembic", "-x", f"url={url}", *args],
        cwd=BACKEND, capture_output=True, text=True, timeout=600,
    )  # fmt: skip


def test_every_migration_runs_up_and_down_on_postgres(scratch):
    up = alembic(scratch, "upgrade", "head")
    assert up.returncode == 0, up.stderr[-2000:]
    check = alembic(scratch, "check")
    assert check.returncode == 0 and "No new upgrade operations" in check.stdout + check.stderr
    engine = create_engine(scratch, poolclass=NullPool)
    with engine.connect() as conn:
        triggers = set(
            conn.execute(text("SELECT tgname FROM pg_trigger WHERE NOT tgisinternal")).scalars()
        )
    engine.dispose()
    assert {"history_archive_immutable", "audit_log_protected"} <= triggers
    down = alembic(scratch, "downgrade", "base")
    assert down.returncode == 0, down.stderr[-2000:]
    again = alembic(scratch, "upgrade", "head")
    assert again.returncode == 0, again.stderr[-2000:]


def test_a_database_labelled_traditional_is_not_migrated_by_accident(scratch):
    refused = alembic(scratch, "-x", "profile=traditional", "upgrade", "head")
    assert refused.returncode != 0
    assert "traditional" in refused.stdout + refused.stderr
