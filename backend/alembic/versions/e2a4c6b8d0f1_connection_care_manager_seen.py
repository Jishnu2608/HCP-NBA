"""Care manager sees new patient-HCP connections (2026-11-08)

`hcp_connection.care_manager_seen_at`: an accepted connection counts on the care manager's
menu until they open the patient. Existing accepted connections are marked seen, so the
upgrade raises no backlog of notices.

Revision ID: e2a4c6b8d0f1
Revises: d8f1b3a5c7e9
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "e2a4c6b8d0f1"
down_revision: str | None = "d8f1b3a5c7e9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("hcp_connection") as batch:
        batch.add_column(sa.Column("care_manager_seen_at", sa.DateTime(), nullable=True))
    op.execute(
        sa.text(
            "UPDATE hcp_connection SET care_manager_seen_at = decided_at "
            "WHERE status = 'accepted' AND decided_at IS NOT NULL"
        )
    )


def downgrade() -> None:
    with op.batch_alter_table("hcp_connection") as batch:
        batch.drop_column("care_manager_seen_at")
