"""The backup tool used before a demo reset: SQLite copies that verify, and PostgreSQL dumps whose
password never appears on a command line."""

import secrets as secrets_module
import sqlite3
import subprocess

from sqlalchemy.orm import sessionmaker

from app import backup
from app.core.db import make_engine


def test_an_in_memory_database_has_nothing_to_back_up(monkeypatch):
    # conftest replaces before_reset in every test; take the real one back for this test.
    import importlib

    real = importlib.reload(backup).before_reset
    db = sessionmaker(bind=make_engine("sqlite://"))()
    assert real(db) is None
    db.close()


def test_a_sqlite_backup_is_a_verified_copy(tmp_path, monkeypatch):
    monkeypatch.setattr(backup, "BACKUP_DIR", tmp_path / "backups")
    source = tmp_path / "live.db"
    with sqlite3.connect(source) as conn:
        conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
        conn.executemany("INSERT INTO t (v) VALUES (?)", [("a",), ("b",)])
    copy = backup.create(f"sqlite:///{source.as_posix()}")
    result = backup.verify_sqlite(copy)
    assert result["integrity"] == "ok" and result["rows"]["t"] == 2
    assert copy.parent == tmp_path / "backups"


def test_a_postgres_password_travels_in_the_environment_only(tmp_path, monkeypatch):
    monkeypatch.setattr(backup, "BACKUP_DIR", tmp_path)
    monkeypatch.setattr(backup, "_pg_tool", lambda name: name)
    seen = {}

    def fake_run(args, check, env):
        seen["args"], seen["env"] = args, env
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    secret = f"t{secrets_module.token_urlsafe(12)}"  # generated per run
    backup.create(f"postgresql+psycopg://appuser:{secret}@db.internal:5432/nba")
    assert secret not in " ".join(seen["args"])
    assert seen["env"]["PGPASSWORD"] == secret
    assert "--no-password" in seen["args"] and "appuser" in seen["args"]


def test_without_a_password_in_the_url_libpq_sources_are_used(tmp_path, monkeypatch):
    monkeypatch.setattr(backup, "BACKUP_DIR", tmp_path)
    monkeypatch.setattr(backup, "_pg_tool", lambda name: name)
    monkeypatch.delenv("PGPASSWORD", raising=False)
    seen = {}
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda args, check, env: seen.update(env=env) or subprocess.CompletedProcess(args, 0),
    )
    backup.create("postgresql+psycopg://appuser@db.internal:5432/nba")
    assert "PGPASSWORD" not in seen["env"]
