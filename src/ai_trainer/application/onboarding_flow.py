"""Onboarding flow order and venue-sport placement (PRD 0015 F6, F18, ADR-0028, #972)."""

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from enum import StrEnum

from ai_trainer.domain.onboarding import OnboardingStep
from ai_trainer.domain.sports.registry import SportRegistry


class OnboardingCard(StrEnum):
    """The card a reload resumes at, derived from what the server holds (ADR-0028)."""

    SPORT = "sport"
    ABOUT_YOU = "about_you"
    GOALS = "goals"
    LEVEL = "level"
    SCHEDULE = "schedule"
    GYMS = "gyms"
    MORE = "more"
    SUMMARY = "summary"


# The steps asked per sport (B33), in card order.
SPORT_STEPS = (OnboardingStep.GOALS, OnboardingStep.LEVEL, OnboardingStep.SCHEDULE)
CARD_OF = {
    OnboardingStep.ABOUT_YOU: OnboardingCard.ABOUT_YOU,
    OnboardingStep.GOALS: OnboardingCard.GOALS,
    OnboardingStep.LEVEL: OnboardingCard.LEVEL,
    OnboardingStep.SCHEDULE: OnboardingCard.SCHEDULE,
}
STEP_OF = {card: step for step, card in CARD_OF.items()}


@dataclass(frozen=True)
class Place:
    """A card in the athlete's flow; a sport's step names its sport."""

    card: OnboardingCard
    sport_id: str | None = None


def venue_sports_of(registry: SportRegistry) -> tuple[str, ...]:
    """The sports in `registry` whose plugin declares `has_venue`."""
    return tuple(sport.id for sport in registry.all() if sport.has_venue)


def flow_of(
    sports: Sequence[str], *, sport_count: int, venue_sports: Collection[str] = ()
) -> tuple[Place, ...]:
    """Every card in order for an athlete with `sports`, of `sport_count` there are: the sport,
    About you, each sport's three steps in the order picked (with the skippable gyms card once
    after the first venue sport), "Add another sport?" while a sport is left, and the summary."""
    places = [Place(OnboardingCard.SPORT), Place(OnboardingCard.ABOUT_YOU)]
    gyms_added = False
    for sport in sports:
        places += [Place(CARD_OF[step], sport) for step in SPORT_STEPS]
        if not gyms_added and sport in venue_sports:
            places.append(Place(OnboardingCard.GYMS))
            gyms_added = True
    if len(sports) < sport_count:
        places.append(Place(OnboardingCard.MORE))
    places.append(Place(OnboardingCard.SUMMARY))
    return tuple(places)
