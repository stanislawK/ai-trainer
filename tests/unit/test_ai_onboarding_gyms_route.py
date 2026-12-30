"""Onboarding gyms card routes (PRD 0015 B27, F6, F18, ADR-0027, ADR-0028, #972)."""

from collections.abc import Iterator
from datetime import datetime
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ai_trainer.application.background_reads import BackgroundReads
from ai_trainer.application.venues import MyGyms
from ai_trainer.domain.onboarding import OnboardingStep
from ai_trainer.domain.sessions import Session
from ai_trainer.domain.sports.registry import default_sport_registry
from ai_trainer.domain.venues import (
    DuplicateVenueNameError,
    Venue,
    VenueDetails,
    VenueNotFoundError,
)
from ai_trainer.web.active_user_gate import ActiveUserGateMiddleware
from ai_trainer.web.ai_onboarding import build_ai_onboarding_router
from ai_trainer.web.auth import SESSION_COOKIE_NAME
from ai_trainer.web.templating import build_templates
from tests.chat_support import InMemoryVenues, include_chat
from tests.onboarding_support import FakeOnboardingAnswers, FakeReader, FakeSessionsRepository
from tests.unit.test_ai_onboarding_route import HX, NOW, Athlete, FakeClock, SyncedUsers, _user

ABOUT_YOU = OnboardingStep.ABOUT_YOU
SPORT_STEPS = (OnboardingStep.GOALS, OnboardingStep.LEVEL, OnboardingStep.SCHEDULE)
MURALL = {
    "name": "Murall",
    "disciplines": ["boulder", "lead"],
    "boulder_type": "numbers",
    "boulder_min": "1",
    "boulder_max": "9",
    "route_type": "french",
}


class FullInMemoryVenues(InMemoryVenues):
    """Adds duplicate-name, edit, and not-found semantics matching PostgreSQL."""

    def _check_unique(self, user_id: UUID, name: str, *, exclude: UUID | None = None) -> None:
        if any(
            owner == user_id and venue.id != exclude and venue.name.lower() == name.lower()
            for owner, venue in self.rows
        ):
            raise DuplicateVenueNameError(name)

    async def add(self, user_id: UUID, details: VenueDetails, *, when: datetime) -> Venue:
        self._check_unique(user_id, details.name)
        return await super().add(user_id, details, when=when)

    async def edit(
        self,
        user_id: UUID,
        venue_id: UUID,
        details: VenueDetails,
        *,
        when: datetime,
        keep_equivalents: bool = True,
    ) -> Venue:
        self._check_unique(user_id, details.name, exclude=venue_id)
        for index, (owner, venue) in enumerate(self.rows):
            if owner == user_id and venue.id == venue_id:
                updated = Venue(id=venue_id, **details.model_dump())
                self.rows[index] = (owner, updated)
                return updated
        raise VenueNotFoundError(venue_id)

    async def remove(self, user_id: UUID, venue_id: UUID) -> None:
        before = len(self.rows)
        await super().remove(user_id, venue_id)
        if len(self.rows) == before:
            raise VenueNotFoundError(venue_id)


def _setup() -> Iterator[tuple[Athlete, FullInMemoryVenues]]:
    from datetime import timedelta

    user = _user()
    answers = FakeOnboardingAnswers()
    reader = FakeReader({})
    reads = BackgroundReads()
    venues = FullInMemoryVenues()
    session = Session(
        id=uuid4(), user_id=user.id, expires_at=NOW + timedelta(days=1), created_at=NOW
    )
    templates = build_templates()
    app = FastAPI()
    include_chat(app, templates)
    app.include_router(
        build_ai_onboarding_router(
            templates,
            registry=default_sport_registry(),
            answers=answers,
            reads=reads,
            reader=reader,
            clock=FakeClock(),
            gyms=MyGyms(venues, FakeClock()),
        )
    )
    app.add_middleware(
        ActiveUserGateMiddleware,
        users=SyncedUsers(user, answers),
        sessions=FakeSessionsRepository(session),
        clock=FakeClock(),
        templates=templates,
        admin_emails=[],
    )
    with TestClient(app) as client:
        client.cookies.set(SESSION_COOKIE_NAME, str(session.id))
        yield Athlete(client, user, answers, reader, reads), venues


@pytest.fixture
def env() -> Iterator[tuple[Athlete, FullInMemoryVenues]]:
    yield from _setup()


async def _climber_at_gyms(athlete: Athlete) -> None:
    await athlete.answers.start(athlete.user.id, "climbing", "Europe/Warsaw")
    await athlete.answers.skip_answer(athlete.user.id, ABOUT_YOU, None)
    for step in SPORT_STEPS:
        await athlete.answers.skip_answer(athlete.user.id, step, "climbing")


async def test_skip_link_advances_without_saving_gym(
    env: tuple[Athlete, FullInMemoryVenues],
) -> None:
    athlete, venues = env
    await _climber_at_gyms(athlete)

    page = athlete.client.get("/onboarding/gyms")

    assert page.status_code == 200
    assert "<html" in page.text
    assert "Where do you climb?" in page.text
    assert "Skip for now" in page.text
    assert 'href="/onboarding/more"' in page.text
    assert 'href="/onboarding/climbing/schedule"' in page.text
    assert venues.own(athlete.user.id) == []

    following = athlete.client.get("/onboarding/more")
    assert following.status_code == 200
    assert venues.own(athlete.user.id) == []


async def test_hx_request_returns_partial(env: tuple[Athlete, FullInMemoryVenues]) -> None:
    athlete, _ = env
    await _climber_at_gyms(athlete)

    response = athlete.client.get("/onboarding/gyms", headers=HX)

    assert response.status_code == 200
    assert "<html" not in response.text
    assert 'id="my-gyms"' in response.text


async def test_add_gym_renders_saved_gym_and_continue(
    env: tuple[Athlete, FullInMemoryVenues],
) -> None:
    athlete, venues = env
    await _climber_at_gyms(athlete)

    added = athlete.client.post("/onboarding/gyms", data=MURALL, headers=HX)

    assert added.status_code == 200
    assert added.text.lstrip().startswith('<section id="my-gyms"')
    assert "<main" not in added.text
    assert 'id="onboarding-card"' not in added.text
    assert "Murall" in added.text
    assert "Continue" in added.text
    assert 'href="/onboarding/more"' in added.text
    assert [v.name for v in venues.own(athlete.user.id)] == ["Murall"]


async def test_non_climber_never_sees_gyms_and_redirects_to_due(
    env: tuple[Athlete, FullInMemoryVenues],
) -> None:
    athlete, _ = env
    await athlete.answers.start(athlete.user.id, "gym", "Europe/Warsaw")
    await athlete.answers.skip_answer(athlete.user.id, ABOUT_YOU, None)
    for step in SPORT_STEPS:
        await athlete.answers.skip_answer(athlete.user.id, step, "gym")

    shown = athlete.client.get("/onboarding/gyms", follow_redirects=False)
    posted = athlete.client.post("/onboarding/gyms", data=MURALL, follow_redirects=False)
    deleted = athlete.client.delete(f"/onboarding/gyms/{uuid4()}", follow_redirects=False)

    assert shown.status_code == 303
    assert shown.headers["location"] == "/onboarding/more"
    assert posted.status_code == 303
    assert posted.headers["location"] == "/onboarding/more"
    assert deleted.status_code == 303
    assert deleted.headers["location"] == "/onboarding/more"


async def test_gyms_before_climbing_chats_done_redirects(
    env: tuple[Athlete, FullInMemoryVenues],
) -> None:
    athlete, _ = env
    await athlete.answers.start(athlete.user.id, "climbing", "Europe/Warsaw")
    await athlete.answers.skip_answer(athlete.user.id, ABOUT_YOU, None)

    shown = athlete.client.get("/onboarding/gyms", follow_redirects=False)

    assert shown.status_code == 303
    assert shown.headers["location"] == "/onboarding/climbing/goals"


async def test_invalid_gym_returns_422_and_marks_field(
    env: tuple[Athlete, FullInMemoryVenues],
) -> None:
    athlete, venues = env
    await _climber_at_gyms(athlete)

    blank = athlete.client.post("/onboarding/gyms", data={"name": "  "}, headers=HX)
    assert blank.status_code == 422
    assert "<main" not in blank.text
    assert 'id="onboarding-card"' not in blank.text
    assert 'aria-invalid="true"' in blank.text
    assert 'role="alert"' in blank.text
    assert "data-new-gym open" in blank.text
    assert venues.own(athlete.user.id) == []

    reversed_range = athlete.client.post(
        "/onboarding/gyms",
        data={
            "name": "Murall",
            "disciplines": ["boulder"],
            "boulder_type": "numbers",
            "boulder_min": "8",
            "boulder_max": "3",
        },
        headers=HX,
    )
    assert reversed_range.status_code == 422
    assert 'aria-invalid="true"' in reversed_range.text
    assert "data-new-gym open" in reversed_range.text


async def test_duplicate_gym_name_returns_422_and_marks_name(
    env: tuple[Athlete, FullInMemoryVenues],
) -> None:
    athlete, _ = env
    await _climber_at_gyms(athlete)
    assert athlete.client.post("/onboarding/gyms", data=MURALL, headers=HX).status_code == 200

    dup = athlete.client.post("/onboarding/gyms", data={**MURALL, "name": "murall"}, headers=HX)

    assert dup.status_code == 422
    assert 'aria-invalid="true"' in dup.text
    assert "You already have a gym named" in dup.text


async def test_back_and_forward_keeps_added_gyms(
    env: tuple[Athlete, FullInMemoryVenues],
) -> None:
    athlete, _ = env
    await _climber_at_gyms(athlete)
    assert athlete.client.post("/onboarding/gyms", data=MURALL, headers=HX).status_code == 200

    assert athlete.client.get("/onboarding/more").status_code == 200
    assert athlete.client.get("/onboarding/climbing/schedule").status_code == 200
    back = athlete.client.get("/onboarding/gyms")

    assert back.status_code == 200
    assert "Murall" in back.text
    assert "Continue" in back.text


async def test_edit_and_remove_gym_and_missing_gym_404(
    env: tuple[Athlete, FullInMemoryVenues],
) -> None:
    athlete, venues = env
    await _climber_at_gyms(athlete)
    assert athlete.client.post("/onboarding/gyms", data=MURALL, headers=HX).status_code == 200
    [gym] = venues.own(athlete.user.id)

    edited = athlete.client.post(
        f"/onboarding/gyms/{gym.id}",
        data={**MURALL, "name": "Murall Krakowska"},
        headers=HX,
    )
    assert edited.status_code == 200
    assert "Murall Krakowska" in edited.text

    missing_edit = athlete.client.post(f"/onboarding/gyms/{uuid4()}", data=MURALL, headers=HX)
    assert missing_edit.status_code == 404

    missing_delete = athlete.client.delete(f"/onboarding/gyms/{uuid4()}", headers=HX)
    assert missing_delete.status_code == 404

    removed = athlete.client.delete(f"/onboarding/gyms/{gym.id}", headers=HX)
    assert removed.status_code == 200
    assert "<main" not in removed.text
    assert "Skip for now" in removed.text
    assert venues.own(athlete.user.id) == []


async def test_cannot_skip_later_sport_steps_past_gyms(
    env: tuple[Athlete, FullInMemoryVenues],
) -> None:
    athlete, _ = env
    await _climber_at_gyms(athlete)
    await athlete.answers.add_sport(athlete.user.id, "gym")

    summary = athlete.client.get("/onboarding/summary", follow_redirects=False)
    assert summary.status_code == 303
    assert summary.headers["location"] == "/onboarding/gym/goals"

    gym_goals = athlete.client.get("/onboarding/gym/goals", follow_redirects=False)
    assert gym_goals.status_code == 200

    for step in SPORT_STEPS:
        await athlete.answers.skip_answer(athlete.user.id, step, "gym")
    assert athlete.client.get("/onboarding/summary", follow_redirects=False).status_code == 200
