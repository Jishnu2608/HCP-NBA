"""Mobile API: session client kind and idempotency records

`user_session.client` ("web" or "mobile"; existing rows become "web") and the new table
`idempotency_record` (answers to create requests sent with an Idempotency-Key, kept a day).

Revision ID: b7d1f3a9c5e2
Revises: a4c8e2f6b9d1
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "b7d1f3a9c5e2"
down_revision: str | None = "a4c8e2f6b9d1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("user_session") as batch:
        batch.add_column(
            sa.Column("client", sa.String(length=8), nullable=False, server_default="web")
        )
    op.create_table(
        "idempotency_record",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("scope_hash", sa.String(length=64), nullable=False),
        sa.Column("key", sa.String(length=128), nullable=False),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("user.id"), nullable=True),
        sa.Column("method", sa.String(length=8), nullable=False),
        sa.Column("path", sa.String(length=255), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column("status_code", sa.Integer(), nullable=True),
        sa.Column("response_body", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.UniqueConstraint("scope_hash", "key", name="uq_idempotency_record_scope_key"),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_idempotency_record_user_id", "idempotency_record", ["user_id"])
    op.create_index("ix_idempotency_record_created_at", "idempotency_record", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_idempotency_record_created_at", table_name="idempotency_record")
    op.drop_index("ix_idempotency_record_user_id", table_name="idempotency_record")
    op.drop_table("idempotency_record")
    with op.batch_alter_table("user_session") as batch:
        batch.drop_column("client")
