from collections.abc import Callable
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import column, func, or_, select, true, union
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.chat_repository import new_message_row
from ai_trainer.adapters.orm import ConversationOrm, CyclingRideOrm, SessionDraftOrm, UserOrm
from ai_trainer.adapters.session_draft_lifecycle import DISCARDED, PENDING
from ai_trainer.application.ports.cycling_platform import RideImport, RideImports
from ai_trainer.domain.chat import ChatRole, conversation_title
from ai_trainer.domain.training import RIDES_IMPORTED_TEMPLATE_ID

# The reply is read back by a later `created_at` than the line it answers, and the cards by
# theirs, so each row of one import is a microsecond after the one before.
_TICK = timedelta(microseconds=1)


class SqlAlchemyRideImportRepository:
    """Implements `RideImportsPort` in one transaction (ADR-0040). Every statement is filtered
    by `user_id`."""

    def __init__(self, session_factory: Callable[[], AsyncSession]) -> None:
        self._session_factory = session_factory

    async def add_new(self, user_id: UUID, imports: RideImports, *, now: datetime) -> int:
        async with self._session_factory() as session:
            # Two syncs of one athlete take turns, so the second sees what the first stored.
            await session.execute(select(UserOrm.id).where(UserOrm.id == user_id).with_for_update())
            known = await _known_ids(session, user_id, imports.provider)
            new = {
                ride.external_id: ride for ride in imports.rides if ride.external_id not in known
            }
            if new:
                await _add_conversation(session, user_id, imports, list(new.values()), now)
                await session.commit()
            return len(new)


async def _known_ids(session: AsyncSession, user_id: UUID, provider: str) -> set[str]:
    """The rides the athlete has saved, left pending, discarded or deleted from History (#931).
    One statement, so a confirm or a delete that commits meanwhile is seen on one side or the
    other."""
    saved = select(CyclingRideOrm.external_activity_id).where(
        CyclingRideOrm.user_id == user_id, CyclingRideOrm.external_provider == provider
    )
    rides = func.jsonb_array_elements(SessionDraftOrm.draft["payload"]["activities"]).table_valued(
        column("value", JSONB), name="rides"
    )
    ride = rides.c.value
    drafted = (
        select(ride["external_activity_id"].astext)
        .select_from(SessionDraftOrm)
        .join(rides, true())
        .where(
            SessionDraftOrm.user_id == user_id,
            SessionDraftOrm.template_id == RIDES_IMPORTED_TEMPLATE_ID,
            or_(
                SessionDraftOrm.status.in_((PENDING, DISCARDED)),
                SessionDraftOrm.session_deleted_at.is_not(None),
            ),
            ride["external_provider"].astext == provider,
        )
    )
    return set((await session.scalars(union(saved, drafted))).all())


async def _add_conversation(
    session: AsyncSession,
    user_id: UUID,
    imports: RideImports,
    rides: list[RideImport],
    now: datetime,
) -> None:
    replied_at = now + _TICK
    conversation = ConversationOrm(
        user_id=user_id,
        title=conversation_title(imports.request),
        created_at=now,
        last_message_at=replied_at,
    )
    session.add(conversation)
    await session.flush()
    request = new_message_row(user_id, conversation.id, ChatRole.USER, imports.request, now)
    template = imports.reply.template
    reply = new_message_row(
        user_id,
        conversation.id,
        ChatRole.ASSISTANT,
        imports.reply.text,
        replied_at,
        sports=(imports.sport_id,),
        template_id=template.id,
        template_version=template.version,
    )
    session.add_all((request, reply))
    await session.flush()
    session.add_all(
        SessionDraftOrm(
            user_id=user_id,
            conversation_id=conversation.id,
            message_id=request.id,
            sport_id=imports.sport_id,
            draft=ride.draft.model_dump(mode="json"),
            payload_version=imports.payload_version,
            status=PENDING,
            template_id=template.id,
            template_version=template.version,
            created_at=replied_at + _TICK * order,
        )
        for order, ride in enumerate(rides, start=1)
    )
    await session.flush()
