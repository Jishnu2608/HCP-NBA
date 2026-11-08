"""Invitation account conflict (owner decision 2026-11-08)

A professional invitation to an email that already has a patient account stays refused: the
inviter sees the ordinary answer, no email is sent, and administrators are notified until one
acknowledges it. Three nullable columns on `invitation`; no data change.

Revision ID: d8f1b3a5c7e9
Revises: c4e9a2d7f3b1
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "d8f1b3a5c7e9"
down_revision: str | None = "c4e9a2d7f3b1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("invitation") as batch:
        batch.add_column(sa.Column("account_conflict_at", sa.DateTime(), nullable=True))
        batch.add_column(sa.Column("conflict_acknowledged_at", sa.DateTime(), nullable=True))
        batch.add_column(sa.Column("conflict_acknowledged_by_user_id", sa.Integer(), nullable=True))
        batch.create_foreign_key(
            batch.f("fk_invitation_conflict_acknowledged_by_user_id_user"),
            "user", ["conflict_acknowledged_by_user_id"], ["id"],
        )  # fmt: skip


def downgrade() -> None:
    with op.batch_alter_table("invitation") as batch:
        batch.drop_constraint(
            batch.f("fk_invitation_conflict_acknowledged_by_user_id_user"), type_="foreignkey"
        )
        batch.drop_column("conflict_acknowledged_by_user_id")
        batch.drop_column("conflict_acknowledged_at")
        batch.drop_column("account_conflict_at")
