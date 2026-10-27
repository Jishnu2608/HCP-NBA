"""The HCP found for a condition ("Find HCP" in care management)

- `patient_condition.routed_hcp_id`: nullable, references `hcp`. Set when the care manager
  routes a condition to an HCP; while that HCP is on the patient's care team the condition is
  not routed again.

New nullable column only; no existing row changes. Downgrade drops the column.

Revision ID: d8a3f1c5e7b2
Revises: c6e2a9d4f8b1
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "d8a3f1c5e7b2"
down_revision: str | None = "c6e2a9d4f8b1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("patient_condition") as batch:
        batch.add_column(sa.Column("routed_hcp_id", sa.String(length=16), nullable=True))
        batch.create_foreign_key(
            op.f("fk_patient_condition_routed_hcp_id_hcp"), "hcp", ["routed_hcp_id"], ["hcp_id"]
        )


def downgrade() -> None:
    with op.batch_alter_table("patient_condition") as batch:
        batch.drop_constraint(op.f("fk_patient_condition_routed_hcp_id_hcp"), type_="foreignkey")
        batch.drop_column("routed_hcp_id")
