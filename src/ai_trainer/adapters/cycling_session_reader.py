"""Reads an athlete's cycling sessions for the History page (ADR-0032, tickets #932 and #933): the
span of each session's logs and its rides, from the payload that stays cycling's record, so a ride
saved before `cycling_rides` existed shows too. The statement filters by `user_id` (ADR-0022
invariant 6)."""

import logging
from collections.abc import Callable, Mapping, Sequence
from datetime import date, datetime
from uuid import UUID

from sqlalchemy import Select
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.orm import TrainingSessionOrm
from ai_trainer.adapters.training_session_repository import select_spans
from ai_trainer.domain.history import StoredRideSession
from ai_trainer.domain.sports.cycling.imports import CYCLING_SPORT_ID
from ai_trainer.domain.sports.cycling.payload import Ride, upcast_cycling_payload
from ai_trainer.domain.training import SessionSpan

logger = logging.getLogger(__name__)


def _rides(session_id: UUID, payload: Mapping[str, object], version: int) -> tuple[Ride, ...]:
    """The payload's rides, or none when it no longer reads: one bad row must not take the
    athlete's whole history down with it."""
    try:
        return tuple(upcast_cycling_payload(payload, version=version).activities)
    except ValueError:
        # The error itself quotes the athlete's values, so it is left out (ADR-0030).
        logger.warning(
            "cycling session %s (payload v%s) no longer reads; History shows it with no rides",
            session_id,
            version,
        )
        return ()


class SqlAlchemyRideSessionReader:
    """Implements `RideSessionReaderPort` and `RideSessionRangeReaderPort`."""

    def __init__(self, session_factory: Callable[[], AsyncSession]) -> None:
        self._session_factory = session_factory

    async def list_sessions(self, user_id: UUID) -> Sequence[StoredRideSession]:
        return await self._read(select_spans(user_id))

    async def get_session(self, user_id: UUID, session_id: UUID) -> StoredRideSession | None:
        found = await self._read(select_spans(user_id).where(TrainingSessionOrm.id == session_id))
        return found[0] if found else None

    async def list_sessions_in_range(
        self, user_id: UUID, *, start_date: date, end_date: date
    ) -> Sequence[StoredRideSession]:
        return await self._read(
            select_spans(user_id).where(
                TrainingSessionOrm.occurred_on >= start_date,
                TrainingSessionOrm.occurred_on <= end_date,
            )
        )

    async def _read(
        self, spans: Select[UUID, date, datetime, datetime, UUID | None]
    ) -> Sequence[StoredRideSession]:
        """The cycling sessions `spans` selects, with their rides."""
        query = spans.add_columns(
            TrainingSessionOrm.updated_at,
            TrainingSessionOrm.started_at,
            TrainingSessionOrm.payload,
            TrainingSessionOrm.payload_version,
            TrainingSessionOrm.duration_min,
            TrainingSessionOrm.rpe,
        ).where(TrainingSessionOrm.sport_id == CYCLING_SPORT_ID)
        async with self._session_factory() as db:
            rows = (await db.execute(query)).all()
        return [
            StoredRideSession(
                span=SessionSpan(
                    id=session_id,
                    occurred_on=occurred_on,
                    first_logged_at=first_logged_at,
                    last_logged_at=last_logged_at,
                    athlete_venue_id=venue_id,
                ),
                updated_at=updated_at,
                started_at=started_at,
                rides=_rides(session_id, payload, version),
                duration_min=duration_min,
                rpe=rpe,
            )
            for (
                session_id,
                occurred_on,
                first_logged_at,
                last_logged_at,
                venue_id,
                updated_at,
                started_at,
                payload,
                version,
                duration_min,
                rpe,
            ) in rows
        ]
