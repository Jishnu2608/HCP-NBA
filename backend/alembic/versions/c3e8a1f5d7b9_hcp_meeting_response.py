"""HCP meeting response: an HCP accepts or declines a meeting their representative booked

`hcp_task.hcp_response` ("accepted", "declined"; None while waiting), `hcp_responded_at` and
`hcp_response_note` (BIZ-01, 2026-10-31).

Revision ID: c3e8a1f5d7b9
Revises: b7d1f3a9c5e2
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "c3e8a1f5d7b9"
down_revision: str | None = "b7d1f3a9c5e2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("hcp_task") as batch:
        batch.add_column(sa.Column("hcp_response", sa.String(length=16), nullable=True))
        batch.add_column(sa.Column("hcp_responded_at", sa.DateTime(), nullable=True))
        batch.add_column(sa.Column("hcp_response_note", sa.String(length=500), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("hcp_task") as batch:
        batch.drop_column("hcp_response_note")
        batch.drop_column("hcp_responded_at")
        batch.drop_column("hcp_response")
