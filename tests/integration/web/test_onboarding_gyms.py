"""Onboarding gyms card on the real app and PostgreSQL (PRD 0015 B27, F6, F18, ADR-0027, #972)."""

import re
from collections.abc import Callable, Mapping, Sequence
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer import main as app_main
from ai_trainer.adapters.onboarding_repository import SqlAlchemyOnboardingRepository
from ai_trainer.adapters.sessions_repository import SqlAlchemySessionsRepository
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.domain.athlete_profile import AthleteProfile
from ai_trainer.domain.onboarding import OnboardingStep
from ai_trainer.domain.sessions import NewSession
from ai_trainer.domain.sport_profile import SportProfile
from ai_trainer.domain.users import NewUser, UserStatus
from ai_trainer.settings import Settings
from ai_trainer.web.auth import SESSION_COOKIE_NAME
from tests.chat_support import FROZEN_NOW, FixedClock

type Factory = Callable[[], AsyncSession]
type Form = Mapping[str, str | Sequence[str]]

_CSRF = re.compile(r'"X-CSRF-Token": "([^"]+)"')
MURALL: Form = {
    "name": "Murall",
    "disciplines": ["boulder", "lead"],
    "boulder_type": "numbers",
    "boulder_min": "1",
    "boulder_max": "9",
    "route_type": "french",
}


@pytest.fixture(autouse=True)
def app_on_the_test_transaction(
    monkeypatch: pytest.MonkeyPatch, db_session_factory: Factory
) -> None:
    monkeypatch.setattr(app_main, "build_session_factory", lambda _: db_session_factory)
    monkeypatch.setattr(app_main, "UtcClock", FixedClock)


class Climber:
    def __init__(self, factory: Factory, user_id: UUID, session_id: UUID) -> None:
        self.user_id = user_id
        self._factory = factory
        self.client = TestClient(app_main.create_app(Settings()))
        self.client.cookies.set(SESSION_COOKIE_NAME, str(session_id))

    def page(self, path: str = "/onboarding/gyms") -> str:
        response = self.client.get(path)
        assert response.status_code == 200
        return response.text

    def send(self, method: str, path: str, form: Form | None = None) -> Any:
        token = _CSRF.search(self.page())
        assert token is not None
        return self.client.request(
            method,
            path,
            data=dict(form or {}),
            headers={"HX-Request": "true", "X-CSRF-Token": token[1]},
        )

    async def rows(self) -> list[dict[str, Any]]:
        async with self._factory() as db:
            found = await db.execute(
                text(
                    "SELECT id, name, disciplines, boulder_grading, route_grading"
                    " FROM athlete_venues WHERE user_id = :id ORDER BY name"
                ),
                {"id": self.user_id},
            )
            return [dict(row) for row in found.mappings()]


async def _climber(factory: Factory, sub: str) -> Climber:
    user = await SqlAlchemyUsersRepository(factory).create(
        NewUser(
            sub=sub,
            email=f"{sub}@example.com",
            name="Climber",
            locale="en",
            status=UserStatus.ACTIVE,
        )
    )
    answers = SqlAlchemyOnboardingRepository(factory)
    await answers.start(user.id, "climbing", "Europe/Warsaw")
    await answers.skip_answer(user.id, OnboardingStep.ABOUT_YOU, None)
    for step in (OnboardingStep.GOALS, OnboardingStep.LEVEL, OnboardingStep.SCHEDULE):
        await answers.skip_answer(user.id, step, "climbing")
    session = await SqlAlchemySessionsRepository(factory).create(
        NewSession(
            user_id=user.id,
            expires_at=FROZEN_NOW + timedelta(days=1),
        )
    )
    return Climber(factory, user.id, session.id)


async def test_climber_adds_murall_and_finds_it_in_settings(
    db_session_factory: Factory,
) -> None:
    climber = await _climber(db_session_factory, "ob-murall")

    added = climber.send("POST", "/onboarding/gyms", MURALL)
    assert added.status_code == 200
    assert "Murall" in added.text

    # Complete onboarding so /settings opens.
    await SqlAlchemyOnboardingRepository(db_session_factory).confirm(
        climber.user_id,
        profile=AthleteProfile(),
        sport_ids=["climbing"],
        sport_profiles={"climbing": SportProfile()},
        goals=[],
        timezone="Europe/Warsaw",
        when=FROZEN_NOW,
    )
    settings = climber.client.get("/settings")
    assert settings.status_code == 200
    assert "Murall" in settings.text


async def test_skipping_gyms_advances_to_more_with_no_gym_saved(
    db_session_factory: Factory,
) -> None:
    climber = await _climber(db_session_factory, "ob-skip")

    page = climber.page("/onboarding/gyms")
    assert 'href="/onboarding/more"' in page
    assert "Skip for now" in page

    more = climber.client.get("/onboarding/more")
    assert more.status_code == 200
    assert await climber.rows() == []


async def test_duplicate_gym_name_returns_422_and_marks_name(
    db_session_factory: Factory,
) -> None:
    climber = await _climber(db_session_factory, "ob-dup")
    assert climber.send("POST", "/onboarding/gyms", MURALL).status_code == 200

    dup = climber.send("POST", "/onboarding/gyms", {**MURALL, "name": "murall"})
    assert dup.status_code == 422
    assert 'aria-invalid="true"' in dup.text
    assert 'role="alert"' in dup.text
    assert len(await climber.rows()) == 1


async def test_user_cannot_edit_or_remove_another_users_gym(
    db_session_factory: Factory,
) -> None:
    owner = await _climber(db_session_factory, "ob-owner")
    other = await _climber(db_session_factory, "ob-other")
    assert owner.send("POST", "/onboarding/gyms", MURALL).status_code == 200
    [gym] = await owner.rows()
    gym_id = gym["id"]

    edited = other.send("POST", f"/onboarding/gyms/{gym_id}", {**MURALL, "name": "Taken"})
    removed = other.send("DELETE", f"/onboarding/gyms/{gym_id}")

    assert edited.status_code == 404
    assert removed.status_code == 404
    assert [row["name"] for row in await owner.rows()] == ["Murall"]
