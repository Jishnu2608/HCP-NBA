"""Patient-HCP connections, referrals and per-HCP sharing (Master_Build rule 88)

Schema:
- `hcp_connection`: one lifecycle for an HCP's referral and a patient's own request, with at most
  one open (pending or accepted) connection per patient and HCP;
- `invitation.referring_hcp_id`: a patient referral carries the referring HCP, never a record;
- `consent.hcp_id`: provider sharing is decided per HCP;
- `hcp.accepts_patient_requests`: the HCP may pause patients' requests (on by default).

Data step: a patient who shared with "all my doctors" keeps exactly that access. For each such
patient, a per-HCP grant is added for every HCP on their care team today, effective from the date
of the original grant (when the patient decided). The original rows are left as they are, as
history; access is read only from per-HCP rows from now on. Nobody gains or loses access.

Revision ID: e1a7c3f9b2d4
Revises: d8e4a2c6f1b3
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "e1a7c3f9b2d4"
down_revision: str | None = "d8e4a2c6f1b3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OPEN = "status IN ('pending', 'accepted') AND patient_id IS NOT NULL"


def upgrade() -> None:
    op.create_table(
        "hcp_connection",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("patient_id", sa.String(length=16), nullable=True),
        sa.Column("hcp_id", sa.String(length=16), nullable=False),
        sa.Column("source", sa.String(length=24), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("invitation_id", sa.Integer(), nullable=True),
        sa.Column("requested_by_user_id", sa.Integer(), nullable=False),
        sa.Column("decided_by_user_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.Column("decided_at", sa.DateTime(), nullable=True),
        sa.Column("ended_at", sa.DateTime(), nullable=True),
        sa.Column("reason", sa.String(length=32), nullable=True),
        sa.ForeignKeyConstraint(
            ["patient_id"], ["patient.patient_id"], name="fk_hcp_connection_patient_id_patient"
        ),
        sa.ForeignKeyConstraint(["hcp_id"], ["hcp.hcp_id"], name="fk_hcp_connection_hcp_id_hcp"),
        sa.ForeignKeyConstraint(
            ["invitation_id"], ["invitation.id"], name="fk_hcp_connection_invitation_id_invitation"
        ),
        sa.ForeignKeyConstraint(
            ["requested_by_user_id"],
            ["user.id"],
            name="fk_hcp_connection_requested_by_user_id_user",
        ),
        sa.ForeignKeyConstraint(
            ["decided_by_user_id"], ["user.id"], name="fk_hcp_connection_decided_by_user_id_user"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_hcp_connection"),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_hcp_connection_hcp_id", "hcp_connection", ["hcp_id"])
    op.create_index("ix_hcp_connection_status", "hcp_connection", ["status"])
    op.create_index(
        "ix_hcp_connection_patient_created", "hcp_connection", ["patient_id", "created_at"]
    )
    op.create_index(
        "uq_hcp_connection_open",
        "hcp_connection",
        ["patient_id", "hcp_id"],
        unique=True,
        sqlite_where=sa.text(OPEN),
        postgresql_where=sa.text(OPEN),
    )
    with op.batch_alter_table("invitation") as batch:
        batch.add_column(sa.Column("referring_hcp_id", sa.String(length=16), nullable=True))
        batch.create_foreign_key(
            "fk_invitation_referring_hcp_id_hcp", "hcp", ["referring_hcp_id"], ["hcp_id"]
        )
        batch.create_index("ix_invitation_referring_hcp_id", ["referring_hcp_id"])
    with op.batch_alter_table("consent") as batch:
        batch.add_column(sa.Column("hcp_id", sa.String(length=16), nullable=True))
        batch.create_foreign_key("fk_consent_hcp_id_hcp", "hcp", ["hcp_id"], ["hcp_id"])
        batch.create_index("ix_consent_hcp_id", ["hcp_id"])
    with op.batch_alter_table("hcp") as batch:
        batch.add_column(
            sa.Column(
                "accepts_patient_requests",
                sa.Boolean(),
                nullable=False,
                server_default=sa.true(),
            )
        )

    # Per-HCP grants equal to today's "all my doctors" grants (see the module docstring).
    op.execute(
        sa.text(
            """
            INSERT INTO consent
                (patient_id, purpose, channel, hcp_id, granted, effective_from, effective_to,
                 source)
            SELECT c.patient_id, 'provider_sharing', NULL, ph.hcp_id, c.granted,
                   c.effective_from, NULL, 'per_hcp_migration'
            FROM consent c
            JOIN patient_hcp ph ON ph.patient_id = c.patient_id
            WHERE c.purpose = 'provider_sharing'
              AND c.hcp_id IS NULL
              AND c.granted
              AND c.effective_to IS NULL
            """
        )
    )


def downgrade() -> None:
    op.execute(sa.text("DELETE FROM consent WHERE hcp_id IS NOT NULL"))
    with op.batch_alter_table("hcp") as batch:
        batch.drop_column("accepts_patient_requests")
    with op.batch_alter_table("consent") as batch:
        batch.drop_index("ix_consent_hcp_id")
        batch.drop_constraint("fk_consent_hcp_id_hcp", type_="foreignkey")
        batch.drop_column("hcp_id")
    with op.batch_alter_table("invitation") as batch:
        batch.drop_index("ix_invitation_referring_hcp_id")
        batch.drop_constraint("fk_invitation_referring_hcp_id_hcp", type_="foreignkey")
        batch.drop_column("referring_hcp_id")
    op.drop_index("uq_hcp_connection_open", table_name="hcp_connection")
    op.drop_index("ix_hcp_connection_patient_created", table_name="hcp_connection")
    op.drop_index("ix_hcp_connection_status", table_name="hcp_connection")
    op.drop_index("ix_hcp_connection_hcp_id", table_name="hcp_connection")
    op.drop_table("hcp_connection")
