import logging
from collections.abc import Callable, Sequence
from datetime import datetime
from itertools import takewhile
from uuid import UUID

from pydantic import TypeAdapter, ValidationError
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.orm import ChatMessageOrm
from ai_trainer.domain.chat import ChatMessage, ChatRole
from ai_trainer.domain.knowledge_search import CitedSource

# Replies to one message are a handful of parts (ADR-0008); this only bounds the read.
_MAX_REPLY_PARTS = 20
_SOURCES = TypeAdapter(tuple[CitedSource, ...])

logger = logging.getLogger(__name__)


def _sources(stored: Sequence[object] | None) -> tuple[CitedSource, ...]:
    """A cited reply's sources, read row by row. The snapshot outlives the source, so a later
    change to the tiers or locators can leave an old row unreadable: that row drops out, never
    the conversation (#428 review)."""
    sources: list[CitedSource] = []
    for row in stored or ():
        try:
            sources.append(CitedSource.model_validate(row))
        except ValidationError:
            logger.warning("a stored source no longer reads; it is left out of the reply")
    return tuple(sources)


def _to_domain(row: ChatMessageOrm) -> ChatMessage:
    return ChatMessage(
        id=row.id,
        conversation_id=row.conversation_id,
        role=ChatRole(row.role),
        text=row.text,
        created_at=row.created_at,
        sports=tuple(row.sports or ()),
        template_id=row.template_id,
        template_version=row.template_version,
        sources=_sources(row.sources),
    )


message_to_domain = _to_domain


def new_message_row(
    user_id: UUID,
    conversation_id: UUID,
    role: ChatRole,
    text: str,
    created_at: datetime,
    *,
    sports: Sequence[str] = (),
    template_id: str | None = None,
    template_version: int | None = None,
    sources: Sequence[CitedSource] = (),
) -> ChatMessageOrm:
    return ChatMessageOrm(
        user_id=user_id,
        conversation_id=conversation_id,
        role=role.value,
        text=text,
        created_at=created_at,
        sports=list(sports) if role is ChatRole.ASSISTANT else None,
        template_id=template_id,
        template_version=template_version,
        # Null, not an empty list, on a message that cites nothing.
        sources=_SOURCES.dump_python(tuple(sources), mode="json") if sources else None,
    )


class SqlAlchemyChatRepository:
    """Implements `ChatRepositoryPort` (ADR-0004: repositories live in adapters/)."""

    def __init__(self, session_factory: Callable[[], AsyncSession]) -> None:
        self._session_factory = session_factory

    async def add(
        self,
        user_id: UUID,
        conversation_id: UUID,
        role: ChatRole,
        text: str,
        created_at: datetime,
        *,
        sports: Sequence[str] = (),
        template_id: str | None = None,
        template_version: int | None = None,
        sources: Sequence[CitedSource] = (),
    ) -> ChatMessage:
        async with self._session_factory() as session:
            row = new_message_row(
                user_id,
                conversation_id,
                role,
                text,
                created_at,
                sports=sports,
                template_id=template_id,
                template_version=template_version,
                sources=sources,
            )
            session.add(row)
            # Flushed, not read after the commit: a committed row's attributes expire.
            await session.flush()
            message = message_to_domain(row)
            await session.commit()
            return message

    async def get(self, user_id: UUID, message_id: UUID) -> ChatMessage | None:
        async with self._session_factory() as session:
            row = await session.scalar(
                select(ChatMessageOrm).where(
                    ChatMessageOrm.user_id == user_id, ChatMessageOrm.id == message_id
                )
            )
            return None if row is None else _to_domain(row)

    async def list_recent(
        self, user_id: UUID, conversation_id: UUID, limit: int
    ) -> Sequence[ChatMessage]:
        async with self._session_factory() as session:
            rows = await session.scalars(
                select(ChatMessageOrm)
                .where(
                    ChatMessageOrm.user_id == user_id,
                    ChatMessageOrm.conversation_id == conversation_id,
                )
                .order_by(ChatMessageOrm.created_at.desc(), ChatMessageOrm.id.desc())
                .limit(limit)
            )
            return [_to_domain(row) for row in reversed(rows.all())]

    async def list_before(
        self, user_id: UUID, before: ChatMessage, limit: int
    ) -> Sequence[ChatMessage]:
        async with self._session_factory() as session:
            rows = await session.scalars(
                select(ChatMessageOrm)
                .where(
                    ChatMessageOrm.user_id == user_id,
                    ChatMessageOrm.conversation_id == before.conversation_id,
                    ChatMessageOrm.created_at < before.created_at,
                )
                .order_by(ChatMessageOrm.created_at.desc(), ChatMessageOrm.id.desc())
                .limit(limit)
            )
            return [_to_domain(row) for row in reversed(rows.all())]

    async def list_replies(self, user_id: UUID, to: ChatMessage) -> Sequence[ChatMessage]:
        async with self._session_factory() as session:
            rows = await session.scalars(
                select(ChatMessageOrm)
                .where(
                    ChatMessageOrm.user_id == user_id,
                    ChatMessageOrm.conversation_id == to.conversation_id,
                    ChatMessageOrm.created_at > to.created_at,
                )
                .order_by(ChatMessageOrm.created_at, ChatMessageOrm.id)
                .limit(_MAX_REPLY_PARTS)
            )
            messages = (_to_domain(row) for row in rows.all())
            return list(takewhile(lambda message: message.role is ChatRole.ASSISTANT, messages))

    async def replace_part(
        self,
        user_id: UUID,
        message_id: UUID,
        *,
        expected_template_id: str,
        text: str,
        template_id: str,
        template_version: int,
    ) -> ChatMessage | None:
        async with self._session_factory() as session:
            # One conditional UPDATE: of two retries at once, only the first finds the template.
            row = await session.scalar(
                update(ChatMessageOrm)
                .where(
                    ChatMessageOrm.user_id == user_id,
                    ChatMessageOrm.id == message_id,
                    ChatMessageOrm.template_id == expected_template_id,
                )
                .values(text=text, template_id=template_id, template_version=template_version)
                .returning(ChatMessageOrm)
            )
            message = None if row is None else _to_domain(row)
            await session.commit()
            return message
