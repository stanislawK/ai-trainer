"""SQLAlchemy repository for the self-chat export (ADR-0038, #805, #806)."""

from collections.abc import Callable, Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import and_, exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.orm import (
    ChatMessageOrm,
    ConversationOrm,
    FeedbackEventOrm,
    SessionDraftOrm,
)
from ai_trainer.adapters.session_draft_lifecycle import DISCARDED
from ai_trainer.domain.chat import ChatRole
from ai_trainer.domain.feedback import FeedbackKind
from ai_trainer.domain.field_export import StoredFieldDraft, StoredTurn


class SqlAlchemyFieldChatRepository:
    """Implements `FieldChatRepositoryPort`. Every table is filtered on `user_id`."""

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
                ChatMessageOrm.id.label("message_id"),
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
                id=row.message_id,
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

    async def list_drafts(
        self, user_id: UUID, message_ids: Sequence[UUID], *, limit: int
    ) -> Sequence[StoredFieldDraft]:
        edited = exists().where(
            FeedbackEventOrm.user_id == user_id,
            FeedbackEventOrm.draft_id == SessionDraftOrm.id,
            FeedbackEventOrm.kind == FeedbackKind.DRAFT_EDITED.value,
        )
        statement = (
            select(
                SessionDraftOrm.message_id,
                SessionDraftOrm.proposed_draft,
                SessionDraftOrm.draft,
                SessionDraftOrm.status,
                SessionDraftOrm.session_id,
                edited.label("edited"),
            )
            .where(
                SessionDraftOrm.user_id == user_id,
                SessionDraftOrm.message_id.in_(message_ids),
            )
            .order_by(SessionDraftOrm.created_at.desc(), SessionDraftOrm.id.desc())
            .limit(limit)
        )
        async with self._session_factory() as session:
            rows = (await session.execute(statement)).all()
        return [
            StoredFieldDraft(
                message_id=row.message_id,
                proposed=row.proposed_draft,
                # An undo or a deleted session clears `session_id`: no approved label is left.
                confirmed=None if row.session_id is None else row.draft,
                edited=row.edited,
                # The status, not the best-effort event.
                discarded=row.status == DISCARDED,
            )
            for row in rows
        ]
