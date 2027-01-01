"""`GET /plans` on PostgreSQL (PRD 0019 F4, ADR-0043, ticket #1082): Today-first editorial stack,
combined multi-sport week with HTMX sport filter, empty state & rest day card, multi-week
navigation with zero LLM calls, user tenancy isolation, and unauthenticated redirect."""

import inspect
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic_ai import models
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.plans_repository import SqlAlchemyPlansRepository
from ai_trainer.adapters.sessions_repository import SqlAlchemySessionsRepository
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.application.plan_schedule import PlanScheduleService
from ai_trainer.domain.plans import (
    NewPlanDraft,
    PlanPhase,
    PlanProposal,
    ProposedSession,
)
from ai_trainer.domain.sports.registry import default_sport_registry
from ai_trainer.domain.users import NewUser, User, UserStatus
from ai_trainer.web.active_user_gate import ActiveUserGateMiddleware
from ai_trainer.web.plans import build_plans_router
from ai_trainer.web.templating import build_templates
from tests.chat_support import sign_in_as

type Factory = Callable[[], AsyncSession]


class _Clock:
    def __init__(self, moment: datetime) -> None:
        self._now = moment

    def now(self) -> datetime:
        return self._now


_START = date(2026, 12, 28)  # Monday
_CREATED = datetime(2026, 12, 27, 10, 0, tzinfo=UTC)
_TUE_NOW = datetime(2026, 12, 29, 10, 0, tzinfo=UTC)  # Tuesday (climbing day)
_WED_NOW = datetime(2026, 12, 30, 10, 0, tzinfo=UTC)  # Wednesday (rest day)


async def _user(factory: Factory, *, timezone: str = "Europe/Warsaw") -> User:
    sub = f"plans-web-{uuid4()}"
    user = await SqlAlchemyUsersRepository(factory).create(
        NewUser(
            sub=sub,
            email=f"{sub}@example.com",
            name="Kasia Nowak",
            locale="en",
            status=UserStatus.ACTIVE,
        )
    )
    return user.model_copy(update={"timezone": timezone})


async def _confirm_plan(
    factory: Factory,
    user: User,
    *,
    sport_id: str,
    title: str,
    goal_text: str,
    day_offsets: tuple[int, ...],
    session_titles: tuple[str, ...],
    weeks_count: int = 4,
) -> None:
    repo = SqlAlchemyPlansRepository(factory)
    sessions = tuple(
        ProposedSession(
            week_number=week,
            scheduled_date=_START + timedelta(weeks=week - 1, days=offset),
            title=f"{label} W{week}",
            duration_min=45 if sport_id == "gym" else 60,
            effort_label="Steady - 2-3 reps left",
            why_line="Builds consistent technique without fatigue.",
            workout={"steps": [{"name": "Warm-up", "minutes": 10}]},
        )
        for week in range(1, weeks_count + 1)
        for offset, label in zip(day_offsets, session_titles, strict=True)
    )
    proposal = PlanProposal(
        title=title,
        goal_text=goal_text,
        weeks_count=weeks_count,
        start_date=_START,
        assumptions=("Two days a week",),
        why_summary="Balanced schedule with rest days.",
        phases=(
            PlanPhase(
                name="Learn the movements",
                start_week=1,
                end_week=2,
                focus_summary="Technique first",
            ),
            PlanPhase(
                name="Build steady strength",
                start_week=3,
                end_week=weeks_count,
                focus_summary="Progressive load",
            ),
        ),
        sessions=sessions,
    )
    draft = await repo.save_draft(
        user.id,
        NewPlanDraft(sport_id=sport_id, kind="create", proposal=proposal),
        when=_CREATED,
    )
    await repo.confirm_draft(user.id, draft.id, when=_CREATED + timedelta(minutes=1))


def _client(factory: Factory, user: User, *, now: datetime = _TUE_NOW) -> TestClient:
    app = FastAPI()
    clock = _Clock(now)
    sports = default_sport_registry()
    plans_repo = SqlAlchemyPlansRepository(factory)
    schedule = PlanScheduleService(plans_repo, sports, clock)
    app.include_router(
        build_plans_router(
            build_templates(),
            plans=plans_repo,
            schedule=schedule,
            sports=sports,
            clock=clock,
        )
    )
    sign_in_as(app, user)
    return TestClient(app)


async def test_plans_page_renders_today_week_and_goal_sections(
    db_session_factory: Factory,
) -> None:
    """AC 1: /plans renders Today hero, combined This week, and Your goal & what's coming next."""
    user = await _user(db_session_factory)
    await _confirm_plan(
        db_session_factory,
        user,
        sport_id="gym",
        title="First 4 weeks at the gym",
        goal_text="Feel comfortable at the gym",
        day_offsets=(0, 3),
        session_titles=("Getting familiar with the gym", "Full-body steady strength"),
    )
    await _confirm_plan(
        db_session_factory,
        user,
        sport_id="climbing",
        title="Easy technique climbs",
        goal_text="Climb consistently twice a week",
        day_offsets=(1, 6),
        session_titles=("Easy technique climbs", "Fun bouldering session"),
    )

    response = _client(db_session_factory, user, now=_TUE_NOW).get("/plans")

    assert response.status_code == 200
    html = response.text
    assert "Easy technique climbs W1" in html
    assert "Log what I did" in html
    assert "View steps" in html
    assert "This week" in html
    assert "All sports" in html
    assert "Getting familiar with the gym W1" in html
    assert "Full-body steady strength W1" in html
    assert "Your goal" in html
    assert "What&#39;s coming next" in html or "What's coming next" in html
    assert "Week 1 of 4" in html
    assert "Learn the movements" in html
    assert "Build steady strength" in html
    assert 'aria-current="page"' in html


async def test_plans_sport_filter_htmx_swaps_week_without_losing_page_state(
    db_session_factory: Factory,
) -> None:
    """AC 2: Sport filter switches between combined week and single-sport view via HTMX."""
    user = await _user(db_session_factory)
    await _confirm_plan(
        db_session_factory,
        user,
        sport_id="gym",
        title="Gym starter",
        goal_text="Feel comfortable at the gym",
        day_offsets=(0, 3),
        session_titles=("Gym A", "Gym B"),
    )
    await _confirm_plan(
        db_session_factory,
        user,
        sport_id="climbing",
        title="Climbing starter",
        goal_text="Climb consistently",
        day_offsets=(1, 6),
        session_titles=("Climb A", "Climb B"),
    )
    client = _client(db_session_factory, user, now=_TUE_NOW)

    htmx_resp = client.get(
        "/plans?sport=gym&week=2",
        headers={"HX-Request": "true", "HX-Target": "plans-week"},
    )
    assert htmx_resp.status_code == 200
    assert 'id="plans-week"' in htmx_resp.text
    assert "<html" not in htmx_resp.text
    assert "Gym A W2" in htmx_resp.text
    assert "Gym B W2" in htmx_resp.text
    assert "Climb A W2" not in htmx_resp.text
    assert "week=2" in htmx_resp.text
    assert 'id="plans-goal" hx-swap-oob="outerHTML"' in htmx_resp.text
    assert "Week 2 of 4" in htmx_resp.text

    full_resp = client.get("/plans?sport=gym&week=2&day=2027-01-04")
    assert full_resp.status_code == 200
    assert "<html" in full_resp.text
    assert "Gym A W2" in full_resp.text
    assert "Climb A W2" not in full_resp.text

    bad_day_resp = client.get(
        "/plans?sport=gym&week=2&day=not-a-date", headers={"HX-Request": "true"}
    )
    assert bad_day_resp.status_code == 200
    assert "<html" not in bad_day_resp.text


async def test_plans_empty_state_offers_direct_plan_creation(
    db_session_factory: Factory,
) -> None:
    """AC 3 (empty): Athlete with no active plan sees empty state with direct plan creation."""
    user = await _user(db_session_factory)

    response = _client(db_session_factory, user, now=_TUE_NOW).get("/plans")

    assert response.status_code == 200
    assert "No training plan yet" in response.text
    assert "Create a training plan" in response.text
    assert "Ask in chat" in response.text
    assert 'href="/c/new"' in response.text


async def test_plans_rest_day_renders_purposeful_rest_card(
    db_session_factory: Factory,
) -> None:
    """AC 3 (rest day): Non-training day renders a purposeful rest card."""
    user = await _user(db_session_factory)
    await _confirm_plan(
        db_session_factory,
        user,
        sport_id="gym",
        title="Gym starter",
        goal_text="Feel comfortable at the gym",
        day_offsets=(0, 3),  # Mon & Thu; Wednesday is a rest day
        session_titles=("Gym A", "Gym B"),
    )

    response = _client(db_session_factory, user, now=_WED_NOW).get("/plans")

    assert response.status_code == 200
    assert "Rest &amp; recovery day" in response.text
    assert "Planned rest" in response.text
    assert "See full week" in response.text


async def test_plans_viewing_multiple_weeks_makes_zero_llm_calls(
    db_session_factory: Factory,
) -> None:
    """AC 4: Viewing /plans across weeks 1, 2, 3 makes zero LLM calls."""
    assert models.ALLOW_MODEL_REQUESTS is False
    params = inspect.signature(build_plans_router).parameters
    assert not any("llm" in name or "gateway" in name for name in params)

    user = await _user(db_session_factory)
    await _confirm_plan(
        db_session_factory,
        user,
        sport_id="gym",
        title="Gym starter",
        goal_text="Feel comfortable at the gym",
        day_offsets=(0, 3),
        session_titles=("Gym A", "Gym B"),
        weeks_count=4,
    )
    client = _client(db_session_factory, user, now=_TUE_NOW)

    for week in (1, 2, 3):
        resp = client.get(f"/plans?week={week}")
        assert resp.status_code == 200
        assert f"Gym A W{week}" in resp.text
        assert f"Week {week} of 4" in resp.text


async def test_plans_is_user_scoped_and_hides_other_athletes_plans(
    db_session_factory: Factory,
) -> None:
    """Tenancy: User B never sees User A's active training plans."""
    alice = await _user(db_session_factory)
    bob = await _user(db_session_factory)
    await _confirm_plan(
        db_session_factory,
        alice,
        sport_id="gym",
        title="Alice Secret Plan",
        goal_text="Alice private goal",
        day_offsets=(0, 3),
        session_titles=("Alice Secret Lift", "Alice Secret Pull"),
    )

    resp = _client(db_session_factory, bob, now=_TUE_NOW).get("/plans")

    assert resp.status_code == 200
    assert "Alice Secret Plan" not in resp.text
    assert "Alice private goal" not in resp.text
    assert "Alice Secret Lift" not in resp.text
    assert "No training plan yet" in resp.text


async def test_plans_unauthenticated_is_refused_with_sign_in_link(
    db_session_factory: Factory,
) -> None:
    """Unauthenticated GET /plans is refused with 401 and a sign-in link."""
    app = FastAPI()
    clock = _Clock(_TUE_NOW)
    templates = build_templates()
    sports = default_sport_registry()
    plans_repo = SqlAlchemyPlansRepository(db_session_factory)
    schedule = PlanScheduleService(plans_repo, sports, clock)
    app.add_middleware(
        ActiveUserGateMiddleware,
        users=SqlAlchemyUsersRepository(db_session_factory),
        sessions=SqlAlchemySessionsRepository(db_session_factory),
        clock=clock,
        templates=templates,
        admin_emails=[],
    )
    app.include_router(
        build_plans_router(
            templates,
            plans=plans_repo,
            schedule=schedule,
            sports=sports,
            clock=clock,
        )
    )
    client = TestClient(app, follow_redirects=False)

    response = client.get("/plans", headers={"Accept": "text/html"})

    assert response.status_code == 401
    assert 'href="/sign-in"' in response.text
