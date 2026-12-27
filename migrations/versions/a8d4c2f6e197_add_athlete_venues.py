"""add athlete venues

Revision ID: a8d4c2f6e197
Revises: f1c7b4e9a263
Create Date: 2026-12-26 22:50:00.000000

Expand only (ADR-0024), for #967 (ADR-0027, PRD 0015 B27): the athlete's own climbing gyms. One
new, empty table; no existing table, column or row changes and there is no backfill, and the
previous release never reads it. The unique name index leads with `user_id`, so it is the
per-user index too.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "a8d4c2f6e197"
down_revision: str | Sequence[str] | None = "f1c7b4e9a263"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "athlete_venues",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("disciplines", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("boulder_grading", postgresql.JSONB(none_as_null=True), nullable=True),
        sa.Column("route_grading", postgresql.JSONB(none_as_null=True), nullable=True),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("updated_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.CheckConstraint(
            "btrim(name) <> '' AND char_length(name) <= 80", name="athlete_venues_name"
        ),
        sa.CheckConstraint(
            "disciplines <@ ARRAY['boulder', 'lead', 'top_rope']::text[]",
            name="athlete_venues_disciplines",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(boulder_grading) = 'object'", name="athlete_venues_boulder_grading"
        ),
        sa.CheckConstraint(
            "jsonb_typeof(route_grading) = 'object'", name="athlete_venues_route_grading"
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "user_id", name="athlete_venues_id_user_id_key"),
    )
    op.create_index(
        "athlete_venues_user_id_lower_name_key",
        "athlete_venues",
        ["user_id", sa.text("lower(name)")],
        unique=True,
    )


def downgrade() -> None:
    # Dev and tests only; production is fixed forward, never downgraded (ADR-0024).
    op.drop_table("athlete_venues")
