"""add session and draft gym

Revision ID: b3e7d915c2a8
Revises: a8d4c2f6e197
Create Date: 2026-12-27 10:00:00.000000

The gym of a session and of a draft (ADR-0027, ADR-0022, #970), first of two:
`athlete_venue_id` on `training_sessions` and `session_drafts`, keyed with `user_id` so neither
can point at another athlete's gym. Removing a gym clears only the link:
`ON DELETE SET NULL (athlete_venue_id)`.

Expand only (ADR-0024): two nullable columns. The foreign keys are added NOT VALID, so the ALTER
scans no existing row under its lock; `c6f1a08e4d27` validates them and builds the indexes
concurrently. Every existing row reads NULL, which the keys accept, and none is rewritten.
Release N-1 never reads the columns, so an app rollback stays safe.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b3e7d915c2a8"
down_revision: str | Sequence[str] | None = "a8d4c2f6e197"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLES = ("training_sessions", "session_drafts")


def upgrade() -> None:
    for table in _TABLES:
        op.add_column(table, sa.Column("athlete_venue_id", sa.Uuid(), nullable=True))
        op.execute(
            f"ALTER TABLE {table} ADD CONSTRAINT {table}_athlete_venue_id_user_id_fkey"
            " FOREIGN KEY (athlete_venue_id, user_id)"
            " REFERENCES athlete_venues (id, user_id)"
            " ON DELETE SET NULL (athlete_venue_id) NOT VALID"
        )


def downgrade() -> None:
    # Dev and tests only; production is fixed forward, never downgraded (ADR-0024).
    for table in reversed(_TABLES):
        op.drop_constraint(f"{table}_athlete_venue_id_user_id_fkey", table, type_="foreignkey")
        op.drop_column(table, "athlete_venue_id")
