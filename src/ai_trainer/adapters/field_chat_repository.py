"""SQLAlchemy repository for the self-chat export (ADR-0038, #805)."""

from collections.abc import Callable, Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import and_, exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.orm import ChatMessageOrm, ConversationOrm
from ai_trainer.domain.chat import ChatRole
from ai_trainer.domain.field_export import StoredTurn


class SqlAlchemyFieldChatRepository:
    """Implements `FieldChatRepositoryPort`. Both tables are filtered on `user_id`."""

    def __init__(self, session_factory: Callable[[], AsyncSession]) -> None:
        self._session_factory = session_factory

    async def list_turns(
        self,
        user_id: UUID,
        *,
        active_since: datetime,
        conversation_limit: int,
        turn_limit: int,
    ) -> Sequence[StoredTurn]:
        own_messages = and_(
            ChatMessageOrm.user_id == user_id,
            ChatMessageOrm.conversation_id == ConversationOrm.id,
        )
        recent = (
            select(ConversationOrm.id, ConversationOrm.created_at, ConversationOrm.last_message_at)
            .where(
                ConversationOrm.user_id == user_id,
                ConversationOrm.last_message_at >= active_since,
                # One with no message yet would take a place under the limit and show nothing.
                exists().where(own_messages),
            )
            .order_by(ConversationOrm.last_message_at.desc(), ConversationOrm.id.desc())
            .limit(conversation_limit)
            .subquery()
        )
        statement = (
            select(
                recent.c.id,
                recent.c.created_at.label("started_at"),
                recent.c.last_message_at,
                ChatMessageOrm.role,
                ChatMessageOrm.text,
                ChatMessageOrm.sports,
                ChatMessageOrm.template_id,
                ChatMessageOrm.template_version,
                ChatMessageOrm.created_at,
            )
            .join(
                ChatMessageOrm,
                and_(
                    ChatMessageOrm.user_id == user_id,
                    ChatMessageOrm.conversation_id == recent.c.id,
                ),
            )
            .order_by(
                recent.c.last_message_at.desc(),
                recent.c.id.desc(),
                ChatMessageOrm.created_at.desc(),
                ChatMessageOrm.id.desc(),
            )
            .limit(turn_limit)
        )
        async with self._session_factory() as session:
            rows = (await session.execute(statement)).all()
        return [
            StoredTurn(
                conversation_id=row.id,
                started_at=row.started_at,
                last_message_at=row.last_message_at,
                role=ChatRole(row.role),
                text=row.text,
                sports=tuple(row.sports or ()),
                template_id=row.template_id,
                template_version=row.template_version,
                created_at=row.created_at,
            )
            for row in rows
        ]
