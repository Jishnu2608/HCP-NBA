"""Starts the application for browser tests on a throwaway database. Never touches your data.

Run by Playwright (playwright.config.ts > webServer) with the backend's Python:

    backend/.venv/Scripts/python frontend/e2e/start_server.py

Each run:
- creates a new SQLite file under frontend/e2e/.tmp/ (git-ignored), migrated to head and filled
  with a small synthetic population, models trained and one cycle run;
- generates its own signing secret and passwords and writes the passwords to
  frontend/e2e/.tmp/credentials.json (git-ignored) for the tests to read; nothing is printed;
- turns email off and rate limits off, so no message leaves the machine;
- turns AI off unless the run opts in with E2E_AI=1 (see `ai_settings`);
- serves the built frontend and the API on 127.0.0.1:8100 (loopback only).

Environment variables override the project's .env, so the configured database (PostgreSQL),
mail server and secrets of a normal run are never used here.
"""

import json
import os
import secrets
import shutil
import subprocess
import sys
from pathlib import Path

E2E = Path(__file__).resolve().parent
ROOT = E2E.parents[1]
BACKEND = ROOT / "backend"
TMP = E2E / ".tmp"
PORT = os.environ.get("E2E_PORT", "8100")
PYTHON = sys.executable


def ai_settings() -> dict[str, str]:
    """AI stays off unless the run opts in. With E2E_AI=1 the caller's NBA_AI_PROVIDER is
    respected and must name a provider (never a silent fallback), and every AI operation runs
    in prototype mode unless NBA_AI_OPERATION_MODES says otherwise. The other NBA_AI_* settings
    (model, address, timeout) pass through from the environment. For example, with Ollama
    serving the configured model on this machine:

        E2E_AI=1 NBA_AI_PROVIDER=ollama npx playwright test
    """
    if os.environ.get("E2E_AI") != "1":
        # Off, and every operation in template mode whatever the project's .env says (a
        # Case Brief mode there would otherwise offer generation on a server without AI).
        return {
            "NBA_AI_PROVIDER": "off",
            "NBA_AI_OPERATION_MODES": json.dumps(dict.fromkeys(AI_OPERATIONS, "template")),
            "NBA_AI_CASE_BRIEF_MODE": "template",
        }
    provider = os.environ.get("NBA_AI_PROVIDER", "").strip().lower()
    if not provider or provider == "off":
        raise SystemExit("E2E_AI=1 needs NBA_AI_PROVIDER (for example ollama)")
    modes = os.environ.get("NBA_AI_OPERATION_MODES") or json.dumps(
        {op: "prototype" for op in AI_OPERATIONS}
    )
    return {"NBA_AI_PROVIDER": provider, "NBA_AI_OPERATION_MODES": modes}


AI_OPERATIONS = (
    "case_brief", "decision_trace", "hcp_decision_trace", "engagement_brief", "queue_brief",
    "cycle_time", "compliance_summary",
)  # fmt: skip


def main() -> int:
    # Start from nothing: this run's database, passwords, models and saved sessions. Reports and
    # the fingerprint files of the Playwright run itself are left alone.
    TMP.mkdir(parents=True, exist_ok=True)
    for leftover in ("models", "auth"):
        shutil.rmtree(TMP / leftover, ignore_errors=True)
    for leftover in TMP.glob("e2e.db*"):
        leftover.unlink()
    (TMP / "credentials.json").unlink(missing_ok=True)
    database = TMP / "e2e.db"
    credentials = {
        "admin_email": "admin@admin.com",
        "admin_password": f"E2e-{secrets.token_urlsafe(12)}9",
        "demo_password": f"E2e-{secrets.token_urlsafe(12)}8",
        "demo_domain": "nba.demo",
        "base_url": f"http://127.0.0.1:{PORT}",
    }
    env = {
        **os.environ,
        "NBA_DATABASE_URL": f"sqlite:///{database.as_posix()}",
        "NBA_DATABASE_PROFILE": "",
        "NBA_ENVIRONMENT": "local",
        "NBA_JWT_SECRET": secrets.token_urlsafe(48),
        "NBA_ADMIN_EMAIL": credentials["admin_email"],
        "NBA_ADMIN_PASSWORD": credentials["admin_password"],
        "NBA_DEMO_PASSWORD": credentials["demo_password"],
        "NBA_SEED_DEMO_ACCOUNTS": "true",
        "NBA_DEMO_MODE": "true",
        "NBA_SMTP_HOST": "",
        "NBA_RATE_LIMIT_ENABLED": "false",
        "NBA_DEMO_RESET_ENABLED": "true",
        **ai_settings(),
        "NBA_WORKER_MODE": "embedded",
        "NBA_PASSWORD_HASH_LOG_N": "12",
        "NBA_PUBLIC_BASE_URL": credentials["base_url"],
        "NBA_MODEL_DIR": str(TMP / "models"),
    }
    # Create the file empty so alembic migrates it (the app refuses a missing file).
    database.touch()
    steps = [
        [PYTHON, "-m", "alembic", "upgrade", "head"],
        [PYTHON, "-m", "app.datagen", "--patients", "300", "--hcps", "40"],
        [PYTHON, "-m", "app.cycle", "--retrain"],
    ]
    for step in steps:
        done = subprocess.run(
            step, cwd=BACKEND, env=env, capture_output=True, text=True, check=False
        )
        if done.returncode != 0:
            sys.stderr.write(
                f"e2e setup step failed: {' '.join(step[1:4])}\n{done.stderr[-2000:]}\n"
            )
            return done.returncode
    # MLR reviewers are never seeded: invite the first one through the operator path; the tests
    # accept the invitation in the browser.
    reviewer = "reviewer.e2e@example.org"
    boot = subprocess.run(
        [PYTHON, "-m", "app.auth.bootstrap_compliance", reviewer],
        cwd=BACKEND, env=env, capture_output=True, text=True, check=False,
    )  # fmt: skip
    links = [w for w in boot.stdout.split() if "/invite/" in w]
    if boot.returncode != 0 or not links:
        sys.stderr.write(
            "e2e reviewer invitation failed: " + boot.stdout[-500:] + boot.stderr[-500:]
        )
        return boot.returncode or 1
    credentials |= {
        "reviewer_email": reviewer,
        "reviewer_password": f"E2e-{secrets.token_urlsafe(12)}7",
        "reviewer_invite": links[0],
        # A second reviewer, invited by the first in the browser setup, so content four-eyes
        # (BIZ-12: whoever wrote a version never approves it) can be exercised.
        "reviewer2_email": "reviewer2.e2e@example.org",
        "reviewer2_password": f"E2e-{secrets.token_urlsafe(12)}7",
        # A third reviewer: approval needs medical, legal and regulatory sign-offs by three
        # different people (Master_Build rule 78).
        "reviewer3_email": "reviewer3.e2e@example.org",
        "reviewer3_password": f"E2e-{secrets.token_urlsafe(12)}7",
        # Where this run's data lives: the tests refuse destructive steps unless it is here.
        "db_path": str(database.resolve()),
    }
    (TMP / "credentials.json").write_text(json.dumps(credentials), encoding="utf-8")
    server = [PYTHON, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", PORT,
              "--no-proxy-headers", "--log-level", "warning"]  # fmt: skip
    return subprocess.call(server, cwd=BACKEND, env=env)


if __name__ == "__main__":
    sys.exit(main())
