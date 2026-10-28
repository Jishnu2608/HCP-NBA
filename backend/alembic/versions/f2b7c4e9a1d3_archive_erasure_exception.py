"""Account erasure reaches archived audit copies

- PostgreSQL only: the `history_archive` trigger function now lets a transaction that erases
  a patient account (transaction-local flag `nba.erasure`, set by
  `history_guard.allow_erasure`) anonymise archived rows in place. DELETE and TRUNCATE stay
  refused, and UPDATE stays refused everywhere else (app/core/history_guard.py).
- SQLite has no triggers here; nothing changes there.

No table or row changes. Downgrade restores the strict function.

Revision ID: f2b7c4e9a1d3
Revises: d8a3f1c5e7b2
"""

from collections.abc import Sequence

from alembic import op
from app.core import history_guard

revision: str = "f2b7c4e9a1d3"
down_revision: str | None = "d8a3f1c5e7b2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        bind.exec_driver_sql(history_guard.ARCHIVE_FUNCTION)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        bind.exec_driver_sql(history_guard.STRICT_ARCHIVE_FUNCTION)
