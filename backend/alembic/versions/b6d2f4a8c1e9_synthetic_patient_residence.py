"""Synthetic patients' country of residence (owner decision 2026-11-08)

Data only, no schema change. The generator recorded a US state for every synthetic patient but
no country, so country-aware HCP routing (`care.country_match`) never matched them
(`patient_country_missing`). Every generated patient lives in a US state, so a synthetic
patient with a state and no country gets `country = 'US'` and `region = state` (the US
subdivision code, also used for the patient's time zone). Registered and clinic patients are
never touched; a synthetic patient that already has a country keeps it.

Downgrade clears the country and region of synthetic patients whose country is US and whose
region equals their state, which is the state this migration produced (before it, no
synthetic patient had a country).

Revision ID: b6d2f4a8c1e9
Revises: a3c8e1f5b7d2
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "b6d2f4a8c1e9"
down_revision: str | None = "a3c8e1f5b7d2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        sa.text(
            "UPDATE patient SET country = 'US', region = state "
            "WHERE origin = 'synthetic' AND country IS NULL AND state IS NOT NULL"
        )
    )


def downgrade() -> None:
    op.execute(
        sa.text(
            "UPDATE patient SET country = NULL, region = NULL "
            "WHERE origin = 'synthetic' AND country = 'US' AND region = state"
        )
    )
