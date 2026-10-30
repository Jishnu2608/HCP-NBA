"""HCP contact preferences (owner decision 2026-10-30)

New table `hcp_contact_preference` only: one row per recorded change, never edited. No existing
table or row changes; with nothing recorded the jurisdiction default applies (nba/gates.py).

Revision ID: a4c8e2f6b9d1
Revises: f2b7c4e9a1d3
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "a4c8e2f6b9d1"
down_revision: str | None = "f2b7c4e9a1d3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "hcp_contact_preference",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("hcp_id", sa.String(length=16), sa.ForeignKey("hcp.hcp_id"), nullable=False),
        sa.Column("channel", sa.String(length=16), nullable=True),
        sa.Column("granted", sa.Boolean(), nullable=False),
        sa.Column("previous_granted", sa.Boolean(), nullable=True),
        sa.Column("source", sa.String(length=24), nullable=False),
        sa.Column("recorded_by_user_id", sa.Integer(), sa.ForeignKey("user.id"), nullable=False),
        sa.Column("recorded_at", sa.DateTime(), nullable=False),
        sa.Column("statement", sa.String(length=500), nullable=True),
        sqlite_autoincrement=True,
    )
    op.create_index(
        "ix_hcp_contact_preference_hcp", "hcp_contact_preference", ["hcp_id", "recorded_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_hcp_contact_preference_hcp", table_name="hcp_contact_preference")
    op.drop_table("hcp_contact_preference")
