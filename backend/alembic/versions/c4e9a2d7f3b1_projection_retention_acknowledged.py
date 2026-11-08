"""Projection retention acknowledgement (F10, phase 6)

Schema: `simulation_run.retention_acknowledged_at`, when an administrator last chose to keep a
projection after a retention reminder. A reminder shows until then. No data step.

Revision ID: c4e9a2d7f3b1
Revises: b6d2f4a8c1e9
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "c4e9a2d7f3b1"
down_revision: str | None = "b6d2f4a8c1e9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("simulation_run", schema=None) as batch_op:
        batch_op.add_column(sa.Column("retention_acknowledged_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("simulation_run", schema=None) as batch_op:
        batch_op.drop_column("retention_acknowledged_at")
