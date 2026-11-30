"""add athlete machines

Revision ID: 28728c306976
Revises: d076e3a63f7b
Create Date: 2026-11-30 13:00:00.000000

The athlete's machines of ADR-0037 (#676), first of two: a new user-owned `athlete_machines`
table, gone with the account (G7), and `gym_exercise_entries.athlete_machine_id`, keyed with
`user_id` so an entry can't point at another athlete's machine. Deleting a machine clears only
the link: `ON DELETE SET NULL (athlete_machine_id)`, as an entry's band does.

Expand only (ADR-0024): a new table and a nullable column. The foreign key is added NOT VALID,
so the ALTER scans no existing row under its lock; `4a493e72c1a4` validates it and builds the
entries' index concurrently. Every existing entry reads `athlete_machine_id` NULL, which the key
accepts, and no payload is rewritten. Release N-1 never reads the new column or table, so an app
rollback stays safe.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "28728c306976"
down_revision: str | Sequence[str] | None = "d076e3a63f7b"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_FK = "gym_exercise_entries_athlete_machine_id_user_id_fkey"
# Normalised like `exercise_aliases.alias_norm`: what a typed "on the Technogym" is matched to.
_MATCH_TEXT = (
    "exercise_name_norm(label || ' ' || kind || coalesce(' ' || brand, '')"
    " || coalesce(' ' || model, ''))"
)


def upgrade() -> None:
    op.create_table(
        "athlete_machines",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("label", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("brand", sa.Text(), nullable=True),
        sa.Column("model", sa.Text(), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column(
            "match_text", sa.Text(), sa.Computed(_MATCH_TEXT, persisted=True), nullable=False
        ),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("last_used_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "user_id", name="athlete_machines_id_user_id_key"),
    )
    op.create_index("ix_athlete_machines_user_id", "athlete_machines", ["user_id"])
    op.create_index(
        "athlete_machines_user_id_label_key",
        "athlete_machines",
        ["user_id", sa.text("lower(label)")],
        unique=True,
    )
    op.create_index(
        "ix_athlete_machines_match_text_trgm",
        "athlete_machines",
        [sa.text("match_text gin_trgm_ops")],
        postgresql_using="gin",
    )
    op.add_column("gym_exercise_entries", sa.Column("athlete_machine_id", sa.Uuid(), nullable=True))
    op.execute(
        f"ALTER TABLE gym_exercise_entries ADD CONSTRAINT {_FK}"
        " FOREIGN KEY (athlete_machine_id, user_id)"
        " REFERENCES athlete_machines (id, user_id)"
        " ON DELETE SET NULL (athlete_machine_id) NOT VALID"
    )


def downgrade() -> None:
    # Dev and tests only; production is fixed forward, never downgraded (ADR-0024).
    op.drop_constraint(_FK, "gym_exercise_entries", type_="foreignkey")
    op.drop_column("gym_exercise_entries", "athlete_machine_id")
    op.drop_table("athlete_machines")
