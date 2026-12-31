"""The plan schedule service: the athlete's local week, and only their own plans (#1078)."""

from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import UUID, uuid4

import pytest

from ai_trainer.application.plan_schedule import PlanScheduleService
from ai_trainer.application.ports.plans import PlansRepositoryPort
from ai_trainer.domain.plan_scheduler import ScheduleDateError, WeekOutOfRangeError
from ai_trainer.domain.plans import PlanNotFoundError, TrainingPlan
from ai_trainer.domain.report import SportSchedule
from ai_trainer.domain.sports.registry import default_sport_registry
from tests.plan_support import START, session, training_plan

WARSAW = "Europe/Warsaw"


class _Clock:
    def __init__(self, now: datetime) -> None:
        self.current = now

    def now(self) -> datetime:
        return self.current


class _Plans:
    """The one read the scheduler makes, over one athlete's plans."""

    def __init__(self, owner: UUID, *plans: TrainingPlan) -> None:
        self._owner = owner
        self._plans = {plan.sport_id: plan for plan in plans}

    async def active_plan(self, user_id: UUID, sport_id: str) -> TrainingPlan | None:
        return self._plans.get(sport_id) if user_id == self._owner else None


def _service(clock: _Clock, owner: UUID, *plans: TrainingPlan) -> PlanScheduleService:
    repository = cast(PlansRepositoryPort, _Plans(owner, *plans))
    return PlanScheduleService(repository, default_sport_registry(), clock)


async def test_current_week_advances_at_local_midnight_without_an_llm() -> None:
    owner = uuid4()
    first = session(START)
    second = session(START + timedelta(weeks=1), week_number=2)
    clock = _Clock(datetime(2027, 1, 10, 22, 30, tzinfo=UTC))
    service = _service(clock, owner, training_plan("gym", first, second))

    (before,) = await service.current_week(owner, WARSAW)
    clock.current = datetime(2027, 1, 10, 23, 30, tzinfo=UTC)
    (after,) = await service.current_week(owner, WARSAW)

    assert (before.week_number, before.sessions) == (1, (first,))
    assert (after.week_number, after.sessions) == (2, (second,))
    assert after.starts_on == START + timedelta(weeks=1)


async def test_another_athlete_sees_and_changes_nothing() -> None:
    owner, other = uuid4(), uuid4()
    target = session(START)
    service = _service(
        _Clock(datetime(2027, 1, 4, 9, tzinfo=UTC)), owner, training_plan("gym", target)
    )

    assert await service.current_week(other, WARSAW) == ()
    assert await service.conflicts(other, WARSAW) == ()
    with pytest.raises(PlanNotFoundError):
        await service.plan_week(other, "gym", WARSAW)
    with pytest.raises(PlanNotFoundError):
        await service.move_day(other, "gym", target.id, new_date=START, timezone=WARSAW)
    with pytest.raises(PlanNotFoundError):
        await service.skip_session(other, "gym", target.id)


@pytest.mark.parametrize(("day", "week"), [(-10, 1), (60, 4)], ids=["not-started", "over"])
async def test_the_week_shown_outside_the_plan_is_its_nearest(day: int, week: int) -> None:
    owner = uuid4()
    clock = _Clock(datetime(2027, 1, 4, 12, tzinfo=UTC) + timedelta(days=day))
    service = _service(clock, owner, training_plan("gym"))

    assert (await service.plan_week(owner, "gym", WARSAW)).week_number == week


async def test_a_named_week_is_shown_and_one_past_the_end_is_refused() -> None:
    owner = uuid4()
    third = session(START + timedelta(weeks=2), week_number=3)
    service = _service(_Clock(datetime(2027, 1, 4, tzinfo=UTC)), owner, training_plan("gym", third))

    assert (await service.plan_week(owner, "gym", WARSAW, 3)).sessions == (third,)
    with pytest.raises(WeekOutOfRangeError):
        await service.plan_week(owner, "gym", WARSAW, 5)


async def test_changes_and_conflicts_use_the_athletes_local_day() -> None:
    owner = uuid4()
    pull = session(START, heavy=["pulling"])
    climb = session(START, sport_id="climbing", heavy=["pulling"])
    # 23:30 UTC on the plan's first day is already its second in Warsaw.
    clock = _Clock(datetime(2027, 1, 4, 23, 30, tzinfo=UTC))
    service = _service(clock, owner, training_plan("gym", pull), training_plan("climbing", climb))

    assert await service.conflicts(owner, WARSAW) == ()
    assert len(await service.conflicts(owner, "UTC")) == 1
    with pytest.raises(ScheduleDateError):
        await service.move_day(owner, "gym", pull.id, new_date=START, timezone=WARSAW)
    moved = await service.move_day(
        owner, "gym", pull.id, new_date=START + timedelta(days=3), timezone=WARSAW
    )
    assert moved.after.scheduled_date == START + timedelta(days=3)
    assert (await service.skip_session(owner, "climbing", climb.id)).after.status == "skipped"


def test_new_plan_slots_start_no_earlier_than_the_local_today() -> None:
    service = _service(_Clock(datetime(2027, 1, 4, 23, 30, tzinfo=UTC)), uuid4())
    schedule = SportSchedule(session_minutes=45, preferred_days=(1,))

    with pytest.raises(ScheduleDateError):
        service.new_plan_slots(WARSAW, START, 4, schedule)
    slots = service.new_plan_slots(WARSAW, START + timedelta(days=1), 4, schedule)
    assert len(slots) == 4
