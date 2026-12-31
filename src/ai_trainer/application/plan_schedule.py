"""The athlete's schedule across their active plans (ADR-0043 *Decision* 2). It takes no model
port, so nothing here can cost anything (invariant 3)."""

from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict

from ai_trainer.application.ports.clock import ClockPort
from ai_trainer.application.ports.plans import PlansRepositoryPort
from ai_trainer.domain.plan_scheduler import (
    Conflict,
    SessionChange,
    Slot,
    find_conflicts,
    move_day,
    place_sessions,
    skip_session,
    week_number_on,
    week_window,
)
from ai_trainer.domain.plans import PlanNotFoundError, PlanSession, TrainingPlan
from ai_trainer.domain.report import SportSchedule
from ai_trainer.domain.sports.registry import SportRegistry


class PlanWeek(BaseModel):
    """One week of one plan, its sessions in date order."""

    model_config = ConfigDict(frozen=True)

    plan_id: UUID
    sport_id: str
    week_number: int
    starts_on: date
    ends_on: date
    sessions: tuple[PlanSession, ...]


class PlanScheduleService:
    def __init__(self, plans: PlansRepositoryPort, sports: SportRegistry, clock: ClockPort) -> None:
        self._plans = plans
        self._sports = sports
        self._clock = clock

    def new_plan_slots(
        self, timezone: str, start_date: date, weeks_count: int, schedule: SportSchedule
    ) -> tuple[Slot, ...]:
        """Where a new plan's sessions go, starting no earlier than the athlete's today."""
        return place_sessions(start_date, weeks_count, schedule, today=self._today(timezone))

    async def plan_week(
        self, user_id: UUID, sport_id: str, timezone: str, week_number: int | None = None
    ) -> PlanWeek:
        """A week of the sport's active plan; today's when none is named."""
        return self._week(await self._plan(user_id, sport_id), timezone, week_number)

    async def current_week(self, user_id: UUID, timezone: str) -> tuple[PlanWeek, ...]:
        """Today's week of every active plan."""
        return tuple(self._week(plan, timezone, None) for plan in await self._active_plans(user_id))

    async def conflicts(
        self,
        user_id: UUID,
        timezone: str,
        preferred_days: Mapping[str, Sequence[int]] | None = None,
    ) -> tuple[Conflict, ...]:
        return find_conflicts(
            await self._active_plans(user_id),
            today=self._today(timezone),
            preferred_days=preferred_days,
        )

    async def move_day(
        self, user_id: UUID, sport_id: str, session_id: UUID, *, new_date: date, timezone: str
    ) -> SessionChange:
        """The change for the athlete to confirm; nothing is saved (ADR-0043 invariant 2)."""
        plan = await self._plan(user_id, sport_id)
        return move_day(plan, session_id, new_date, today=self._today(timezone))

    async def skip_session(self, user_id: UUID, sport_id: str, session_id: UUID) -> SessionChange:
        """As `move_day`: nothing is saved."""
        return skip_session(await self._plan(user_id, sport_id), session_id)

    def _today(self, timezone: str) -> date:
        """The athlete's local day (ADR-0014)."""
        return self._clock.now().astimezone(ZoneInfo(timezone)).date()

    async def _plan(self, user_id: UUID, sport_id: str) -> TrainingPlan:
        plan = await self._plans.active_plan(user_id, sport_id)
        if plan is None:
            raise PlanNotFoundError
        return plan

    async def _active_plans(self, user_id: UUID) -> list[TrainingPlan]:
        found = [await self._plans.active_plan(user_id, sport.id) for sport in self._sports.all()]
        return [plan for plan in found if plan is not None]

    def _week(self, plan: TrainingPlan, timezone: str, week_number: int | None) -> PlanWeek:
        """Before the plan starts today's week is its first, and after it ends its last."""
        if week_number is None:
            last_day = plan.start_date + timedelta(weeks=plan.weeks_count, days=-1)
            day = min(max(self._today(timezone), plan.start_date), last_day)
            week_number = week_number_on(plan.start_date, day, plan.weeks_count)
        starts_on, ends_on = week_window(plan.start_date, week_number, plan.weeks_count)
        return PlanWeek(
            plan_id=plan.id,
            sport_id=plan.sport_id,
            week_number=week_number,
            starts_on=starts_on,
            ends_on=ends_on,
            sessions=tuple(
                sorted(
                    (item for item in plan.sessions if item.week_number == week_number),
                    key=lambda item: item.scheduled_date,
                )
            ),
        )
