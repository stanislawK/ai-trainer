"""Draft undo transaction (B4, ADR-0022, ticket #165): takes back a confirmed draft's own log,
locking the draft row first and then the training session."""

from collections.abc import Callable
from datetime import datetime
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.activity_stores import ActivityStore
from ai_trainer.adapters.orm import (
    ChatMessageOrm,
    TrainingSessionOrm,
    TrainingSessionSourceOrm,
)
from ai_trainer.adapters.session_draft_rows import locked_draft, with_span
from ai_trainer.application.ports.activities import LoggedActivities
from ai_trainer.domain.sports.base import ExtractionSpec
from ai_trainer.domain.training import SessionDraft, SessionNotFoundError, StoredDraft


async def undo(
    session: AsyncSession,
    user_id: UUID,
    draft_id: UUID,
    *,
    undone_at: datetime,
    spec_of: Callable[[str], ExtractionSpec],
    store_of: Callable[[str], ActivityStore],
) -> StoredDraft:
    """Takes back the draft's own log (B4, ticket #165): its source row goes, and so do the
    activities it brought, through its sport's `ActivityStore` (ADR-0032). When it was the
    session's last log, the session goes too, with its sources and a sport's own rows, and its
    other drafts' `session_id` is cleared by their own key (`SET NULL (session_id)`). The
    draft stays `confirmed` without a session. The draft row is locked first, then the
    session, as in a confirm, so a second undo waits for the first and then finds no
    session."""
    row = await locked_draft(session, user_id, draft_id)
    if row.session_id is None:
        raise SessionNotFoundError(draft_id)
    training = await session.scalar(
        select(TrainingSessionOrm)
        .where(
            TrainingSessionOrm.id == row.session_id,
            TrainingSessionOrm.user_id == user_id,
        )
        .with_for_update()
    )
    assert training is not None  # its key clears `session_id` when the session goes
    log = (
        await session.execute(
            select(ChatMessageOrm.text, ChatMessageOrm.created_at).where(
                ChatMessageOrm.id == row.message_id, ChatMessageOrm.user_id == user_id
            )
        )
    ).one()
    source_id = await session.scalar(
        select(TrainingSessionSourceOrm.id)
        .where(
            TrainingSessionSourceOrm.session_id == training.id,
            TrainingSessionSourceOrm.user_id == user_id,
            TrainingSessionSourceOrm.raw_text == log.text,
            TrainingSessionSourceOrm.logged_at == log.created_at,
        )
        .limit(1)
    )
    assert source_id is not None  # a confirmed draft's log has its source row in its session
    left = await session.scalar(
        select(func.count()).where(
            TrainingSessionSourceOrm.session_id == training.id,
            TrainingSessionSourceOrm.user_id == user_id,
            TrainingSessionSourceOrm.id != source_id,
        )
    )
    if left:
        # The sport takes back only this log's activities, before its source row goes.
        training.payload = await store_of(row.sport_id).withdraw(
            session,
            user_id,
            LoggedActivities(
                session_id=training.id,
                source_id=source_id,
                session_payload=training.payload,
                addition=SessionDraft.model_validate(row.draft).payload,
            ),
        )
        training.payload_version = spec_of(row.sport_id).payload_version
        training.updated_at = undone_at
        await session.execute(
            delete(TrainingSessionSourceOrm).where(
                TrainingSessionSourceOrm.id == source_id,
                TrainingSessionSourceOrm.user_id == user_id,
            )
        )
        row.session_id = None
        await session.flush()
    else:
        # Its sources and a sport's own rows go with it, by their keys.
        await session.execute(
            delete(TrainingSessionOrm).where(
                TrainingSessionOrm.id == training.id,
                TrainingSessionOrm.user_id == user_id,
            )
        )
        await session.refresh(row)
    undone = await with_span(session, user_id, row)
    await session.commit()
    return undone
