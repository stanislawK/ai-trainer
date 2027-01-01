"""`PlanInputs`: what a new plan asks for next and what it assumes (PRD 0019 B57, #1081)."""

from datetime import date

import pytest
from pydantic import ValidationError

from ai_trainer.domain.goals import Goal
from ai_trainer.domain.onboarding import OnboardingStep
from ai_trainer.domain.plan_inputs import PlanInputs, goal_for, joined_limits, stated_weeks
from ai_trainer.domain.plans import PlanProposal
from ai_trainer.domain.sports.base import GENERAL_GOALS
from ai_trainer.domain.sports.registry import default_sport_registry
from tests.plan_support import proposal

_MONDAY = date(2027, 1, 4)
_FULL = PlanInputs(
    sport_id="gym",
    goal_text="Get stronger",
    level="beginner",
    limits="none",
    equipment="a gym",
    sessions_per_week=2,
    session_minutes=60,
    weeks_count=6,
    start_date=_MONDAY,
)


def _keys(inputs: PlanInputs) -> list[str]:
    return [a.key for a in inputs.assumptions(weeks_count=8, start_date=_MONDAY)]


def test_what_is_missing_is_asked_in_order() -> None:
    inputs = PlanInputs(sport_id="gym", goal_text="  ")
    assert inputs.missing() == "plan_goal"
    inputs = inputs.changed({"goal_text": "Get stronger"})
    assert inputs.missing() == "plan_level"
    inputs = inputs.changed({"level": "new"})
    assert inputs.missing() == "plan_sessions"
    assert inputs.changed({"preferred_days": (0, 2)}).missing() == "plan_minutes"
    inputs = inputs.changed({"sessions_per_week": 2})
    assert inputs.missing() == "plan_minutes"
    assert inputs.changed({"session_minutes": 45}).missing() is None


def test_only_what_nobody_said_is_assumed() -> None:
    assert _keys(_FULL) == []
    bare = _FULL.changed(
        {"limits": None, "equipment": None, "weeks_count": None, "start_date": None}
    )
    assert _keys(bare) == ["limits", "equipment", "weeks", "start_date"]


@pytest.mark.parametrize("typed", ["", "  ", "unknown", " Unknown "])
def test_blank_or_unknown_limits_stay_unknown(typed: str) -> None:
    assert _FULL.changed({"limits": typed}).limits is None


def test_an_unread_text_flags_known_limits_until_the_athlete_states_them() -> None:
    unread = _FULL.model_copy(
        update={"unread": {OnboardingStep.ABOUT_YOU: "my knee", OnboardingStep.GOALS: "my knee"}}
    )
    assert _keys(unread) == ["limits"]
    assert _keys(unread.changed({"equipment": "dumbbells"})) == ["limits"]
    stated = unread.changed({"limits": "none"})
    assert _keys(stated) == []
    assert stated.unread == {OnboardingStep.GOALS: "my knee"}


def test_a_change_out_of_bounds_is_refused() -> None:
    with pytest.raises(ValidationError):
        _FULL.changed({"weeks_count": 13})
    with pytest.raises(ValidationError):
        _FULL.changed({"preferred_days": (7,)})


@pytest.mark.parametrize(
    ("today", "first"),
    [
        (date(2027, 1, 4), date(2027, 1, 4)),
        (date(2027, 1, 5), date(2027, 1, 11)),
        (date(2027, 1, 10), date(2027, 1, 11)),
    ],
)
def test_a_plan_starts_on_the_next_monday_today_included(today: date, first: date) -> None:
    assert _FULL.changed({"start_date": None}).first_day(today) == first
    assert _FULL.first_day(today) == _MONDAY


@pytest.mark.parametrize(
    ("target", "weeks"),
    [
        (None, 8),
        (date(2027, 1, 10), 4),
        (date(2027, 2, 13), 5),
        (date(2027, 2, 14), 6),
        (date(2027, 12, 31), 12),
    ],
)
def test_the_length_follows_the_goals_date(target: date | None, weeks: int) -> None:
    inputs = _FULL.changed({"weeks_count": None, "goal_target_date": target})
    assert inputs.length(_MONDAY) == weeks
    assert inputs.changed({"weeks_count": 7}).length(_MONDAY) == 7


@pytest.mark.parametrize(
    ("known", "read", "joined"),
    [
        (None, None, None),
        ("asthma", None, "asthma"),
        ("asthma", "No injuries.", "asthma"),
        # A read's "none" is not the athlete's word for it.
        (None, "none", None),
        ("none", "sore knee", "sore knee"),
        (None, "sore knee", "sore knee"),
        ("asthma", "sore knee", "asthma, sore knee"),
        ("asthma, sore knee", "Sore knee", "asthma, sore knee"),
        ("warm joints", "arm", "warm joints, arm"),
    ],
)
def test_limits_are_joined_and_never_dropped(
    known: str | None, read: str | None, joined: str | None
) -> None:
    assert joined_limits(known, read) == joined


def test_the_sports_first_current_goal_is_used_else_a_general_one() -> None:
    today = date(2027, 1, 1)
    past = Goal(text="past", sport_id="gym", target_date=date(2026, 12, 31))
    general = Goal(text="general")
    climbing = Goal(text="climb", sport_id="climbing")
    gym = Goal(text="gym", sport_id="gym", target_date=today)
    assert goal_for([past, general, climbing, gym], "gym", today=today) == gym
    assert goal_for([past, climbing, general], "gym", today=today) == general
    assert goal_for([past, climbing], "gym", today=today) is None


@pytest.mark.parametrize(
    ("said", "weeks"),
    [
        ("Make me a 6-week plan", 6),
        ("a 6 week beginner gym plan please", 6),
        ("an eight-week program", 8),
        ("a gym plan for 10 weeks", 10),
        ("a plan for the next 5 weeks", 5),
        ("Ułóż mi 6-tygodniowy plan", 6),
        ("plan treningowy na 12 tygodni", 12),
        ("a 2-week plan", None),
        ("a 16-week plan", None),
        ("I had surgery 6 weeks ago, plan my return", None),
        ("a plan for 6 weeks after my surgery", None),
        ("I stopped 6 weeks ago plan me something", None),
        ("plan 3 days a week", None),
        ("make me a plan", None),
        # A span in the athlete's story is not the plan's length.
        ("I took 6 weeks off my plan, make me a new one", None),
        ("after 8 weeks on this program I stalled", None),
        ("I did a 3-week program, now I want a 6 week plan", 6),
        # Two lengths a plan could have: neither is taken, so the length is shown as assumed.
        ("I did a 6-week program, now I want a 4 week plan", None),
    ],
)
def test_the_length_a_request_names_is_read(said: str, weeks: int | None) -> None:
    assert stated_weeks(said) == weeks


def test_a_payload_saved_before_inputs_still_loads() -> None:
    saved = proposal().model_dump(mode="json")
    del saved["inputs"]
    assert PlanProposal.model_validate(saved).inputs is None
    kept = proposal().model_copy(update={"inputs": _FULL})
    assert PlanProposal.model_validate(kept.model_dump(mode="json")) == kept


def test_every_sport_with_plans_offers_a_card_of_goals() -> None:
    specs = [sport.plan for sport in default_sport_registry().all() if sport.plan is not None]
    assert specs
    for choices in (GENERAL_GOALS, *(spec.goal_choices for spec in specs)):
        assert 2 <= len(choices) <= 5
        assert len({choice.id for choice in choices}) == len(choices)
