"""validate event draft

Revision ID: c8e4a1b0d725
Revises: b7d3f0a9c614
Create Date: 2026-12-24 09:05:00.000000

Expand only (ADR-0024), second of two for #806: the events' index on their draft is built
concurrently, and the foreign key `b7d3f0a9c614` added NOT VALID is validated. The autocommit
block comes first, so it also commits the NOT VALID key and the VALIDATE scan runs in a later
transaction than the lock ADD CONSTRAINT took. Every existing event's `draft_id` is NULL, so
validation can't fail. Reads only: no row is written.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c8e4a1b0d725"
down_revision: str | Sequence[str] | None = "b7d3f0a9c614"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_INDEX = "ix_feedback_events_draft_id"
_FK = "feedback_events_draft_id_user_id_fkey"


def upgrade() -> None:
    # The export's `edited` and the SET NULL on a purge; partial, as flags name no draft.
    with op.get_context().autocommit_block():
        op.create_index(
            _INDEX,
            "feedback_events",
            ["draft_id"],
            postgresql_where=sa.text("draft_id IS NOT NULL"),
            postgresql_concurrently=True,
            if_not_exists=True,
        )
    op.execute(f"ALTER TABLE feedback_events VALIDATE CONSTRAINT {_FK}")


def downgrade() -> None:
    # Dev and tests only; production is fixed forward, never downgraded (ADR-0024). A validated
    # key stays validated: NOT VALID can't be restored, and nothing depends on it.
    with op.get_context().autocommit_block():
        op.drop_index(
            _INDEX,
            table_name="feedback_events",
            postgresql_concurrently=True,
            if_exists=True,
        )
