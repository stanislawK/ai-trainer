from collections.abc import Callable, Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.orm import (
    ChatMessageOrm,
    ConversationOrm,
    RoutingDecisionAccountOrm,
    RoutingDecisionOrm,
    UserOrm,
)
from ai_trainer.domain.field_export import StoredDecision
from ai_trainer.domain.routing_decisions import TOOL_NAMES, RoutingDecision


class SqlAlchemyRoutingDecisionRepository:
    """Implements `RoutingDecisionRepositoryPort` (ADR-0039). The foreign key to the account row
    settles a race with a removal: the write is cascaded away, or it fails."""

    def __init__(self, session_factory: Callable[[], AsyncSession]) -> None:
        self._session_factory = session_factory

    async def sync_accounts(self, user_ids: Sequence[UUID]) -> None:
        listed = select(UserOrm.id).where(UserOrm.id.in_(user_ids))
        async with self._session_factory() as session:
            await session.execute(
                delete(RoutingDecisionAccountOrm).where(
                    RoutingDecisionAccountOrm.user_id.not_in(user_ids)
                )
            )
            await session.execute(
                insert(RoutingDecisionAccountOrm)
                .from_select(["user_id"], listed)
                .on_conflict_do_nothing()
            )
            await session.commit()

    async def append(
        self,
        user_id: UUID,
        conversation_id: UUID,
        message_id: UUID,
        decisions: Sequence[RoutingDecision],
    ) -> None:
        async with self._session_factory() as session:
            # The user before the message, the order an account deletion takes them in: the other
            # way round, the insert's foreign key check and the deletion wait for each other.
            await session.execute(
                select(UserOrm.id)
                .where(UserOrm.id == user_id)
                .with_for_update(read=True, key_share=True)
            )
            # Held to the commit, so two attempts at one message never take the same sequence;
            # NO KEY UPDATE, so a draft or a card pointing at the message does not wait for it.
            own = await session.scalar(
                select(ChatMessageOrm.id)
                .where(
                    ChatMessageOrm.id == message_id,
                    ChatMessageOrm.conversation_id == conversation_id,
                    ChatMessageOrm.user_id == user_id,
                )
                .with_for_update(key_share=True)
            )
            if own is None:
                return
            last = await session.scalar(
                select(func.max(RoutingDecisionOrm.sequence)).where(
                    RoutingDecisionOrm.message_id == message_id,
                    RoutingDecisionOrm.user_id == user_id,
                )
            )
            session.add_all(
                RoutingDecisionOrm(
                    user_id=user_id,
                    conversation_id=conversation_id,
                    message_id=message_id,
                    sequence=sequence,
                    **decision.model_dump(),
                )
                for sequence, decision in enumerate(decisions, start=(last or 0) + 1)
            )
            await session.commit()

    async def list_for_messages(
        self,
        user_id: UUID,
        message_ids: Sequence[UUID],
        *,
        active_since: datetime,
        limit: int,
    ) -> Sequence[StoredDecision]:
        statement = (
            select(RoutingDecisionOrm)
            .join(
                ConversationOrm,
                and_(
                    ConversationOrm.id == RoutingDecisionOrm.conversation_id,
                    ConversationOrm.user_id == user_id,
                ),
            )
            .join(
                ChatMessageOrm,
                and_(
                    ChatMessageOrm.id == RoutingDecisionOrm.message_id,
                    ChatMessageOrm.user_id == user_id,
                ),
            )
            .where(
                RoutingDecisionOrm.user_id == user_id,
                RoutingDecisionOrm.message_id.in_(message_ids),
                ConversationOrm.last_message_at >= active_since,
                # The column has no closed set, so a row can outlive its tool's name.
                or_(
                    RoutingDecisionOrm.tool_name.is_(None),
                    RoutingDecisionOrm.tool_name.in_(TOOL_NAMES),
                ),
            )
            .order_by(
                ChatMessageOrm.created_at.desc(),
                ChatMessageOrm.id.desc(),
                RoutingDecisionOrm.sequence.desc(),
            )
            .limit(limit)
        )
        async with self._session_factory() as session:
            rows = (await session.scalars(statement)).all()
        return [
            StoredDecision(
                message_id=row.message_id,
                decision=RoutingDecision.model_validate(
                    {name: getattr(row, name) for name in RoutingDecision.model_fields}
                ),
            )
            for row in rows
        ]
