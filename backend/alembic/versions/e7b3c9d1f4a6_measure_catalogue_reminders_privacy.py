"""Health Plan measure catalogue, units and reminders; privacy-request workflow and
restriction of processing (product enhancements F3, F8)

Schema:
- `measure_type`: the administrator-managed measurement catalogue, seeded with the types
  that were in code (and temperature);
- `health_reading.unit`, `original_values`, `conversion`: what was entered, in which unit,
  and the validated rule used; the canonical `values` keep their meaning;
- `checkin_reminder`: one row per reminder attempt about a missed check-in;
- `privacy_request`: decision, reason, completion, requested correction, identity check and
  the values before and after a correction;
- `processing_restriction`: restriction of processing of a patient's data;
- `invitation.personal_note`: the inviter's optional plain-text note (F9).

Data step: existing readings were entered in the canonical unit, so their `unit` is set to
it and `original_values` to their values. No value changes.

Revision ID: e7b3c9d1f4a6
Revises: d5a9e3b7c2f8
"""

from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa

from alembic import op

revision: str = "e7b3c9d1f4a6"
down_revision: str | None = "d5a9e3b7c2f8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PRIVACY_COLUMNS = (
    "applied_values", "previous_values", "identity_verified_by_user_id", "identity_verified_at",
    "identity_method", "requested_changes", "completed_at", "decision_reason", "decision",
)  # fmt: skip


def upgrade() -> None:
    from app.clinical.measure_catalogue import BUILTIN

    measure = op.create_table(
        "measure_type",
        sa.Column("code", sa.String(32), nullable=False),
        sa.Column("label", sa.String(64), nullable=False),
        sa.Column("description", sa.String(500), nullable=True),
        sa.Column("category", sa.String(32), nullable=False),
        sa.Column("components", sa.JSON(), nullable=False),
        sa.Column("canonical_unit", sa.String(16), nullable=False),
        sa.Column("units", sa.JSON(), nullable=False),
        sa.Column("default_unit", sa.String(16), nullable=False),
        sa.Column("input_type", sa.String(16), nullable=False),
        sa.Column("precision", sa.Integer(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("updated_by_user_id", sa.Integer(), nullable=True),
        sa.PrimaryKeyConstraint("code", name=op.f("pk_measure_type")),
    )
    now = datetime.now(UTC).replace(tzinfo=None)
    op.bulk_insert(
        measure,
        [
            {"code": code, **v, "input_type": "numeric", "active": True,
             "created_at": now, "updated_at": now, "updated_by_user_id": None}
            for code, v in BUILTIN.items()
        ],
    )  # fmt: skip
    with op.batch_alter_table("health_reading") as batch:
        batch.add_column(sa.Column("unit", sa.String(16), nullable=True))
        batch.add_column(sa.Column("original_values", sa.JSON(none_as_null=True), nullable=True))
        batch.add_column(sa.Column("conversion", sa.String(48), nullable=True))
    bind = op.get_bind()
    canonical = {code: v["canonical_unit"] for code, v in BUILTIN.items()}
    reading = sa.table(
        "health_reading",
        sa.column("id", sa.Integer()),
        sa.column("measure", sa.String()),
        sa.column("values", sa.JSON()),
        sa.column("unit", sa.String()),
        sa.column("original_values", sa.JSON()),
    )
    rows = bind.execute(sa.select(reading.c.id, reading.c.measure, reading.c["values"])).all()
    for rid, code, values in rows:
        bind.execute(
            reading.update()
            .where(reading.c.id == rid)
            .values(unit=canonical.get(code), original_values=values)
        )
    op.create_table(
        "checkin_reminder",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("patient_id", sa.String(16), nullable=False),
        sa.Column("missed_day", sa.Date(), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("email_status", sa.String(16), nullable=True),
        sa.Column("reason", sa.String(32), nullable=True),
        sa.Column("scheduled_for", sa.DateTime(), nullable=False),
        sa.Column("sent_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["patient_id"], ["patient.patient_id"],
            name=op.f("fk_checkin_reminder_patient_id_patient"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_checkin_reminder")),
        sa.UniqueConstraint("patient_id", "missed_day", "attempt", name="uq_checkin_reminder"),
        sqlite_autoincrement=True,
    )  # fmt: skip
    op.create_index(op.f("ix_checkin_reminder_patient_id"), "checkin_reminder", ["patient_id"])
    op.create_index(op.f("ix_checkin_reminder_status"), "checkin_reminder", ["status"])
    with op.batch_alter_table("privacy_request") as batch:
        batch.add_column(sa.Column("decision", sa.String(16), nullable=True))
        batch.add_column(sa.Column("decision_reason", sa.Text(), nullable=True))
        batch.add_column(sa.Column("completed_at", sa.DateTime(), nullable=True))
        batch.add_column(sa.Column("requested_changes", sa.JSON(none_as_null=True), nullable=True))
        batch.add_column(sa.Column("identity_method", sa.String(64), nullable=True))
        batch.add_column(sa.Column("identity_verified_at", sa.DateTime(), nullable=True))
        batch.add_column(sa.Column("identity_verified_by_user_id", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("previous_values", sa.JSON(none_as_null=True), nullable=True))
        batch.add_column(sa.Column("applied_values", sa.JSON(none_as_null=True), nullable=True))
        batch.create_foreign_key(
            batch.f("fk_privacy_request_identity_verified_by_user_id_user"),
            "user", ["identity_verified_by_user_id"], ["id"],
        )  # fmt: skip
    with op.batch_alter_table("invitation") as batch:
        batch.add_column(sa.Column("personal_note", sa.String(300), nullable=True))
    op.create_table(
        "processing_restriction",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("patient_id", sa.String(16), nullable=False),
        sa.Column("request_id", sa.Integer(), nullable=True),
        sa.Column("reason", sa.String(500), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("started_by_user_id", sa.Integer(), nullable=True),
        sa.Column("lifted_at", sa.DateTime(), nullable=True),
        sa.Column("lifted_by_user_id", sa.Integer(), nullable=True),
        sa.Column("lift_reason", sa.String(500), nullable=True),
        sa.ForeignKeyConstraint(["patient_id"], ["patient.patient_id"],
                                name=op.f("fk_processing_restriction_patient_id_patient")),
        sa.ForeignKeyConstraint(["request_id"], ["privacy_request.id"],
                                name=op.f("fk_processing_restriction_request_id_privacy_request")),
        sa.ForeignKeyConstraint(["started_by_user_id"], ["user.id"],
                                name=op.f("fk_processing_restriction_started_by_user_id_user")),
        sa.ForeignKeyConstraint(["lifted_by_user_id"], ["user.id"],
                                name=op.f("fk_processing_restriction_lifted_by_user_id_user")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_processing_restriction")),
        sqlite_autoincrement=True,
    )  # fmt: skip
    op.create_index(
        op.f("ix_processing_restriction_patient_id"), "processing_restriction", ["patient_id"]
    )
    op.create_index(op.f("ix_processing_restriction_active"), "processing_restriction", ["active"])


def downgrade() -> None:
    with op.batch_alter_table("invitation") as batch:
        batch.drop_column("personal_note")
    op.drop_index(op.f("ix_processing_restriction_active"), "processing_restriction")
    op.drop_index(op.f("ix_processing_restriction_patient_id"), "processing_restriction")
    op.drop_table("processing_restriction")
    with op.batch_alter_table("privacy_request") as batch:
        batch.drop_constraint(
            batch.f("fk_privacy_request_identity_verified_by_user_id_user"), type_="foreignkey"
        )
        for name in PRIVACY_COLUMNS:
            batch.drop_column(name)
    op.drop_index(op.f("ix_checkin_reminder_status"), "checkin_reminder")
    op.drop_index(op.f("ix_checkin_reminder_patient_id"), "checkin_reminder")
    op.drop_table("checkin_reminder")
    with op.batch_alter_table("health_reading") as batch:
        batch.drop_column("conversion")
        batch.drop_column("original_values")
        batch.drop_column("unit")
    op.drop_table("measure_type")
