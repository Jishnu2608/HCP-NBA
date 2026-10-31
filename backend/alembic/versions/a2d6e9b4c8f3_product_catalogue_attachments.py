"""Product catalogue, content classification, attachments and meeting pitch (BIZ-02)

- `product`, `product_approval` (per country; no row means not approved).
- `content.classification` ("promotional" / "educational"; every existing row becomes
  educational, as the existing library is non-promotional material) and `content.product_id`.
- `attachment_blob` (file bytes: BYTEA on PostgreSQL) behind the storage interface, and
  `content_attachment` (metadata, SHA-256, the content version).
- `content_review.attachments` (the attachment set a decision covered).
- `hcp_task.pitch_content_id` (a meeting's approved pitch).

Revision ID: a2d6e9b4c8f3
Revises: e7a3c9d2f6b1
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "a2d6e9b4c8f3"
down_revision: str | None = "e7a3c9d2f6b1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "product",
        sa.Column("product_id", sa.String(length=16), primary_key=True),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("therapy_area", sa.String(length=64), nullable=False),
        sa.Column("indication", sa.Text(), nullable=False),
        sa.Column("synthetic", sa.Boolean(), nullable=False, server_default="0"),
        sa.Column("created_by_user_id", sa.Integer(), sa.ForeignKey("user.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "product_approval",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "product_id", sa.String(length=16), sa.ForeignKey("product.product_id"), nullable=False
        ),
        sa.Column("country", sa.String(length=8), nullable=False),
        sa.Column("region", sa.String(length=8), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("reference", sa.String(length=200), nullable=True),
        sa.Column("recorded_by_user_id", sa.Integer(), sa.ForeignKey("user.id"), nullable=True),
        sa.Column("recorded_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("product_id", "country", "region", name="uq_product_approval"),
    )
    op.create_index("ix_product_approval_product_id", "product_approval", ["product_id"])
    op.create_table(
        "attachment_blob",
        sa.Column("storage_key", sa.String(length=64), primary_key=True),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("data", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "content_attachment",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "content_id", sa.String(length=16), sa.ForeignKey("content.content_id"), nullable=False
        ),
        sa.Column("file_name", sa.String(length=200), nullable=False),
        sa.Column("media_type", sa.String(length=100), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("storage_key", sa.String(length=64), nullable=False),
        sa.Column("uploaded_by_user_id", sa.Integer(), sa.ForeignKey("user.id"), nullable=True),
        sa.Column("uploaded_at", sa.DateTime(), nullable=False),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_content_attachment_content_id", "content_attachment", ["content_id"])
    with op.batch_alter_table("content") as batch:
        batch.add_column(
            sa.Column(
                "classification", sa.String(length=16), nullable=False, server_default="educational"
            )
        )
        batch.add_column(sa.Column("product_id", sa.String(length=16), nullable=True))
        batch.create_index("ix_content_product_id", ["product_id"])
        batch.create_foreign_key("fk_content_product_id", "product", ["product_id"], ["product_id"])
    with op.batch_alter_table("content_review") as batch:
        batch.add_column(sa.Column("attachments", sa.JSON(none_as_null=True), nullable=True))
    with op.batch_alter_table("hcp_task") as batch:
        batch.add_column(sa.Column("pitch_content_id", sa.String(length=16), nullable=True))
        batch.create_foreign_key(
            "fk_hcp_task_pitch_content_id", "content", ["pitch_content_id"], ["content_id"]
        )


def downgrade() -> None:
    with op.batch_alter_table("hcp_task") as batch:
        batch.drop_constraint("fk_hcp_task_pitch_content_id", type_="foreignkey")
        batch.drop_column("pitch_content_id")
    with op.batch_alter_table("content_review") as batch:
        batch.drop_column("attachments")
    with op.batch_alter_table("content") as batch:
        batch.drop_constraint("fk_content_product_id", type_="foreignkey")
        batch.drop_index("ix_content_product_id")
        batch.drop_column("product_id")
        batch.drop_column("classification")
    op.drop_index("ix_content_attachment_content_id", table_name="content_attachment")
    op.drop_table("content_attachment")
    op.drop_table("attachment_blob")
    op.drop_index("ix_product_approval_product_id", table_name="product_approval")
    op.drop_table("product_approval")
    op.drop_table("product")
