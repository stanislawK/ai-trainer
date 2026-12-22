"""add admin token scopes

Revision ID: a9f3e1c2b408
Revises: dc96ecfcb196
Create Date: 2026-12-22 19:50:00.000000

Expand only (ADR-0024), first of two for #800 (ADR-0038): adds `scopes text[]` to `admin_tokens`
with a constant default `'{knowledge}'::text[]` so pre-migration tokens immediately read
`['knowledge']` with no table rewrite or backfill. Adds two CHECK constraints NOT VALID
(enforced on all new writes immediately):
- `admin_tokens_scopes_single`: `cardinality(scopes) = 1 AND array_ndims(scopes) = 1` (one 1D scope)
- `admin_tokens_scopes_valid`: `scopes <@ ARRAY['knowledge', 'ops:read', 'field:read']::text[]`

`c4d8b2e5a179` validates both constraints in a revision of its own. Release N-1's code does not
read `scopes` and writes through existing columns (receiving the default), so app rollback stays
safe (ADR-0024 invariant 4).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY

# revision identifiers, used by Alembic.
revision: str = "a9f3e1c2b408"
down_revision: str | Sequence[str] | None = "dc96ecfcb196"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "admin_tokens"
_CHECK_SINGLE = "admin_tokens_scopes_single"
_CHECK_VALID = "admin_tokens_scopes_valid"


def upgrade() -> None:
    op.add_column(
        _TABLE,
        sa.Column(
            "scopes",
            ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{knowledge}'::text[]"),
        ),
    )
    op.execute(
        f"ALTER TABLE {_TABLE} ADD CONSTRAINT {_CHECK_SINGLE} "
        "CHECK (cardinality(scopes) = 1 AND array_ndims(scopes) = 1) NOT VALID"
    )
    op.execute(
        f"ALTER TABLE {_TABLE} ADD CONSTRAINT {_CHECK_VALID} "
        "CHECK (scopes <@ ARRAY['knowledge', 'ops:read', 'field:read']::text[]) NOT VALID"
    )


def downgrade() -> None:
    # Dev and tests only; production is fixed forward, never downgraded (ADR-0024).
    op.drop_constraint(_CHECK_VALID, _TABLE, type_="check")
    op.drop_constraint(_CHECK_SINGLE, _TABLE, type_="check")
    op.drop_column(_TABLE, "scopes")
