"""Separate medical, legal and regulatory MLR sign-off (Master_Build rule 78)

Schema:
- `mlr_qualification`: which disciplines a Compliance reviewer may sign off (an assignment by an
  administrator; the role is unchanged);
- `content_signoff`: one discipline's sign-off on one submitted version.

Data step: every active Compliance account is qualified for all three disciplines, granted now
by the system, so approval keeps working the day this ships. Approval still needs three
different people (one per discipline); an administrator narrows the qualifications afterwards.

Revision ID: f9c2d7a4e1b6
Revises: e1a7c3f9b2d4
"""

from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa

from alembic import op

revision: str = "f9c2d7a4e1b6"
down_revision: str | None = "e1a7c3f9b2d4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DISCIPLINES = ("medical", "legal", "regulatory")


def upgrade() -> None:
    op.create_table(
        "mlr_qualification",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("discipline", sa.String(length=16), nullable=False),
        sa.Column("granted_by_user_id", sa.Integer(), nullable=True),
        sa.Column("granted_at", sa.DateTime(), nullable=False),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
        sa.Column("revoked_by_user_id", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"]),
        sa.ForeignKeyConstraint(["granted_by_user_id"], ["user.id"]),
        sa.ForeignKeyConstraint(["revoked_by_user_id"], ["user.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "discipline"),
    )
    op.create_index(
        op.f("ix_mlr_qualification_user_id"), "mlr_qualification", ["user_id"], unique=False
    )
    op.create_table(
        "content_signoff",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("content_id", sa.String(length=16), nullable=False),
        sa.Column("content_version", sa.Integer(), nullable=False),
        sa.Column("discipline", sa.String(length=16), nullable=False),
        sa.Column("reviewer_user_id", sa.Integer(), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("signed_at", sa.DateTime(), nullable=False),
        sa.Column("voided_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(["content_id"], ["content.content_id"]),
        sa.ForeignKeyConstraint(["reviewer_user_id"], ["user.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_content_signoff_content_id"), "content_signoff", ["content_id"], unique=False
    )
    bind = op.get_bind()
    users = bind.execute(
        sa.text("SELECT id FROM \"user\" WHERE role = 'compliance' AND status = 'active'")
    ).scalars()
    now = datetime.now(UTC).replace(tzinfo=None)
    qual = sa.table(
        "mlr_qualification",
        sa.column("user_id", sa.Integer),
        sa.column("discipline", sa.String),
        sa.column("granted_at", sa.DateTime),
    )
    rows = [
        {"user_id": u, "discipline": d, "granted_at": now} for u in list(users) for d in DISCIPLINES
    ]
    if rows:
        bind.execute(qual.insert(), rows)


def downgrade() -> None:
    op.drop_index(op.f("ix_content_signoff_content_id"), table_name="content_signoff")
    op.drop_table("content_signoff")
    op.drop_index(op.f("ix_mlr_qualification_user_id"), table_name="mlr_qualification")
    op.drop_table("mlr_qualification")
