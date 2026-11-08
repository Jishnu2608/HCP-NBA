"""Stored long-term trend (2026-11-08)

`trend_point`: one aggregate figure per kind, key and day, written after each successful
cycle and kept 24 months, so trends can go past the six month-ends computed on request.

Revision ID: a7c9e1b3d5f8
Revises: f3b5d7e9a1c2
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "a7c9e1b3d5f8"
down_revision: str | None = "f3b5d7e9a1c2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "trend_point",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("key", sa.String(64), nullable=False),
        sa.Column("as_of", sa.Date(), nullable=False),
        sa.Column("cycle_id", sa.Integer(), nullable=True),
        sa.Column("rate", sa.Float(), nullable=True),
        sa.Column("n", sa.Integer(), nullable=False),
        sa.Column("suppressed", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["cycle_id"], ["engine_cycle.id"], ondelete="SET NULL",
            name=op.f("fk_trend_point_cycle_id_engine_cycle"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_trend_point")),
        sa.UniqueConstraint("kind", "key", "as_of", name="uq_trend_point_day"),
    )  # fmt: skip
    op.create_index(op.f("ix_trend_point_as_of"), "trend_point", ["as_of"])


def downgrade() -> None:
    op.drop_index(op.f("ix_trend_point_as_of"), "trend_point")
    op.drop_table("trend_point")
