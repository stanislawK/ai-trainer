"""add chat messages conversation key

Revision ID: d5a2f7c1e936
Revises: c8e4a1b0d725
Create Date: 2026-12-24 14:00:00.000000

Expand only (ADR-0024), first of two for #812: the unique index the routing decisions' composite
foreign key points at (ADR-0039 invariant 1). `id` is already the primary key, so no two rows can
clash. Built concurrently, so chat writes are not blocked; an interrupted build leaves an INVALID
index, dropped here before the retry. Reads only: no row is written.
"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "d5a2f7c1e936"
down_revision: str | Sequence[str] | None = "c8e4a1b0d725"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_INDEX = "ix_chat_messages_id_conversation_id_user_id"


def _drop() -> None:
    op.drop_index(_INDEX, table_name="chat_messages", postgresql_concurrently=True, if_exists=True)


def upgrade() -> None:
    with op.get_context().autocommit_block():
        _drop()
        op.create_index(
            _INDEX,
            "chat_messages",
            ["id", "conversation_id", "user_id"],
            unique=True,
            postgresql_concurrently=True,
            if_not_exists=True,
        )


def downgrade() -> None:
    # Dev and tests only; production is fixed forward, never downgraded (ADR-0024).
    with op.get_context().autocommit_block():
        _drop()
