"""Reads an athlete's climbing sessions for the History page (ADR-0032, ticket #977): the span of
each session's logs, its climbs and drills from the payload that stays climbing's record, and its
gym's full grading via a user-scoped outer join on `athlete_venues` (ADR-0022 invariant 6,
ADR-0027)."""

import logging
from collections.abc import Callable, Mapping, Sequence
from datetime import date, datetime
from uuid import UUID

from sqlalchemy import Select
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.orm import AthleteVenueOrm, TrainingSessionOrm
from ai_trainer.adapters.training_session_repository import select_spans
from ai_trainer.adapters.venue_repository import _to_domain as venue_to_domain
from ai_trainer.domain.history import StoredClimbingSession
from ai_trainer.domain.sports.climbing.payload import (
    CLIMBING_SPORT_ID,
    ClimbingPayload,
    LoggedActivity,
)
from ai_trainer.domain.training import SessionSpan

logger = logging.getLogger(__name__)


def _activities(
    session_id: UUID, payload: Mapping[str, object], version: int
) -> tuple[tuple[LoggedActivity, ...], bool]:
    """The payload's climbs and drills, and whether it could not be read: one bad row must not
    take the athlete's whole history down with it."""
    try:
        return tuple(ClimbingPayload.model_validate(payload).activities), False
    except ValueError:
        # The error itself quotes the athlete's values, so it is left out (ADR-0030).
        logger.warning(
            "climbing session %s (payload v%s) no longer reads; History shows it unreadable",
            session_id,
            version,
        )
        return (), True


class SqlAlchemyClimbingSessionReader:
    """Implements `ClimbingSessionReaderPort`."""

    def __init__(self, session_factory: Callable[[], AsyncSession]) -> None:
        self._session_factory = session_factory

    async def list_sessions(self, user_id: UUID) -> Sequence[StoredClimbingSession]:
        return await self._read(select_spans(user_id))

    async def get_session(self, user_id: UUID, session_id: UUID) -> StoredClimbingSession | None:
        found = await self._read(select_spans(user_id).where(TrainingSessionOrm.id == session_id))
        return found[0] if found else None

    async def _read(
        self, spans: Select[UUID, date, datetime, datetime, UUID | None]
    ) -> Sequence[StoredClimbingSession]:
        """The climbing sessions `spans` selects, with their climbs, drills and optional gym."""
        query = (
            spans.add_columns(
                TrainingSessionOrm.updated_at,
                TrainingSessionOrm.payload,
                TrainingSessionOrm.payload_version,
                TrainingSessionOrm.duration_min,
                TrainingSessionOrm.rpe,
                AthleteVenueOrm,
            )
            .outerjoin(
                AthleteVenueOrm,
                (AthleteVenueOrm.id == TrainingSessionOrm.athlete_venue_id)
                & (AthleteVenueOrm.user_id == TrainingSessionOrm.user_id),
            )
            .where(TrainingSessionOrm.sport_id == CLIMBING_SPORT_ID)
            .group_by(TrainingSessionOrm.id, AthleteVenueOrm.id)
        )
        async with self._session_factory() as db:
            rows = (await db.execute(query)).all()
        result: list[StoredClimbingSession] = []
        for (
            session_id,
            occurred_on,
            first_logged_at,
            last_logged_at,
            venue_id,
            updated_at,
            payload,
            version,
            duration_min,
            rpe,
            venue_row,
        ) in rows:
            activities, unreadable = _activities(session_id, payload, version)
            result.append(
                StoredClimbingSession(
                    span=SessionSpan(
                        id=session_id,
                        occurred_on=occurred_on,
                        first_logged_at=first_logged_at,
                        last_logged_at=last_logged_at,
                        athlete_venue_id=venue_id,
                    ),
                    updated_at=updated_at,
                    activities=activities,
                    venue=None if venue_row is None else venue_to_domain(venue_row),
                    unreadable=unreadable,
                    duration_min=duration_min,
                    rpe=rpe,
                )
            )
        return result
