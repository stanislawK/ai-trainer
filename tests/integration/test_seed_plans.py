"""The plan seed scenarios on PostgreSQL (ADR-0013, ADR-0043, #1077): seeded through
`make seed`'s own `main`. In the `seed_users` group, as it creates the shared seed user."""

from collections.abc import Callable
from datetime import timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.plans_repository import SqlAlchemyPlansRepository
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.domain.plan_intervals import states_interval
from ai_trainer.domain.plan_workouts import PlannedWorkout
from scripts.seed import __main__ as cli
from tests.chat_support import FROZEN_NOW, FixedClock

type Factory = Callable[[], AsyncSession]


async def test_plans_beginner_leaves_one_active_eight_week_gym_plan(
    monkeypatch: pytest.MonkeyPatch, db_session_factory: Factory
) -> None:
    monkeypatch.setattr(cli, "local_checkout", lambda _: True)
    monkeypatch.setattr(cli, "build_session_factory", lambda _: db_session_factory)
    monkeypatch.setattr(cli, "UtcClock", FixedClock)

    # Twice, as a second run rebuilds the athlete.
    for _ in range(2):
        assert await cli.main(["plans_beginner"]) == 0

    user = await SqlAlchemyUsersRepository(db_session_factory).get_by_sub("seed-athlete")
    assert user is not None
    plan = await SqlAlchemyPlansRepository(db_session_factory).active_plan(user.id, "gym")
    assert plan is not None
    assert (plan.weeks_count, plan.version, plan.created_at) == (8, 1, FROZEN_NOW)
    assert plan.start_date <= FROZEN_NOW.date() < plan.start_date + timedelta(days=7)
    assert [(s.week_number, s.scheduled_date) for s in plan.sessions] == [
        (week + 1, plan.start_date + timedelta(weeks=week, days=day))
        for week in range(8)
        for day in (0, 3)
    ]
    assert {s.scheduled_date.strftime("%a") for s in plan.sessions} == {"Mon", "Thu"}
    # Made-up data never claims a source.
    assert all(not s.citations for s in plan.sessions)
    assert "no sources" in plan.evidence_notes


async def test_plans_cycling_leaves_an_active_plan_of_timed_rides(
    monkeypatch: pytest.MonkeyPatch, db_session_factory: Factory
) -> None:
    monkeypatch.setattr(cli, "local_checkout", lambda _: True)
    monkeypatch.setattr(cli, "build_session_factory", lambda _: db_session_factory)
    monkeypatch.setattr(cli, "UtcClock", FixedClock)

    assert await cli.main(["plans_cycling"]) == 0

    user = await SqlAlchemyUsersRepository(db_session_factory).get_by_sub("seed-athlete")
    assert user is not None
    plan = await SqlAlchemyPlansRepository(db_session_factory).active_plan(user.id, "cycling")
    assert plan is not None
    assert len(plan.sessions) == 8
    for planned in plan.sessions:
        steps = PlannedWorkout.model_validate(planned.workout).steps
        assert [step.kind for step in steps] == ["warm_up", "main", "cool_down"]
        for step in steps:
            assert step.intervals is not None
            assert states_interval(step.intervals, step.amount, step.rest)
