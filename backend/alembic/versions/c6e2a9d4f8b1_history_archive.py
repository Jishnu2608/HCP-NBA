"""Protected history archive (audit FULL_AUDIT_v1, P1-02)

- `history_archive`: audit, AI generation and job rows copied unchanged (all columns as JSON,
  original id) under a reset id before a demo rebuild replaces synthetic data
  (app/history.py). Insert-only.
- PostgreSQL only: triggers make `history_archive` append-only (no UPDATE, DELETE or TRUNCATE)
  and refuse TRUNCATE of `audit_log` and DELETE of audit rows that were not archived in the same
  transaction (app/core/history_guard.py). SQLite has no triggers here; the application code is
  the control there.

New table and triggers only; no existing row changes. Downgrade drops the triggers and the
table, and with it any archived history (back the database up first).

Revision ID: c6e2a9d4f8b1
Revises: b4f8d2a6c9e1
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op
from app.core import history_guard

revision: str = "c6e2a9d4f8b1"
down_revision: str | None = "b4f8d2a6c9e1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "history_archive",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("reset_id", sa.String(length=32), nullable=False),
        sa.Column("archived_at", sa.DateTime(), nullable=False),
        sa.Column("table_name", sa.String(length=32), nullable=False),
        sa.Column("original_id", sa.Integer(), nullable=False),
        sa.Column("row", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_history_archive")),
    )
    op.create_index(
        op.f("ix_history_archive_reset_id"), "history_archive", ["reset_id"], unique=False
    )
    op.create_index(
        "ix_history_archive_source", "history_archive", ["table_name", "original_id"], unique=False
    )
    history_guard.install(op.get_bind())


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        for statement in history_guard.DROP_STATEMENTS:
            bind.exec_driver_sql(statement)
    op.drop_index("ix_history_archive_source", table_name="history_archive")
    op.drop_index(op.f("ix_history_archive_reset_id"), table_name="history_archive")
    op.drop_table("history_archive")
