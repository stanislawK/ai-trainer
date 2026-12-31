"""What a plan proposal and a draft of it must hold (ADR-0043, #1077)."""

from uuid import uuid4

import pytest
from pydantic import ValidationError

from ai_trainer.domain.plans import (
    NewPlanDraft,
    PlanBase,
    PlanPhase,
    PlanProposal,
    StalePlanDraftError,
    check_base,
)
from tests.plan_support import proposal


def _phase(start: int, end: int) -> PlanPhase:
    return PlanPhase(name="Base", start_week=start, end_week=end, focus_summary="")


@pytest.mark.parametrize(
    "phases",
    [
        (),
        ((1, 3),),
        ((1, 5),),
        ((2, 4),),
        ((1, 2), (4, 4)),
        ((1, 3), (3, 4)),
        ((1, 4), (5, 4)),
    ],
    ids=["none", "short", "long", "late-start", "gap", "overlap", "backwards"],
)
def test_phases_must_cover_each_week_once(phases: tuple[tuple[int, int], ...]) -> None:
    fields = dict(proposal()) | {"phases": tuple(_phase(*weeks) for weeks in phases)}
    with pytest.raises(ValidationError, match="phases must"):
        PlanProposal.model_validate(fields)


def test_a_session_is_in_one_of_the_plans_weeks() -> None:
    good = proposal()
    late = good.sessions[0].model_copy(update={"week_number": 5})
    with pytest.raises(ValidationError, match="after the plan's last"):
        PlanProposal.model_validate(dict(good) | {"sessions": (late,)})


def test_a_plan_has_four_to_twelve_weeks() -> None:
    for weeks in (3, 13):
        with pytest.raises(ValidationError, match="weeks_count"):
            PlanProposal.model_validate(dict(proposal()) | {"weeks_count": weeks})


def test_only_a_change_names_a_base() -> None:
    base = PlanBase(plan_id=uuid4(), version=1)
    with pytest.raises(ValidationError, match="has no base"):
        NewPlanDraft(sport_id="gym", kind="create", base=base, proposal=proposal())
    with pytest.raises(ValidationError, match="has no base"):
        NewPlanDraft(sport_id="gym", kind="adjust", proposal=proposal())


def test_a_draft_of_another_version_is_stale_even_while_the_plan_is_active() -> None:
    with pytest.raises(StalePlanDraftError):
        check_base(PlanBase(plan_id=uuid4(), version=1), status="active", version=2)
