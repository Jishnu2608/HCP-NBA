"""Starts the application for load testing on a throwaway PostgreSQL database. Never your data.

    .venv/Scripts/python loadtest/start_load_server.py --workers 1     (from backend/)

Each run:
- drops and recreates the database `nba_load` (only that exact name: anything else is refused),
  migrates it to head, seeds the standard synthetic population (3,000 patients, 300 HCPs, 10 care
  managers, 20 reps), trains the models and runs one cycle;
- generates its own signing secret, passwords and metrics token, written to loadtest/.tmp/
  (git-ignored) for the load script; nothing is printed;
- turns off email, AI, the background worker, rate limits and the demo reset, and serves on
  127.0.0.1:8200 only, with the production password-hashing cost (sign-in is realistic).

Credentials for PostgreSQL come from libpq (pgpass); the admin connection is
NBA_LOAD_ADMIN_URL (default postgresql+psycopg://nba_test@localhost:5432/postgres).
"""

import argparse
import json
import os
import secrets
import subprocess
import sys
from pathlib import Path

from sqlalchemy import create_engine, make_url, text
from sqlalchemy.pool import NullPool

HERE = Path(__file__).resolve().parent
BACKEND = HERE.parent
TMP = HERE / ".tmp"
LOAD_DB = "nba_load"
PORT = os.environ.get("LOAD_PORT", "8200")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--reuse", action="store_true", help="keep the seeded database")
    args = parser.parse_args()

    admin_url = os.environ.get(
        "NBA_LOAD_ADMIN_URL", "postgresql+psycopg://nba_test@localhost:5432/postgres"
    )
    target = make_url(admin_url).set(database=LOAD_DB)
    if target.database != LOAD_DB:  # pragma: no cover - guard against edits
        raise SystemExit("load tests run only on the nba_load database")
    url = target.render_as_string(hide_password=False)
    TMP.mkdir(exist_ok=True)
    creds_file = TMP / "credentials.json"
    creds = json.loads(creds_file.read_text()) if args.reuse and creds_file.exists() else {
        "admin_password": f"Ld-{secrets.token_urlsafe(12)}9",
        "demo_password": f"Ld-{secrets.token_urlsafe(12)}8",
        "jwt_secret": secrets.token_urlsafe(48),
        "metrics_token": secrets.token_urlsafe(24),
    }  # fmt: skip
    creds |= {"base_url": f"http://127.0.0.1:{PORT}", "admin_email": "admin@admin.com"}
    env = {
        **os.environ,
        "NBA_DATABASE_URL": url,
        "NBA_DATABASE_PROFILE": "ai",
        "NBA_ENVIRONMENT": "local",
        "NBA_JWT_SECRET": creds["jwt_secret"],
        "NBA_ADMIN_EMAIL": creds["admin_email"],
        "NBA_ADMIN_PASSWORD": creds["admin_password"],
        "NBA_DEMO_PASSWORD": creds["demo_password"],
        "NBA_METRICS_TOKEN": creds["metrics_token"],
        "NBA_SMTP_HOST": "",
        "NBA_AI_PROVIDER": "off",
        "NBA_WORKER_MODE": "off",
        "NBA_RATE_LIMIT_ENABLED": "false",
        "NBA_DEMO_RESET_ENABLED": "false",
        "NBA_LOG_LEVEL": "WARNING",
        "NBA_MODEL_DIR": str(TMP / "models"),
    }
    if not args.reuse:
        admin = create_engine(admin_url, poolclass=NullPool, isolation_level="AUTOCOMMIT")
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{LOAD_DB}" WITH (FORCE)'))
            conn.execute(text(f'CREATE DATABASE "{LOAD_DB}"'))
        admin.dispose()
        for step in (
            [sys.executable, "-m", "alembic", "-x", f"url={url}", "upgrade", "head"],
            [sys.executable, "-m", "app.datagen"],
            [sys.executable, "-m", "app.cycle", "--retrain"],
        ):
            done = subprocess.run(
                step, cwd=BACKEND, env=env, capture_output=True, text=True, check=False
            )
            if done.returncode != 0:
                sys.stderr.write("load setup failed: " + done.stderr[-1500:])
                return done.returncode
    creds_file.write_text(json.dumps(creds), encoding="utf-8")
    server = [
        sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", PORT,
        "--workers", str(args.workers), "--no-access-log", "--no-proxy-headers",
        "--log-level", "warning",
    ]  # fmt: skip
    return subprocess.call(server, cwd=BACKEND, env=env)


if __name__ == "__main__":
    sys.exit(main())
