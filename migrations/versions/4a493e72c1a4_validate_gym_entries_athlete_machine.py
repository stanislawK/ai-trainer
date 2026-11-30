"""validate gym entries athlete machine

Revision ID: 4a493e72c1a4
Revises: 28728c306976
Create Date: 2026-11-30 13:05:00.000000

Expand only (ADR-0024), second of two for #676 (ADR-0037): the entries' index on their machine
is built concurrently, and the foreign key `28728c306976` added NOT VALID is validated. The
autocommit block comes first, so it also commits the NOT VALID key and the VALIDATE scan runs in
a later transaction than the lock ADD CONSTRAINT took. Every existing entry's
`athlete_machine_id` is NULL, so validation can't fail. Reads only: no row is written.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "4a493e72c1a4"
down_revision: str | Sequence[str] | None = "28728c306976"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_INDEX = "ix_gym_exercise_entries_user_id_athlete_machine_id"
_FK = "gym_exercise_entries_athlete_machine_id_user_id_fkey"


def upgrade() -> None:
    # Progress per machine (B50) and the SET NULL on a machine's delete; partial, as most
    # entries have no machine.
    with op.get_context().autocommit_block():
        op.create_index(
            _INDEX,
            "gym_exercise_entries",
            ["user_id", "athlete_machine_id"],
            postgresql_where=sa.text("athlete_machine_id IS NOT NULL"),
            postgresql_concurrently=True,
            if_not_exists=True,
        )
    op.execute(f"ALTER TABLE gym_exercise_entries VALIDATE CONSTRAINT {_FK}")


def downgrade() -> None:
    # Dev and tests only; production is fixed forward, never downgraded (ADR-0024). A validated
    # key stays validated: NOT VALID can't be restored, and nothing depends on it.
    with op.get_context().autocommit_block():
        op.drop_index(
            _INDEX,
            table_name="gym_exercise_entries",
            postgresql_concurrently=True,
            if_exists=True,
        )
