"""validate admin token scopes

Revision ID: c4d8b2e5a179
Revises: a9f3e1c2b408
Create Date: 2026-12-22 19:51:00.000000

Expand only (ADR-0024), second of two for #800: validates the two CHECK constraints added NOT VALID
by `a9f3e1c2b408` in a revision of its own. `migrations/env.py` runs one `upgrade head` in a single
transaction, so this shares the ADD COLUMN's lock; on `admin_tokens` (a few rows, every existing
row reading `['knowledge']`, which both CHECKs allow) the scan takes milliseconds. Reads only: no
row is written.
"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c4d8b2e5a179"
down_revision: str | Sequence[str] | None = "a9f3e1c2b408"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE admin_tokens VALIDATE CONSTRAINT admin_tokens_scopes_single")
    op.execute("ALTER TABLE admin_tokens VALIDATE CONSTRAINT admin_tokens_scopes_valid")


def downgrade() -> None:
    # Dev and tests only; production is fixed forward, never downgraded (ADR-0024). A validated
    # CHECK stays validated: NOT VALID can't be restored, and nothing depends on it.
    pass
