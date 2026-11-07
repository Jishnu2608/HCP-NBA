"""HCP location for routing and the specialty catalogue (product enhancements F1, F5)

Schema:
- `hcp.remote_care`, `hcp.remote_countries`: an HCP serves patients outside their practice
  country only when they say so, for the countries they name;
- `hcp.location_status`: synthetic, missing, confirmed (entered by the HCP) or verified (checked
  by an administrator);
- `specialty`: the administrator-managed specialty catalogue.

Data step: the four specialties that were in code are seeded with their labels. Synthetic HCPs
keep their generated country (US) and are marked synthetic; an invited HCP who entered a country
at acceptance is marked confirmed, one without a country missing. Nobody gets a country or a
remote-care area they did not have.

Revision ID: c8d4e6a2f1b7
Revises: f9c2d7a4e1b6
"""

from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa

from alembic import op

revision: str = "c8d4e6a2f1b7"
down_revision: str | None = "f9c2d7a4e1b6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SEED = (
    ("Cardiovascular Disease", "Cardiology"),
    ("Endocrinology", "Endocrinology"),
    ("Family Medicine", "Family Medicine"),
    ("Internal Medicine", "Internal Medicine (general medicine)"),
)


def upgrade() -> None:
    with op.batch_alter_table("hcp") as batch:
        batch.add_column(sa.Column("remote_care", sa.Boolean(), nullable=False, server_default="0"))
        batch.add_column(sa.Column("remote_countries", sa.JSON(), nullable=True))
        batch.add_column(sa.Column("location_status", sa.String(length=16), nullable=True))
    op.create_table(
        "specialty",
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column("label", sa.String(length=128), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("created_by_user_id", sa.Integer(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.Column("updated_by_user_id", sa.Integer(), nullable=True),
        sa.PrimaryKeyConstraint("code"),
    )
    now = datetime.now(UTC).replace(tzinfo=None)
    table = sa.table(
        "specialty",
        sa.column("code", sa.String),
        sa.column("label", sa.String),
        sa.column("active", sa.Boolean),
        sa.column("created_at", sa.DateTime),
    )
    op.bulk_insert(
        table, [{"code": c, "label": lb, "active": True, "created_at": now} for c, lb in SEED]
    )
    op.execute("UPDATE hcp SET location_status = 'synthetic' WHERE origin = 'synthetic'")
    op.execute(
        "UPDATE hcp SET location_status = 'confirmed' "
        "WHERE origin <> 'synthetic' AND country IS NOT NULL"
    )
    op.execute(
        "UPDATE hcp SET location_status = 'missing' WHERE origin <> 'synthetic' AND country IS NULL"
    )


def downgrade() -> None:
    op.drop_table("specialty")
    with op.batch_alter_table("hcp") as batch:
        batch.drop_column("location_status")
        batch.drop_column("remote_countries")
        batch.drop_column("remote_care")
