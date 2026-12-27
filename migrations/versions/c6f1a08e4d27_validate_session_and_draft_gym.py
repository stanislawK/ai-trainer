"""validate session and draft gym

Revision ID: c6f1a08e4d27
Revises: b3e7d915c2a8
Create Date: 2026-12-27 10:05:00.000000

Expand only (ADR-0024), second of two for #970 (ADR-0027): the indexes on a session's and a
draft's gym are built concurrently, and the foreign keys `b3e7d915c2a8` added NOT VALID are
validated. The autocommit block comes first, so it also commits the NOT VALID keys and the
VALIDATE scans run in a later transaction than the locks ADD CONSTRAINT took. Every existing
`athlete_venue_id` is NULL, so validation can't fail. Reads only: no row is written.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c6f1a08e4d27"
down_revision: str | Sequence[str] | None = "b3e7d915c2a8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLES = ("training_sessions", "session_drafts")


def upgrade() -> None:
    # The SET NULL on a gym's removal; partial, as most rows have no gym.
    with op.get_context().autocommit_block():
        for table in _TABLES:
            op.create_index(
                f"ix_{table}_user_id_athlete_venue_id",
                table,
                ["user_id", "athlete_venue_id"],
                postgresql_where=sa.text("athlete_venue_id IS NOT NULL"),
                postgresql_concurrently=True,
                if_not_exists=True,
            )
    for table in _TABLES:
        op.execute(f"ALTER TABLE {table} VALIDATE CONSTRAINT {table}_athlete_venue_id_user_id_fkey")


def downgrade() -> None:
    # Dev and tests only; production is fixed forward, never downgraded (ADR-0024). A validated
    # key stays validated: NOT VALID can't be restored, and nothing depends on it.
    with op.get_context().autocommit_block():
        for table in reversed(_TABLES):
            op.drop_index(
                f"ix_{table}_user_id_athlete_venue_id",
                table_name=table,
                postgresql_concurrently=True,
                if_exists=True,
            )
