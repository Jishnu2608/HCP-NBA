"""Patient-reported refills are confirmed by the care team (care audit F-05)

Schema: `medication_fill.confirmed_by_user_id`, `medication_fill.confirmed_at`.

No data step: refills the patient reported before this change keep their source ("patient") and
stay unconfirmed, as they were; a care manager may confirm them. Nothing is rewritten.

Revision ID: d8e4a2c6f1b3
Revises: c7f3a9e2b5d1
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "d8e4a2c6f1b3"
down_revision: str | None = "c7f3a9e2b5d1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("medication_fill") as batch:
        batch.add_column(sa.Column("confirmed_by_user_id", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("confirmed_at", sa.DateTime(), nullable=True))
        batch.create_foreign_key(
            "fk_medication_fill_confirmed_by_user_id_user", "user", ["confirmed_by_user_id"], ["id"]
        )


def downgrade() -> None:
    with op.batch_alter_table("medication_fill") as batch:
        batch.drop_constraint("fk_medication_fill_confirmed_by_user_id_user", type_="foreignkey")
        batch.drop_column("confirmed_at")
        batch.drop_column("confirmed_by_user_id")
