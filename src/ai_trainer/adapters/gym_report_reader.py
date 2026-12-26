"""PostgreSQL readers for the schedules and goals used by weekly reports (#743, #945)."""

from collections.abc import Callable, Sequence
from uuid import UUID

from sqlalchemy import ColumnElement, select
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.orm import GoalOrm, SportProfileOrm
from ai_trainer.domain.cycling_report import CyclingSchedule
from ai_trainer.domain.goals import Goal, GoalKind
from ai_trainer.domain.report import GymSchedule, SportSchedule
from ai_trainer.domain.sports.cycling.imports import CYCLING_SPORT_ID
from ai_trainer.domain.sports.gym.names import GYM_SPORT_ID


async def _read_schedule[ScheduleT: SportSchedule](
    session_factory: Callable[[], AsyncSession],
    user_id: UUID,
    sport_id: str,
    schedule_type: type[ScheduleT],
) -> ScheduleT | None:
    async with session_factory() as db:
        row = await db.scalar(
            select(SportProfileOrm).where(
                SportProfileOrm.user_id == user_id,
                SportProfileOrm.sport_id == sport_id,
            )
        )
        if row is None:
            return None
        return schedule_type(
            sessions_per_week=row.sessions_per_week,
            session_minutes=row.session_minutes,
            preferred_days=tuple(row.preferred_days or ()),
        )


async def _read_goals(
    session_factory: Callable[[], AsyncSession], user_id: UUID, sport: ColumnElement[bool]
) -> Sequence[Goal]:
    async with session_factory() as db:
        rows = await db.execute(
            select(GoalOrm.text, GoalOrm.target_date, GoalOrm.sport_id, GoalOrm.kind)
            .where(GoalOrm.user_id == user_id, sport)
            .order_by(GoalOrm.position)
        )
        return [
            Goal(
                text=text,
                target_date=target_date,
                sport_id=sport_id,
                kind=GoalKind(kind) if kind is not None else None,
            )
            for text, target_date, sport_id, kind in rows
        ]


class SqlAlchemyGymReportReader:
    """Implements `GymReportReaderPort` against `sport_profiles` and `goals`."""

    def __init__(self, session_factory: Callable[[], AsyncSession]) -> None:
        self._session_factory = session_factory

    async def get_gym_schedule(self, user_id: UUID) -> GymSchedule | None:
        return await _read_schedule(self._session_factory, user_id, GYM_SPORT_ID, GymSchedule)

    async def list_gym_and_general_goals(self, user_id: UUID) -> Sequence[Goal]:
        return await _read_goals(
            self._session_factory,
            user_id,
            (GoalOrm.sport_id == GYM_SPORT_ID) | (GoalOrm.sport_id.is_(None)),
        )


class SqlAlchemyCyclingReportReader:
    """Implements `CyclingReportReaderPort` against `sport_profiles` and `goals`."""

    def __init__(self, session_factory: Callable[[], AsyncSession]) -> None:
        self._session_factory = session_factory

    async def get_cycling_schedule(self, user_id: UUID) -> CyclingSchedule | None:
        return await _read_schedule(
            self._session_factory, user_id, CYCLING_SPORT_ID, CyclingSchedule
        )

    async def list_cycling_goals(self, user_id: UUID) -> Sequence[Goal]:
        return await _read_goals(
            self._session_factory, user_id, GoalOrm.sport_id == CYCLING_SPORT_ID
        )
