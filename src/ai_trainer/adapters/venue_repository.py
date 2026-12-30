from collections.abc import Callable, Sequence
from datetime import datetime
from uuid import UUID

import psycopg
from pydantic import JsonValue
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.orm import AthleteVenueOrm, SessionDraftOrm, TrainingSessionOrm
from ai_trainer.adapters.orm.venues import VENUE_NAME_KEY
from ai_trainer.domain.venues import (
    DuplicateVenueNameError,
    Venue,
    VenueDetails,
    VenueGrading,
    VenueNotFoundError,
    carry_equivalents,
)


def _to_domain(row: AthleteVenueOrm) -> Venue:
    return Venue.model_validate(
        {
            "id": row.id,
            "name": row.name,
            "disciplines": row.disciplines,
            "boulder_grading": row.boulder_grading,
            "route_grading": row.route_grading,
        }
    )


def _json(grading: VenueGrading | None) -> dict[str, JsonValue] | None:
    return None if grading is None else grading.model_dump(mode="json")


def _fill(row: AthleteVenueOrm, details: VenueDetails, when: datetime) -> None:
    row.name = details.name
    row.disciplines = [discipline.value for discipline in details.disciplines]
    row.boulder_grading = _json(details.boulder_grading)
    row.route_grading = _json(details.route_grading)
    row.updated_at = when


async def _commit(session: AsyncSession) -> None:
    """The unique index decides a duplicate name, so of two tabs only one wins. Any other broken
    constraint is a bug, or an account deleted meanwhile, and propagates."""
    try:
        await session.commit()
    except IntegrityError as error:
        await session.rollback()
        cause = error.orig
        if isinstance(cause, psycopg.Error) and cause.diag.constraint_name == VENUE_NAME_KEY:
            raise DuplicateVenueNameError from None
        raise


class SqlAlchemyVenueRepository:
    """Implements `VenuesPort` (ADR-0027): every query is scoped by `user_id`."""

    def __init__(self, session_factory: Callable[[], AsyncSession]) -> None:
        self._session_factory = session_factory

    async def list(self, user_id: UUID) -> Sequence[Venue]:
        async with self._session_factory() as session:
            rows = await session.scalars(
                select(AthleteVenueOrm)
                .where(AthleteVenueOrm.user_id == user_id)
                .order_by(func.lower(AthleteVenueOrm.name))
            )
            return [_to_domain(row) for row in rows]

    async def add(self, user_id: UUID, details: VenueDetails, *, when: datetime) -> Venue:
        async with self._session_factory() as session:
            row = AthleteVenueOrm(user_id=user_id, created_at=when)
            _fill(row, details, when)
            session.add(row)
            await _commit(session)
            await session.refresh(row)
            return _to_domain(row)

    async def edit(
        self,
        user_id: UUID,
        venue_id: UUID,
        details: VenueDetails,
        *,
        when: datetime,
        keep_equivalents: bool = True,
    ) -> Venue:
        async with self._session_factory() as session:
            # Locked, so a mapping saved in another tab meanwhile is carried over too.
            row = await session.scalar(
                select(AthleteVenueOrm)
                .where(AthleteVenueOrm.id == venue_id, AthleteVenueOrm.user_id == user_id)
                .with_for_update()
            )
            if row is None:
                raise VenueNotFoundError
            if keep_equivalents:
                old = _to_domain(row)
                saved = details.model_copy(
                    update={
                        "boulder_grading": carry_equivalents(
                            old.boulder_grading, details.boulder_grading
                        ),
                        "route_grading": carry_equivalents(
                            old.route_grading, details.route_grading
                        ),
                    }
                )
            else:
                saved = details
            _fill(row, saved, when)
            await _commit(session)
            await session.refresh(row)
            return _to_domain(row)

    async def remove(self, user_id: UUID, venue_id: UUID) -> None:
        """The gym's drafts, then its sessions, are locked before it, in the order a confirm
        takes them, so a removal and a confirm wait for each other instead of deadlocking."""
        async with self._session_factory() as session:
            for linked in (SessionDraftOrm, TrainingSessionOrm):
                await session.execute(
                    select(linked.id)
                    .where(linked.user_id == user_id, linked.athlete_venue_id == venue_id)
                    .order_by(linked.id)
                    .with_for_update()
                )
            removed = await session.scalar(
                delete(AthleteVenueOrm)
                .where(AthleteVenueOrm.id == venue_id, AthleteVenueOrm.user_id == user_id)
                .returning(AthleteVenueOrm.id)
            )
            if removed is None:
                raise VenueNotFoundError
            await session.commit()
