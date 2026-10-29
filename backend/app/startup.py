"""Start-up upkeep and readiness.

`run(db)` is the idempotent upkeep every instance used to do on its own at start: the fixed
administrator account, expired sessions and codes, record backfills, adherence as of today. It
creates no table and changes no schema. The web process runs it at start-up (unless
NBA_STARTUP_MAINTENANCE=false); on PostgreSQL an advisory lock lets one of several instances
starting together do it while the others skip. A deployment can instead run it as a one-off job:

    python -m app.startup

`readiness(db)` answers whether this instance can serve: the database answers and its schema is
at the revision this code expects.
"""

import logging
import sys
from functools import lru_cache
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.auth.service import ensure_system_admin, retire_seeded_reviewers
from app.clinical import activity
from app.clinical.hcps import separate_real_hcps
from app.clinical.records import adopt_unassigned, separate_real_patients
from app.core.db import startup_lock
from app.maintenance import purge_expired
from app.pipeline import refresh_real_patients

log = logging.getLogger("nba.startup")
ALEMBIC_DIR = Path(__file__).resolve().parents[1] / "alembic"
# The traditional database is deliberately kept at the revision before the AI tables
# (Master_Build rule 68); it is current there, or at head if it was ever migrated on purpose.
TRADITIONAL_REVISION = "a7d2e9c4b1f6"


def run(db: Session) -> bool:
    """Runs the upkeep and commits. False when another instance holds the lock (skipped)."""
    if not startup_lock(db):
        return False
    ensure_system_admin(db)
    # Seeded reviewer accounts from before Compliance became invitation-only (rule 49).
    retire_seeded_reviewers(db)
    purge_expired(db)
    # Accounts that registered before patient records were separated from the demo population
    # get their own empty record (idempotent).
    separate_real_patients(db)
    separate_real_hcps(db)
    # Records that existed before activity was tracked get it from their history.
    activity.backfill(db)
    # Real patients still waiting for a care manager get one if any is active.
    adopt_unassigned(db)
    # Real patients' adherence is as of today, never a stale or future-dated figure.
    refresh_real_patients(db)
    db.commit()
    return True


@lru_cache(maxsize=1)
def expected_heads() -> frozenset[str]:
    """The Alembic head revision(s) this code base ships."""
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    config = Config()
    config.set_main_option("script_location", str(ALEMBIC_DIR))
    return frozenset(ScriptDirectory.from_config(config).get_heads())


def readiness(db: Session) -> dict:
    """{"ready": bool, "database": "ok"|"unavailable", "schema": "current"|"behind"|...}.
    No URL, host, revision id or error text: only states."""
    from app.core.config import get_settings

    settings = get_settings()
    out = {"ready": False, "database": "unavailable", "schema": "unknown",
           "backend": settings.database_backend, "profile": settings.database_label}  # fmt: skip
    try:
        db.execute(text("SELECT 1"))
        out["database"] = "ok"
        revision = db.execute(text("SELECT version_num FROM alembic_version")).scalar()
    except SQLAlchemyError:
        db.rollback()
        return out
    accepted = set(expected_heads())
    if settings.database_label == "traditional":
        accepted.add(TRADITIONAL_REVISION)
    if revision is None:
        out["schema"] = "unknown"
    else:
        out["schema"] = "current" if revision in accepted else "behind"
    out["ready"] = out["schema"] == "current"
    return out


def main() -> int:
    from app.core.db import SessionLocal

    with SessionLocal() as db:
        ran = run(db)
    print("Start-up upkeep done." if ran else "Another instance holds the upkeep lock; skipped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
