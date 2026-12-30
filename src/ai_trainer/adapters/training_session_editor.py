"""The athlete's edit and delete of a saved session (PRD 0011 B4, ADR-0022, ADR-0032, tickets #516
and #518). An edit is one transaction that locks the session's row, refuses the edit if its
`updated_at` is not the one the form was rendered with, has the sport's `ActivityStore` replace its
activities, and writes the payload it keeps, the session's length when the edit moves it (#933), the
payload's version when the edit states it (#978), and `updated_at` from the clock. A delete is one
transaction that locks the session's drafts, stamps those that made it with `session_deleted_at`
(#931), and deletes the session's row: its sources and its sport's rows go by their cascades, and
the drafts keep their row with `session_id` set to NULL. Every statement filters by `user_id`
(ADR-0022 invariant 6)."""

from collections.abc import Callable, Mapping
from datetime import datetime
from uuid import UUID

from pydantic import JsonValue
from sqlalchemy import delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.activity_stores import ActivityStore
from ai_trainer.adapters.orm import SessionDraftOrm, TrainingSessionOrm
from ai_trainer.application.ports.activities import EditedActivities
from ai_trainer.application.ports.clock import ClockPort
from ai_trainer.domain.history import SessionChangedError, SessionLength
from ai_trainer.domain.training import SessionNotFoundError


class SqlAlchemySessionEditor:
    """Implements `SessionEditorPort`."""

    def __init__(
        self,
        session_factory: Callable[[], AsyncSession],
        *,
        stores: Callable[[str], ActivityStore],
        clock: ClockPort,
    ) -> None:
        self._session_factory = session_factory
        self._stores = stores
        self._clock = clock

    async def replace_activities(
        self,
        user_id: UUID,
        session_id: UUID,
        *,
        sport_id: str,
        payload: Mapping[str, JsonValue],
        expected_updated_at: datetime,
        length: SessionLength | None = None,
        payload_version: int | None = None,
    ) -> None:
        async with self._session_factory() as db:
            training = await db.scalar(
                select(TrainingSessionOrm)
                .where(
                    TrainingSessionOrm.id == session_id,
                    TrainingSessionOrm.user_id == user_id,
                    TrainingSessionOrm.sport_id == sport_id,
                )
                .with_for_update()
            )
            if training is None:
                raise SessionNotFoundError(session_id)
            if training.updated_at != expected_updated_at:
                raise SessionChangedError(session_id)
            training.payload = await self._stores(sport_id).replace(
                db,
                user_id,
                EditedActivities(
                    session_id=session_id, session_payload=training.payload, payload=payload
                ),
            )
            if length is not None:
                training.duration_min = length.duration_min
            if payload_version is not None:
                training.payload_version = payload_version
            training.updated_at = self._clock.now()
            await db.commit()


class SqlAlchemySessionDeleter:
    """Implements `SessionDeleterPort`. It locks the drafts that made the session, and those that
    would add to it, then the session, as a chat undo and a confirm do: it waits for them, and a
    draft confirmed meanwhile is stamped too. The row lock the `DELETE` takes orders it with an
    edit (`SELECT ... FOR UPDATE` above)."""

    def __init__(self, session_factory: Callable[[], AsyncSession], *, clock: ClockPort) -> None:
        self._session_factory = session_factory
        self._clock = clock

    async def delete(self, user_id: UUID, session_id: UUID) -> None:
        async with self._session_factory() as db:
            await db.execute(
                select(SessionDraftOrm.id)
                .where(
                    SessionDraftOrm.user_id == user_id,
                    or_(
                        SessionDraftOrm.session_id == session_id,
                        # The `DELETE` clears this reference, so it needs the row's lock too.
                        SessionDraftOrm.extends_session_id == session_id,
                    ),
                )
                .order_by(SessionDraftOrm.id)
                .with_for_update()
            )
            await db.execute(
                update(SessionDraftOrm)
                .where(SessionDraftOrm.user_id == user_id, SessionDraftOrm.session_id == session_id)
                .values(session_deleted_at=self._clock.now())
            )
            deleted = await db.scalar(
                delete(TrainingSessionOrm)
                .where(TrainingSessionOrm.id == session_id, TrainingSessionOrm.user_id == user_id)
                .returning(TrainingSessionOrm.id)
            )
            if deleted is None:
                raise SessionNotFoundError(session_id)
            await db.commit()
