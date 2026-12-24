"""add draft proposal and event draft

Revision ID: b7d3f0a9c614
Revises: 27cbffb1ec83
Create Date: 2026-12-24 09:00:00.000000

The labels of the self-chat export (ADR-0022, ADR-0034, ADR-0038, #806), first of two:
`session_drafts.proposed_draft`, the draft as the extraction first made it, and
`feedback_events.draft_id`, the draft an event is about, keyed with `user_id` so an event can't
name another athlete's draft. A purged draft clears only the link:
`ON DELETE SET NULL (draft_id)`.

Expand only (ADR-0024): two nullable columns. The foreign key is added NOT VALID, so the ALTER
scans no existing row under its lock; `c8e4a1b0d725` validates it and builds its index
concurrently. Existing rows read NULL in both, with no backfill: an edited draft's original is
gone. Release N-1 never names the new columns, so an app rollback stays safe.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "b7d3f0a9c614"
down_revision: str | Sequence[str] | None = "27cbffb1ec83"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_FK = "feedback_events_draft_id_user_id_fkey"


def upgrade() -> None:
    op.add_column("session_drafts", sa.Column("proposed_draft", postgresql.JSONB(), nullable=True))
    op.add_column("feedback_events", sa.Column("draft_id", sa.Uuid(), nullable=True))
    op.execute(
        f"ALTER TABLE feedback_events ADD CONSTRAINT {_FK}"
        " FOREIGN KEY (draft_id, user_id)"
        " REFERENCES session_drafts (id, user_id)"
        " ON DELETE SET NULL (draft_id) NOT VALID"
    )


def downgrade() -> None:
    # Dev and tests only; production is fixed forward, never downgraded (ADR-0024).
    op.drop_constraint(_FK, "feedback_events", type_="foreignkey")
    op.drop_column("feedback_events", "draft_id")
    op.drop_column("session_drafts", "proposed_draft")
