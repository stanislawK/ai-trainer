import uuid

from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, ForeignKeyConstraint
from sqlalchemy.orm import Mapped, mapped_column

from ai_trainer.adapters.orm.base import Base

_INTENT_KINDS = (
    "'log_session', 'edit_session', 'ask_training_question', 'request_plan', 'adjust_plan',"
    " 'request_report', 'update_profile', 'wellbeing_or_injury', 'chitchat', 'unclear'"
)


class RoutingDecisionAccountOrm(Base):
    """The accounts `ROUTING_DECISION_USER_IDS` names, copied at startup (ADR-0039). A decision
    points here, so removing an account removes its decisions, one being written included."""

    __tablename__ = "routing_decision_accounts"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )


class RoutingDecisionOrm(Base):
    """One decision about an athlete's message, in closed sets only (ADR-0039 invariant 4).
    `sport` and `tool_name` have no CHECK list, so a new one needs no migration (ADR-0006); the
    domain type holds them to the registered ones."""

    __tablename__ = "routing_decisions"
    __table_args__ = (
        # The message is the user's own, in that conversation, which is theirs too (invariant 1).
        ForeignKeyConstraint(
            ["message_id", "conversation_id", "user_id"],
            ["chat_messages.id", "chat_messages.conversation_id", "chat_messages.user_id"],
            name="routing_decisions_message_id_conversation_id_user_id_fkey",
            ondelete="CASCADE",
        ),
        CheckConstraint("sequence >= 1", name="routing_decisions_sequence"),
        CheckConstraint("stage IN ('router', 'safety', 'tool')", name="routing_decisions_stage"),
        CheckConstraint(
            "stage_outcome IN ('completed', 'skipped', 'failed')",
            name="routing_decisions_stage_outcome",
        ),
        CheckConstraint(f"intent_kind IN ({_INTENT_KINDS})", name="routing_decisions_intent_kind"),
        CheckConstraint(
            "safety_result IN ('pain', 'no_pain')", name="routing_decisions_safety_result"
        ),
        CheckConstraint(
            "tool_outcome IN ('success', 'unsuccessful')", name="routing_decisions_tool_outcome"
        ),
        # A value only on the completed stage that decides it; a failed tool keeps its name.
        CheckConstraint(
            "(intent_kind IS NOT NULL) = (stage = 'router' AND stage_outcome = 'completed')"
            " AND (sport IS NULL OR (intent_kind IS NOT NULL AND intent_kind = 'log_session'))"
            " AND (safety_result IS NOT NULL) = (stage = 'safety' AND stage_outcome = 'completed')"
            " AND (tool_name IS NOT NULL) = (stage = 'tool' AND stage_outcome <> 'skipped')"
            " AND (tool_outcome IS NOT NULL) = (stage = 'tool' AND stage_outcome = 'completed')",
            name="routing_decisions_values_fit_stage",
        ),
    )

    message_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    # From 1 within the message; a retried message continues it.
    sequence: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        ForeignKey("routing_decision_accounts.user_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    conversation_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    stage: Mapped[str] = mapped_column(nullable=False)
    stage_outcome: Mapped[str] = mapped_column(nullable=False)
    intent_kind: Mapped[str | None] = mapped_column(nullable=True)
    sport: Mapped[str | None] = mapped_column(nullable=True)
    safety_result: Mapped[str | None] = mapped_column(nullable=True)
    tool_name: Mapped[str | None] = mapped_column(nullable=True)
    tool_outcome: Mapped[str | None] = mapped_column(nullable=True)
