"""PostgreSQL reader for gym schedule and goals used by weekly gym reports (#743)."""

from collections.abc import Callable, Sequence
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.orm import GoalOrm, SportProfileOrm
from ai_trainer.domain.goals import Goal, GoalKind
from ai_trainer.domain.report import GymSchedule
from ai_trainer.domain.sports.gym.names import GYM_SPORT_ID


class SqlAlchemyGymReportReader:
    """Implements `GymReportReaderPort` against `sport_profiles` and `goals`."""

    def __init__(self, session_factory: Callable[[], AsyncSession]) -> None:
        self._session_factory = session_factory

    async def get_gym_schedule(self, user_id: UUID) -> GymSchedule | None:
        async with self._session_factory() as db:
            row = await db.scalar(
                select(SportProfileOrm).where(
                    SportProfileOrm.user_id == user_id,
                    SportProfileOrm.sport_id == GYM_SPORT_ID,
                )
            )
            if row is None:
                return None
            return GymSchedule(
                sessions_per_week=row.sessions_per_week,
                session_minutes=row.session_minutes,
                preferred_days=tuple(row.preferred_days or ()),
            )

    async def list_gym_and_general_goals(self, user_id: UUID) -> Sequence[Goal]:
        async with self._session_factory() as db:
            rows = await db.execute(
                select(GoalOrm.text, GoalOrm.target_date, GoalOrm.sport_id, GoalOrm.kind)
                .where(
                    GoalOrm.user_id == user_id,
                    (GoalOrm.sport_id == GYM_SPORT_ID) | (GoalOrm.sport_id.is_(None)),
                )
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
