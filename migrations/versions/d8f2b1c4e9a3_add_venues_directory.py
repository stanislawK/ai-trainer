"""add venues directory

Revision ID: d8f2b1c4e9a3
Revises: c6f1a08e4d27
Create Date: 2026-12-30 16:15:00.000000

Expand only (ADR-0024), for #1025 (ADR-0027, PRD 0015 B32): the shared OpenStreetMap climbing gym
directory. One new, empty table with no user_id; no existing table, column or row changes and
there is no backfill.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d8f2b1c4e9a3"
down_revision: str | Sequence[str] | None = "c6f1a08e4d27"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "venues",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("city", sa.Text(), nullable=True),
        sa.Column("country", sa.Text(), nullable=False),
        sa.Column("latitude", sa.Double(), nullable=False),
        sa.Column("longitude", sa.Double(), nullable=False),
        sa.Column("climbing_boulder", sa.Boolean(), nullable=True),
        sa.Column("climbing_sport", sa.Boolean(), nullable=True),
        sa.Column("osm_type", sa.Text(), nullable=False),
        sa.Column("osm_id", sa.BigInteger(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("source_url", sa.Text(), nullable=False),
        sa.Column("fetched_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.CheckConstraint("btrim(name) <> '' AND char_length(name) <= 200", name="venues_name"),
        sa.CheckConstraint("country ~ '^[A-Z]{2}$'", name="venues_country"),
        sa.CheckConstraint("latitude >= -90 AND latitude <= 90", name="venues_latitude"),
        sa.CheckConstraint("longitude >= -180 AND longitude <= 180", name="venues_longitude"),
        sa.CheckConstraint("osm_type IN ('node', 'way', 'relation')", name="venues_osm_type"),
        sa.CheckConstraint("osm_id > 0", name="venues_osm_id"),
        sa.CheckConstraint("btrim(source) <> ''", name="venues_source"),
        sa.CheckConstraint("source_url ~ '^https://'", name="venues_source_url"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("osm_type", "osm_id", name="venues_osm_type_osm_id_key"),
    )
    op.create_index(
        "venues_country_lower_name_idx",
        "venues",
        ["country", sa.text("lower(name)")],
    )


def downgrade() -> None:
    # Dev and tests only; production is fixed forward, never downgraded (ADR-0024).
    op.drop_table("venues")
