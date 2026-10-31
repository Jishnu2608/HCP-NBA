"""Institution settings: enabled domains and data sharing between them

New table `institution_setting` (key, JSON value, the administrator's reason, who and when).
No rows: every domain enabled and no data shared between domains until an administrator
records otherwise (BIZ-03, 2026-10-31).

Revision ID: e7a3c9d2f6b1
Revises: d5f2b8c1e4a7
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "e7a3c9d2f6b1"
down_revision: str | None = "d5f2b8c1e4a7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "institution_setting",
        sa.Column("key", sa.String(length=64), primary_key=True),
        sa.Column("value", sa.JSON(), nullable=False),
        sa.Column("reason", sa.String(length=500), nullable=True),
        sa.Column("updated_by_user_id", sa.Integer(), sa.ForeignKey("user.id"), nullable=True),
        sa.Column("updated_ts", sa.DateTime(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("institution_setting")
