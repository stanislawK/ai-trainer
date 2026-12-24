"""add routing decisions

Revision ID: e6b3a8d2f047
Revises: d5a2f7c1e936
Create Date: 2026-12-24 14:05:00.000000

Expand only (ADR-0024), second of two for #812: `routing_decision_accounts`, the allow-listed
accounts, and `routing_decisions`, what the pipeline decided for their messages (ADR-0039). Both
are new and empty, and the previous release reads neither. No existing row is read or written.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e6b3a8d2f047"
down_revision: str | Sequence[str] | None = "d5a2f7c1e936"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "routing_decision_accounts",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id"),
    )
    op.create_table(
        "routing_decisions",
        sa.Column("message_id", sa.Uuid(), nullable=False),
        sa.Column("sequence", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("stage", sa.String(), nullable=False),
        sa.Column("stage_outcome", sa.String(), nullable=False),
        sa.Column("intent_kind", sa.String(), nullable=True),
        sa.Column("sport", sa.String(), nullable=True),
        sa.Column("safety_result", sa.String(), nullable=True),
        sa.Column("tool_name", sa.String(), nullable=True),
        sa.Column("tool_outcome", sa.String(), nullable=True),
        sa.CheckConstraint("sequence >= 1", name="routing_decisions_sequence"),
        sa.CheckConstraint("stage IN ('router', 'safety', 'tool')", name="routing_decisions_stage"),
        sa.CheckConstraint(
            "stage_outcome IN ('completed', 'skipped', 'failed')",
            name="routing_decisions_stage_outcome",
        ),
        sa.CheckConstraint(
            "intent_kind IN ('log_session', 'edit_session', 'ask_training_question',"
            " 'request_plan', 'adjust_plan', 'request_report', 'update_profile',"
            " 'wellbeing_or_injury', 'chitchat', 'unclear')",
            name="routing_decisions_intent_kind",
        ),
        sa.CheckConstraint(
            "safety_result IN ('pain', 'no_pain')", name="routing_decisions_safety_result"
        ),
        sa.CheckConstraint(
            "tool_outcome IN ('success', 'unsuccessful')", name="routing_decisions_tool_outcome"
        ),
        sa.CheckConstraint(
            "(intent_kind IS NOT NULL) = (stage = 'router' AND stage_outcome = 'completed')"
            " AND (sport IS NULL OR (intent_kind IS NOT NULL AND intent_kind = 'log_session'))"
            " AND (safety_result IS NOT NULL) = (stage = 'safety' AND stage_outcome = 'completed')"
            " AND (tool_name IS NOT NULL) = (stage = 'tool' AND stage_outcome <> 'skipped')"
            " AND (tool_outcome IS NOT NULL) = (stage = 'tool' AND stage_outcome = 'completed')",
            name="routing_decisions_values_fit_stage",
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        # A removed account takes its decisions with it, one being written included.
        sa.ForeignKeyConstraint(
            ["user_id"], ["routing_decision_accounts.user_id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["message_id", "conversation_id", "user_id"],
            ["chat_messages.id", "chat_messages.conversation_id", "chat_messages.user_id"],
            name="routing_decisions_message_id_conversation_id_user_id_fkey",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("message_id", "sequence"),
    )
    op.create_index("ix_routing_decisions_user_id", "routing_decisions", ["user_id"])


def downgrade() -> None:
    # Dev and tests only; production is fixed forward, never downgraded (ADR-0024).
    op.drop_table("routing_decisions")
    op.drop_table("routing_decision_accounts")
