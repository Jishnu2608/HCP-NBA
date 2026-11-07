"""MLR approval validity precedence and the behaviour-based HCP score (product enhancements
F4, F6)

Schema:
- `product.approval_valid_days`: how long approvals of the product's material last;
- `content.approval_valid_days`: a version's own validity, set by MLR before deciding;
- `content.approval_policy`: what an approval applied ({days, source}), never recomputed;
- `hcp.value_basis`: how the behaviour-based HCP score was derived (version, window, evidence).

No data step: existing approvals keep their end dates; the global default stays 730 days.
The HCP score is recomputed by the next engine cycle.

Revision ID: d5a9e3b7c2f8
Revises: c8d4e6a2f1b7
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "d5a9e3b7c2f8"
down_revision: str | None = "c8d4e6a2f1b7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("product") as batch:
        batch.add_column(sa.Column("approval_valid_days", sa.Integer(), nullable=True))
    with op.batch_alter_table("content") as batch:
        batch.add_column(sa.Column("approval_valid_days", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("approval_policy", sa.JSON(none_as_null=True), nullable=True))
    with op.batch_alter_table("hcp") as batch:
        batch.add_column(sa.Column("value_basis", sa.JSON(none_as_null=True), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("hcp") as batch:
        batch.drop_column("value_basis")
    with op.batch_alter_table("content") as batch:
        batch.drop_column("approval_policy")
        batch.drop_column("approval_valid_days")
    with op.batch_alter_table("product") as batch:
        batch.drop_column("approval_valid_days")
