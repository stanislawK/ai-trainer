"""PostgreSQL integration tests for Settings -> Training plans (PRD 0019 B11, F29; ADR-0043;
#1085)."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.plans_repository import SqlAlchemyPlansRepository
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.application.plan_creation import PlanCreation
from ai_trainer.domain.plans import NewPlanDraft
from ai_trainer.domain.sports.registry import default_sport_registry
from ai_trainer.domain.users import NewUser, User, UserStatus
from ai_trainer.web.settings_plans import build_settings_plans_router
from ai_trainer.web.templating import build_templates
from tests.chat_support import sign_in_as
from tests.plan_support import proposal
from tests.unit.test_settings_route import FakeSports

type Factory = Callable[[], AsyncSession]

_NOW = datetime(2027, 1, 5, 10, 0, tzinfo=UTC)


class _Clock:
    def now(self) -> datetime:
        return _NOW


class _NeverCalledCreation:
    async def start(self, *args: object, **kwargs: object) -> object:
        raise AssertionError("PlanCreation.start must not be called")

    async def answer(self, *args: object, **kwargs: object) -> object:
        raise AssertionError("PlanCreation.answer must not be called")

    async def revise(self, *args: object, **kwargs: object) -> object:
        raise AssertionError("PlanCreation.revise must not be called")

    async def confirm(self, *args: object, **kwargs: object) -> object:
        raise AssertionError("PlanCreation.confirm must not be called")


async def _create_user(factory: Factory) -> User:
    sub = f"settings-plans-{uuid4()}"
    user = await SqlAlchemyUsersRepository(factory).create(
        NewUser(
            sub=sub,
            email=f"{sub}@example.com",
            name="Kasia",
            locale="en",
            status=UserStatus.ACTIVE,
        )
    )
    return user.model_copy(update={"onboarded_at": _NOW - timedelta(days=1)})


async def test_archive_preserves_logged_workout_history(db_session_factory: Factory) -> None:
    """AC 2: Archiving a plan via Settings leaves logged training_sessions intact in PostgreSQL."""
    user = await _create_user(db_session_factory)
    plans_repo = SqlAlchemyPlansRepository(db_session_factory)
    draft = await plans_repo.save_draft(
        user.id,
        NewPlanDraft(sport_id="gym", kind="create", proposal=proposal("First 4 weeks")),
        when=_NOW - timedelta(hours=2),
    )
    plan = await plans_repo.confirm_draft(user.id, draft.id, when=_NOW - timedelta(hours=1))
    planned_session = plan.sessions[0]

    # Insert a logged training session linked to that planned session.
    logged_session_id = uuid4()
    async with db_session_factory() as db:
        await db.execute(
            text(
                "INSERT INTO training_sessions (id, user_id, sport_id, occurred_on, timezone, "
                "payload_version, payload, created_at, updated_at, plan_session_id) VALUES "
                "(:id, :user, 'gym', '2027-01-04', 'Europe/Warsaw', 1, '{}', now(), now(), "
                ":planned)"
            ),
            {"id": logged_session_id, "user": user.id, "planned": planned_session.id},
        )
        await db.commit()

    app = FastAPI()
    app.include_router(
        build_settings_plans_router(
            build_templates(),
            profile=FakeSports("gym"),
            plans=plans_repo,
            creation=cast(PlanCreation, _NeverCalledCreation()),
            sports=default_sport_registry(),
            clock=_Clock(),
        )
    )
    sign_in_as(app, user)
    client = TestClient(app)

    response = client.post(f"/settings/plans/{plan.id}/archive")

    assert response.status_code == 200
    assert "No active plan" in response.text
    assert await plans_repo.active_plan(user.id, "gym") is None
    assert await plans_repo.current_plans(user.id) == []

    # The logged workout history remains intact in PostgreSQL.
    async with db_session_factory() as db:
        row = await db.execute(
            text("SELECT id, user_id, sport_id FROM training_sessions WHERE id = :id"),
            {"id": logged_session_id},
        )
        assert row.one() == (logged_session_id, user.id, "gym")
