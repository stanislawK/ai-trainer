"""Onboarding flow ordering with venue sports (PRD 0015 F6, F18, ADR-0028, #972)."""

from ai_trainer.application.ai_onboarding import (
    OnboardingCard,
    Place,
    current_card,
    flow_of,
)
from ai_trainer.domain.onboarding import OnboardingStep
from ai_trainer.domain.sports.registry import default_sport_registry
from tests.onboarding_support import FakeOnboardingAnswers

REGISTRY = default_sport_registry()
ABOUT_YOU = OnboardingStep.ABOUT_YOU
SPORT_STEPS = (OnboardingStep.GOALS, OnboardingStep.LEVEL, OnboardingStep.SCHEDULE)


def test_flow_omits_gyms_without_venue_sport() -> None:
    places = flow_of(["gym"], sport_count=3, venue_sports=("climbing",))

    assert Place(OnboardingCard.GYMS) not in places
    assert places == (
        Place(OnboardingCard.SPORT),
        Place(OnboardingCard.ABOUT_YOU),
        Place(OnboardingCard.GOALS, "gym"),
        Place(OnboardingCard.LEVEL, "gym"),
        Place(OnboardingCard.SCHEDULE, "gym"),
        Place(OnboardingCard.MORE),
        Place(OnboardingCard.SUMMARY),
    )


def test_flow_inserts_gyms_once_after_first_venue_sport() -> None:
    places = flow_of(["gym", "climbing"], sport_count=3, venue_sports=("climbing",))

    assert places.count(Place(OnboardingCard.GYMS)) == 1
    assert places == (
        Place(OnboardingCard.SPORT),
        Place(OnboardingCard.ABOUT_YOU),
        Place(OnboardingCard.GOALS, "gym"),
        Place(OnboardingCard.LEVEL, "gym"),
        Place(OnboardingCard.SCHEDULE, "gym"),
        Place(OnboardingCard.GOALS, "climbing"),
        Place(OnboardingCard.LEVEL, "climbing"),
        Place(OnboardingCard.SCHEDULE, "climbing"),
        Place(OnboardingCard.GYMS),
        Place(OnboardingCard.MORE),
        Place(OnboardingCard.SUMMARY),
    )


def test_flow_places_gyms_before_more_when_climbing_is_first() -> None:
    places = flow_of(["climbing", "gym", "cycling"], sport_count=3, venue_sports=("climbing",))

    assert places == (
        Place(OnboardingCard.SPORT),
        Place(OnboardingCard.ABOUT_YOU),
        Place(OnboardingCard.GOALS, "climbing"),
        Place(OnboardingCard.LEVEL, "climbing"),
        Place(OnboardingCard.SCHEDULE, "climbing"),
        Place(OnboardingCard.GYMS),
        Place(OnboardingCard.GOALS, "gym"),
        Place(OnboardingCard.LEVEL, "gym"),
        Place(OnboardingCard.SCHEDULE, "gym"),
        Place(OnboardingCard.GOALS, "cycling"),
        Place(OnboardingCard.LEVEL, "cycling"),
        Place(OnboardingCard.SCHEDULE, "cycling"),
        Place(OnboardingCard.SUMMARY),
    )


def test_flow_default_venue_sports_is_empty() -> None:
    places = flow_of(["climbing"], sport_count=3)

    assert Place(OnboardingCard.GYMS) not in places


async def test_current_card_uses_registry_has_venue() -> None:
    from uuid import uuid4

    answers, user = FakeOnboardingAnswers(), uuid4()
    await answers.start(user, "climbing", "UTC")
    await answers.skip_answer(user, ABOUT_YOU, None)
    for step in SPORT_STEPS:
        await answers.skip_answer(user, step, "climbing")

    assert await current_card(user, answers=answers, registry=REGISTRY) == Place(
        OnboardingCard.GYMS
    )
