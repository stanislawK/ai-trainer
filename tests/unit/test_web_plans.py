"""Unit tests for `src/ai_trainer/web/plans.py` (ticket #1082): timezone/midnight boundary,
multi-sport week merging, sport filter fallback, rest day next-workout detection, HTMX
partial routing, and week/day clamping."""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from ai_trainer.application.plan_schedule import PlanScheduleService
from ai_trainer.domain.plans import (
    NewPlanDraft,
    PlanAction,
    PlanDraft,
    PlanVersion,
    TrainingPlan,
)
from ai_trainer.domain.sports.registry import default_sport_registry
from ai_trainer.domain.users import User, UserStatus
from ai_trainer.web.plans import build_plans_router
from ai_trainer.web.templating import build_templates
from tests.chat_support import sign_in_as
from tests.plan_support import START, session, training_plan


class _Clock:
    def __init__(self, moment: datetime) -> None:
        self._now = moment

    def now(self) -> datetime:
        return self._now


class _MemoryPlans:
    def __init__(self, *plans: TrainingPlan) -> None:
        self._plans = {(plan.sport_id): plan for plan in plans}

    async def save_draft(self, user_id: UUID, draft: NewPlanDraft, *, when: datetime) -> PlanDraft:
        raise NotImplementedError

    async def get_draft(self, user_id: UUID, draft_id: UUID) -> PlanDraft:
        raise NotImplementedError

    async def discard_draft(self, user_id: UUID, draft_id: UUID) -> PlanDraft:
        raise NotImplementedError

    async def confirm_draft(self, user_id: UUID, draft_id: UUID, *, when: datetime) -> TrainingPlan:
        raise NotImplementedError

    async def active_plan(self, user_id: UUID, sport_id: str) -> TrainingPlan | None:
        del user_id
        return self._plans.get(sport_id)

    async def current_plans(self, user_id: UUID) -> list[TrainingPlan]:
        del user_id
        return list(self._plans.values())

    async def history(self, user_id: UUID, plan_id: UUID) -> list[PlanVersion]:
        raise NotImplementedError

    async def change_status(
        self, user_id: UUID, plan_id: UUID, action: PlanAction, *, when: datetime
    ) -> TrainingPlan:
        raise NotImplementedError


def _client(
    *plans: TrainingPlan,
    now: datetime,
    timezone: str = "Europe/Warsaw",
) -> TestClient:
    app = FastAPI()
    clock = _Clock(now)
    sports = default_sport_registry()
    repo = _MemoryPlans(*plans)
    schedule = PlanScheduleService(repo, sports, clock)
    app.include_router(
        build_plans_router(
            build_templates(),
            plans=repo,
            schedule=schedule,
            sports=sports,
            clock=clock,
        )
    )
    user = User(
        id=uuid4(),
        sub="unit-plans",
        email="athlete@example.com",
        name="Kasia",
        locale="en",
        timezone=timezone,
        status=UserStatus.ACTIVE,
        created_at=now,
        onboarded_at=now,
    )
    sign_in_as(app, user)
    return TestClient(app)


def test_local_midnight_boundary_picks_athletes_local_today() -> None:
    """23:30 UTC on Sunday is Monday 00:30 in Europe/Warsaw, so Monday's session is Today."""
    gym_plan = training_plan("gym", session(START, sport_id="gym", week_number=1))
    sunday_late_utc = datetime(2027, 1, 3, 23, 30, tzinfo=UTC)

    resp = _client(gym_plan, now=sunday_late_utc, timezone="Europe/Warsaw").get("/plans")

    assert resp.status_code == 200
    assert "Today · Monday, 4 Jan" in resp.text
    assert "Log what I did" in resp.text


def test_unknown_sport_falls_back_to_all_sports_and_invalid_day_falls_back() -> None:
    gym_plan = training_plan(
        "gym",
        session(START, sport_id="gym", week_number=1, status="completed"),
        session(START + timedelta(days=3), sport_id="gym", week_number=1, status="planned"),
    )
    client = _client(gym_plan, now=datetime(2027, 1, 5, 10, 0, tzinfo=UTC))

    resp = client.get("/plans?sport=unknown&day=not-a-date")

    assert resp.status_code == 200
    assert 'aria-current="true"' in resp.text
    assert 'aria-current="date"' in resp.text
    assert "All sports" in resp.text
    assert "1 of 2" in resp.text


def test_valid_day_param_and_out_of_week_day_param_and_htmx_index_partial() -> None:
    gym_plan = training_plan(
        "gym",
        session(START, sport_id="gym", week_number=1),
        session(START + timedelta(days=7), sport_id="gym", week_number=2),
    )
    client = _client(gym_plan, now=datetime(2027, 1, 4, 10, 0, tzinfo=UTC))

    # Valid day inside week 1 + general HX-Request -> partials/plans/index.html
    htmx_index = client.get(
        f"/plans?week=1&day={(START + timedelta(days=2)).isoformat()}",
        headers={"HX-Request": "true"},
    )
    assert htmx_index.status_code == 200
    assert "<html" not in htmx_index.text
    assert 'id="plans-content"' in htmx_index.text

    # Week 2 where today is outside [starts_on, ends_on] and day is out of range
    week2 = client.get("/plans?week=2&day=2020-01-01")
    assert week2.status_code == 200
    assert "Week 2 of 4" in week2.text


def test_single_sport_filter_with_no_sessions_renders_empty_week_filter_message() -> None:
    gym_plan = training_plan("gym", session(START, sport_id="gym", week_number=1))
    client = _client(gym_plan, now=datetime(2027, 1, 4, 10, 0, tzinfo=UTC))

    resp = client.get("/plans?sport=cycling&week=1")

    assert resp.status_code == 200
    assert "No sessions scheduled for this sport in week 1." in resp.text
    assert "Show all sports" in resp.text


def test_skipped_session_today_renders_neutral_skipped_card_without_next_workout() -> None:
    gym_plan = training_plan(
        "gym",
        session(START, sport_id="gym", week_number=1, status="skipped"),
    )
    client = _client(gym_plan, now=datetime(2027, 1, 4, 10, 0, tzinfo=UTC))

    resp = client.get("/plans")

    assert resp.status_code == 200
    assert "Session skipped" in resp.text
    assert "Skipped today" in resp.text
    assert "Planned rest" not in resp.text
    assert "Next workout:" not in resp.text


def test_unequal_length_plans_week_six_uses_week_six_dates() -> None:
    """When gym has 4 weeks and climbing has 8, ?week=6 renders week 6's dates and session."""
    gym_plan = training_plan("gym", session(START, sport_id="gym", week_number=1))
    week6_date = START + timedelta(weeks=5, days=1)
    week6_session = session(week6_date, sport_id="climbing", week_number=6).model_copy(
        update={"title": "Peak boulders W6"}
    )
    climbing_plan = training_plan("climbing", week6_session).model_copy(update={"weeks_count": 8})
    client = _client(gym_plan, climbing_plan, now=datetime(2027, 1, 4, 10, 0, tzinfo=UTC))

    resp = client.get("/plans?week=6")

    assert resp.status_code == 200
    assert "8 Feb \u2013 14 Feb" in resp.text
    assert "Peak boulders W6" in resp.text
