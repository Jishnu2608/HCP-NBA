"""MLR review context and claim-level evidence (BIZ-06)

`content.purpose`, `intended_audience`, `estimated_reach`, `target_all_specialties` (internal
review context) and `content_attachment.kind` ("material" or "evidence"; existing files are
material). Claims (JSON) gain a stable key and the ids of the files supporting them.

Revision ID: b4e8f1a6d2c9
Revises: a2d6e9b4c8f3
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "b4e8f1a6d2c9"
down_revision: str | None = "a2d6e9b4c8f3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("content") as batch:
        batch.add_column(sa.Column("purpose", sa.Text(), nullable=True))
        batch.add_column(sa.Column("intended_audience", sa.String(length=500), nullable=True))
        batch.add_column(sa.Column("estimated_reach", sa.Integer(), nullable=True))
        batch.add_column(
            sa.Column("target_all_specialties", sa.Boolean(), nullable=False, server_default="0")
        )
    with op.batch_alter_table("content_attachment") as batch:
        batch.add_column(
            sa.Column("kind", sa.String(length=16), nullable=False, server_default="material")
        )


def downgrade() -> None:
    with op.batch_alter_table("content_attachment") as batch:
        batch.drop_column("kind")
    with op.batch_alter_table("content") as batch:
        batch.drop_column("target_all_specialties")
        batch.drop_column("estimated_reach")
        batch.drop_column("intended_audience")
        batch.drop_column("purpose")
