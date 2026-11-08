"""Data steward decisions on unmatched upstream records (2026-11-08)

`match_decision`: one decision (accepted onto a candidate, or rejected) per upstream record,
for HCP and patient matching. Profiles are never edited.

Revision ID: f3b5d7e9a1c2
Revises: e2a4c6b8d0f1
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "f3b5d7e9a1c2"
down_revision: str | None = "e2a4c6b8d0f1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "match_decision",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("domain", sa.String(8), nullable=False),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("source_key", sa.String(32), nullable=False),
        sa.Column("decision", sa.String(16), nullable=False),
        sa.Column("target_id", sa.String(16), nullable=True),
        sa.Column("decided_by_user_id", sa.Integer(), nullable=False),
        sa.Column("decided_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["decided_by_user_id"], ["user.id"],
            name=op.f("fk_match_decision_decided_by_user_id_user"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_match_decision")),
        sa.UniqueConstraint("domain", "source", "source_key", name="uq_match_decision_record"),
    )  # fmt: skip


def downgrade() -> None:
    op.drop_table("match_decision")
