"""Meeting length and the request a task answered (BIZ-01, BIZ-09; 2026-11-08)

`hcp_task.duration_minutes` (null: the default 30) and `hcp_task.answers_task_id` (the HCP
request a meeting or follow-up answered). Existing tasks keep nulls.

Revision ID: b8d0f2a4c6e1
Revises: a7c9e1b3d5f8
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "b8d0f2a4c6e1"
down_revision: str | None = "a7c9e1b3d5f8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("hcp_task") as batch:
        batch.add_column(sa.Column("duration_minutes", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("answers_task_id", sa.Integer(), nullable=True))
        batch.create_foreign_key(
            batch.f("fk_hcp_task_answers_task_id_hcp_task"), "hcp_task", ["answers_task_id"], ["id"]
        )


def downgrade() -> None:
    with op.batch_alter_table("hcp_task") as batch:
        batch.drop_constraint(batch.f("fk_hcp_task_answers_task_id_hcp_task"), type_="foreignkey")
        batch.drop_column("answers_task_id")
        batch.drop_column("duration_minutes")
