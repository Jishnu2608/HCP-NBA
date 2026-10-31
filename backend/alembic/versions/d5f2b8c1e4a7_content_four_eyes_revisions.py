"""Content governance: four-eyes editors and minor / material revision flags

`content.editor_user_ids` (accounts that wrote the version; none of them may approve it),
`content.revision_kind` ("possibly_minor" or "material") and `content.changed_fields`
(BIZ-12, 2026-10-31).

Revision ID: d5f2b8c1e4a7
Revises: c3e8a1f5d7b9
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "d5f2b8c1e4a7"
down_revision: str | None = "c3e8a1f5d7b9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("content") as batch:
        batch.add_column(sa.Column("editor_user_ids", sa.JSON(none_as_null=True), nullable=True))
        batch.add_column(sa.Column("revision_kind", sa.String(length=16), nullable=True))
        batch.add_column(sa.Column("changed_fields", sa.JSON(none_as_null=True), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("content") as batch:
        batch.drop_column("changed_fields")
        batch.drop_column("revision_kind")
        batch.drop_column("editor_user_ids")
