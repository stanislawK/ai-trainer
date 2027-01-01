"""`ActivePlanReader` (PRD 0019 B58, ticket #1087): which week a day falls in, and stored sessions
whose workout or citations aren't a generated plan's own shape."""

from collections.abc import Mapping
from datetime import date, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import JsonValue

from ai_trainer.application.active_plan import (
    ActivePlanPage,
    ActivePlanReader,
    ActivePlanView,
    PlannedSessionView,
)
from ai_trainer.domain.plans import TrainingPlan
from ai_trainer.domain.sports.registry import default_sport_registry
from ai_trainer.llm.evals.answer_smoke import _read_cases
from ai_trainer.llm.evals.plan_fixtures import CasePlans
from ai_trainer.llm.evals.smoke import read_smoke_set
from tests.plan_support import START, FixedPlans, explained_plan, stored_plan

_ALICE = uuid4()
_LAST = START + timedelta(weeks=4, days=-1)


async def _read(plan: TrainingPlan, day: date = START) -> ActivePlanView:
    reader = ActivePlanReader(FixedPlans({_ALICE: [plan]}), default_sport_registry())
    page = await reader.read(_ALICE, "gym", day)
    assert isinstance(page, ActivePlanPage)
    (view,) = page.plans
    return view


@pytest.mark.parametrize(
    ("day", "day_is", "week"),
    [
        (START - timedelta(days=1), "before_start", 1),
        (START, "in_plan", 1),
        (START + timedelta(days=7), "in_plan", 2),
        (_LAST, "in_plan", 4),
        (_LAST + timedelta(days=1), "after_end", 4),
    ],
)
async def test_a_day_outside_the_plan_shows_its_nearest_week_and_says_so(
    day: date, day_is: str, week: int
) -> None:
    view = await _read(stored_plan("gym", explained_plan()), day)

    assert (view.day_is, view.week.number, view.ends_on) == (day_is, week, _LAST)
    assert [d.weekday for d in view.week.days if not d.rest] == ["Tuesday", "Saturday"]


async def test_a_session_keeps_the_choice_apart_from_the_science() -> None:
    view = await _read(stored_plan("gym", explained_plan()))

    (session,) = view.week.days[1].sessions
    assert session.steps == ("Goblet Squat: 3 sets of 8",)
    assert session.personal_tailoring == "Two days fit your week."
    assert (session.evidence, session.uncertainty_or_conflict) == (
        "supported",
        "Little is known past 60.",
    )


async def test_a_plan_stored_before_intervals_still_reads_its_steps() -> None:
    """Steps written before #1080 have no `intervals` key."""
    plan = stored_plan("gym", explained_plan())

    def without_intervals(workout: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
        steps = workout["steps"]
        assert isinstance(steps, list)
        old: list[JsonValue] = [
            {k: v for k, v in s.items() if k != "intervals"} for s in steps if isinstance(s, dict)
        ]
        return {**workout, "steps": old}

    older = tuple(
        session.model_copy(update={"workout": without_intervals(session.workout)})
        for session in plan.sessions
    )

    view = await _read(plan.model_copy(update={"sessions": older}))

    assert view.week.days[1].sessions[0].steps == ("Goblet Squat: 3 sets of 8",)


async def test_a_session_stored_in_another_shape_keeps_its_own_lines() -> None:
    plan = stored_plan("gym", explained_plan())
    odd = tuple(
        session.model_copy(update={"workout": {"blocks": []}, "citations": ({"url": "x"},)})
        for session in plan.sessions
    )

    view = await _read(plan.model_copy(update={"sessions": odd}))

    assert view.week.days[1].sessions == (
        PlannedSessionView(
            title="Gym base session",
            status="planned",
            duration_min=45,
            effort="Moderate",
            why="It builds your base.",
        ),
    )


async def test_the_smoke_sets_plans_read_as_the_apps_do() -> None:
    """The committed fixtures reach the model in the shape a generated plan has (ADR-0034)."""
    root = Path(__file__).parents[2] / "evals" / "smoke"
    cases = {
        case.name: case.metadata.plans
        for case in _read_cases(read_smoke_set("plan.answer", smoke_root=root))
    }
    sports = default_sport_registry()

    rest = await ActivePlanReader(CasePlans(cases["rest day"]), sports).read(_ALICE, "gym", START)
    fingers = await ActivePlanReader(CasePlans(cases["sources disagree"]), sports).read(
        _ALICE, None, START
    )

    assert isinstance(rest, ActivePlanPage)
    assert [(plan.title, plan.version) for plan in rest.plans] == [("Steady strength", 2)]
    assert rest.plans[0].week.days[3].rest is True
    assert isinstance(fingers, ActivePlanPage)
    (session,) = fingers.plans[0].week.days[2].sessions
    assert session.evidence == "conflicting"
    assert [claim.source for claim in session.claims] == [
        "Synthetic trial of early finger training"
    ]
