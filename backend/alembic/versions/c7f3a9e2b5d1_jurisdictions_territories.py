"""Jurisdictions, care clearance, territories and cross-territory requests (BIZ-11)

Schema: `care_clearance`, `territory`, `rep_territory`, `cross_territory_request`.

Controlled data step (owner decisions Q2, 2026-10-31), safe to run more than once:
- synthetic library content with no permitted places gets ["US"] (the US-market demo). Content
  a person proposed, and any content that already names places, is left exactly as it is;
- synthetic library patient content gets the demo hospital's US clearance, if it has none;
- territories are derived from existing assignments: one per (country, region) of the HCPs a
  representative is assigned (synthetic HCPs are in the United States), with the
  representative linked to it.

The downgrade drops the new tables; content jurisdictions set by the data step are kept (they
cannot be told apart from ones set by hand afterwards).

Revision ID: c7f3a9e2b5d1
Revises: b4e8f1a6d2c9
"""

from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa

from alembic import op

revision: str = "c7f3a9e2b5d1"
down_revision: str | None = "b4e8f1a6d2c9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SYNTHETIC_AUTHORITY = "Synthetic demo hospital clinical governance (synthetic)"
SYNTHETIC_REFERENCE = "SYN-CARE-0001 (synthetic)"


def upgrade() -> None:
    op.create_table(
        "care_clearance",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "content_id", sa.String(length=16), sa.ForeignKey("content.content_id"), nullable=False
        ),
        sa.Column("country", sa.String(length=8), nullable=False),
        sa.Column("region", sa.String(length=8), nullable=True),
        sa.Column("decision", sa.String(length=16), nullable=False),
        sa.Column("authority", sa.String(length=200), nullable=False),
        sa.Column("reference", sa.String(length=200), nullable=True),
        sa.Column("recorded_by_user_id", sa.Integer(), sa.ForeignKey("user.id"), nullable=True),
        sa.Column("recorded_at", sa.DateTime(), nullable=False),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
        sa.Column("revoked_by_user_id", sa.Integer(), sa.ForeignKey("user.id"), nullable=True),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_care_clearance_content_id", "care_clearance", ["content_id"])
    op.create_table(
        "territory",
        sa.Column("territory_id", sa.String(length=16), primary_key=True),
        sa.Column("country", sa.String(length=8), nullable=False),
        sa.Column("region", sa.String(length=8), nullable=True),
        sa.Column("name", sa.String(length=120), nullable=True),
    )
    op.create_table(
        "rep_territory",
        sa.Column("rep_user_id", sa.Integer(), sa.ForeignKey("user.id"), primary_key=True),
        sa.Column(
            "territory_id", sa.String(length=16), sa.ForeignKey("territory.territory_id"),
            primary_key=True,
        ),
    )  # fmt: skip
    op.create_table(
        "cross_territory_request",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("kind", sa.String(length=8), nullable=False),
        sa.Column("hcp_id", sa.String(length=16), sa.ForeignKey("hcp.hcp_id"), nullable=False),
        sa.Column(
            "territory_id", sa.String(length=16), sa.ForeignKey("territory.territory_id"),
            nullable=False,
        ),
        sa.Column("requested_by_user_id", sa.Integer(), sa.ForeignKey("user.id"), nullable=False),
        sa.Column("rep_user_id", sa.Integer(), sa.ForeignKey("user.id"), nullable=True),
        sa.Column("reason", sa.String(length=1000), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("decided_by_user_id", sa.Integer(), sa.ForeignKey("user.id"), nullable=True),
        sa.Column("decided_at", sa.DateTime(), nullable=True),
        sa.Column("decision_note", sa.String(length=1000), nullable=True),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.Column("owner_seen_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sqlite_autoincrement=True,
    )  # fmt: skip
    op.create_index("ix_cross_territory_request_hcp_id", "cross_territory_request", ["hcp_id"])
    op.create_index(
        "ix_cross_territory_request_rep_user_id", "cross_territory_request", ["rep_user_id"]
    )
    op.create_index("ix_cross_territory_request_status", "cross_territory_request", ["status"])
    migrate_synthetic_data(op.get_bind())


def migrate_synthetic_data(bind) -> dict[str, int]:
    """The controlled data step; returns what it changed (idempotent: a second run changes
    nothing)."""
    content = sa.table(
        "content",
        sa.column("content_id", sa.String),
        sa.column("origin", sa.String),
        sa.column("audience", sa.String),
        sa.column("jurisdictions", sa.JSON(none_as_null=True)),
    )
    clearance = sa.table(
        "care_clearance",
        sa.column("content_id", sa.String),
        sa.column("country", sa.String),
        sa.column("region", sa.String),
        sa.column("decision", sa.String),
        sa.column("authority", sa.String),
        sa.column("reference", sa.String),
        sa.column("recorded_at", sa.DateTime),
    )
    hcp = sa.table(
        "hcp", sa.column("hcp_id", sa.String), sa.column("country", sa.String),
        sa.column("state", sa.String), sa.column("origin", sa.String),
    )  # fmt: skip
    rep_hcp = sa.table(
        "rep_hcp", sa.column("rep_user_id", sa.Integer), sa.column("hcp_id", sa.String)
    )
    territory = sa.table(
        "territory", sa.column("territory_id", sa.String), sa.column("country", sa.String),
        sa.column("region", sa.String),
    )  # fmt: skip
    rep_territory = sa.table(
        "rep_territory", sa.column("rep_user_id", sa.Integer), sa.column("territory_id", sa.String)
    )
    changed = {"content_us": 0, "care_clearances": 0, "territories": 0, "rep_territories": 0}
    now = datetime.now(UTC).replace(tzinfo=None)

    library = bind.execute(
        sa.select(content.c.content_id, content.c.audience, content.c.jurisdictions).where(
            content.c.origin == "library"
        )
    ).all()
    for cid, _, places in library:
        if not places:
            bind.execute(
                sa.update(content).where(content.c.content_id == cid).values(jurisdictions=["US"])
            )
            changed["content_us"] += 1
    cleared = set(bind.execute(sa.select(clearance.c.content_id)).scalars())
    for cid, audience, _ in library:
        if audience == "PATIENT" and cid not in cleared:
            bind.execute(
                sa.insert(clearance).values(
                    content_id=cid, country="US", region=None, decision="cleared",
                    authority=SYNTHETIC_AUTHORITY, reference=SYNTHETIC_REFERENCE, recorded_at=now,
                )
            )  # fmt: skip
            changed["care_clearances"] += 1

    rows = bind.execute(
        sa.select(rep_hcp.c.rep_user_id, hcp.c.country, hcp.c.state, hcp.c.origin).join(
            hcp, hcp.c.hcp_id == rep_hcp.c.hcp_id
        )
    ).all()
    known = set(bind.execute(sa.select(territory.c.territory_id)).scalars())
    links = set(
        bind.execute(sa.select(rep_territory.c.rep_user_id, rep_territory.c.territory_id)).all()
    )
    for rep_id, country, state, origin in rows:
        country = country or ("US" if state and origin == "synthetic" else None)
        if not country:
            continue
        code = f"{country}-{state}" if state else country
        if code not in known:
            bind.execute(
                sa.insert(territory).values(territory_id=code, country=country, region=state)
            )
            known.add(code)
            changed["territories"] += 1
        if (rep_id, code) not in links:
            bind.execute(sa.insert(rep_territory).values(rep_user_id=rep_id, territory_id=code))
            links.add((rep_id, code))
            changed["rep_territories"] += 1
    return changed


def downgrade() -> None:
    op.drop_index("ix_cross_territory_request_status", table_name="cross_territory_request")
    op.drop_index("ix_cross_territory_request_rep_user_id", table_name="cross_territory_request")
    op.drop_index("ix_cross_territory_request_hcp_id", table_name="cross_territory_request")
    op.drop_table("cross_territory_request")
    op.drop_table("rep_territory")
    op.drop_table("territory")
    op.drop_index("ix_care_clearance_content_id", table_name="care_clearance")
    op.drop_table("care_clearance")
