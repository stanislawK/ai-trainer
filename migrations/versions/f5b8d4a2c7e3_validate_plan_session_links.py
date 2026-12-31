"""validate plan session links

Revision ID: f5b8d4a2c7e3
Revises: e4a7c3f1b6d2
Create Date: 2026-12-31 16:05:00.000000

Expand only (ADR-0024), second of two for #1077 (ADR-0043): the indexes on a session's and a
draft's planned session are built concurrently, and the foreign keys `e4a7c3f1b6d2` added NOT
VALID are validated. The autocommit block comes first, so it also commits the NOT VALID keys and
the VALIDATE scans run in a later transaction than the locks ADD CONSTRAINT took. Every existing
`plan_session_id` is NULL, so validation can't fail. Reads only: no row is written.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f5b8d4a2c7e3"
down_revision: str | Sequence[str] | None = "e4a7c3f1b6d2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLES = ("training_sessions", "session_drafts")


def upgrade() -> None:
    # The SET NULL on a planned session's removal; partial, as most rows have no plan.
    with op.get_context().autocommit_block():
        for table in _TABLES:
            op.create_index(
                f"ix_{table}_user_id_plan_session_id",
                table,
                ["user_id", "plan_session_id"],
                postgresql_where=sa.text("plan_session_id IS NOT NULL"),
                postgresql_concurrently=True,
                if_not_exists=True,
            )
    for table in _TABLES:
        op.execute(f"ALTER TABLE {table} VALIDATE CONSTRAINT {table}_plan_session_id_user_id_fkey")


def downgrade() -> None:
    # Dev and tests only; production is fixed forward, never downgraded (ADR-0024). A validated
    # key stays validated: NOT VALID can't be restored, and nothing depends on it.
    with op.get_context().autocommit_block():
        for table in reversed(_TABLES):
            op.drop_index(
                f"ix_{table}_user_id_plan_session_id",
                table_name=table,
                postgresql_concurrently=True,
                if_exists=True,
            )
