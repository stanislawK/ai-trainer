"""add draft session deleted at

Revision ID: f1c7b4e9a263
Revises: e6b3a8d2f047
Create Date: 2026-12-25 12:20:00.000000

Expand only (ADR-0024), for #931 (ADR-0022, ADR-0040): when the athlete deleted the session a
draft made from History, so a ride import doesn't offer the ride again. One nullable column with
no default, so no table rewrite; every existing draft reads NULL, with no backfill, as nothing
records which of their sessions were deleted. The previous release never names the column.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "f1c7b4e9a263"
down_revision: str | Sequence[str] | None = "e6b3a8d2f047"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "session_drafts",
        sa.Column("session_deleted_at", sa.TIMESTAMP(timezone=True), nullable=True),
    )


def downgrade() -> None:
    # Dev and tests only; production is fixed forward, never downgraded (ADR-0024).
    op.drop_column("session_drafts", "session_deleted_at")
