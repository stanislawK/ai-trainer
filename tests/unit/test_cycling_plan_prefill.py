"""How a planned ride prefills a session draft (#1080), over #1083's `prefill_draft_payload`."""

import pytest
from pydantic import JsonValue

from ai_trainer.domain.plan_workouts import PlannedStep, StepInterval
from ai_trainer.domain.sports.cycling.payload import CyclingPayload, Ride
from ai_trainer.domain.sports.registry import default_sport_registry
from tests.plan_support import planned_workout


def _step(interval: StepInterval | None) -> PlannedStep:
    return planned_workout(None).steps[0].model_copy(update={"intervals": interval})


def _ride(*intervals: StepInterval | None) -> dict[str, JsonValue]:
    steps = tuple(_step(interval) for interval in intervals)
    return planned_workout(None).model_copy(update={"steps": steps}).model_dump(mode="json")


def _prefilled(workout: dict[str, JsonValue]) -> CyclingPayload:
    plan = default_sport_registry().get("cycling").plan
    assert plan is not None
    assert plan.prefill_draft_payload is not None
    return CyclingPayload.model_validate(plan.prefill_draft_payload(workout))


def test_a_planned_ride_prefills_one_ride_of_its_steps_time() -> None:
    warm_up = StepInterval(repeats=1, work_seconds=600, effort="easy", recovery_seconds=0)
    hard = StepInterval(repeats=4, work_seconds=60, effort="hard", recovery_seconds=120)

    payload = _prefilled(_ride(warm_up, hard))

    assert payload.activities == [Ride(moving_time_min=22)]


@pytest.mark.parametrize(
    "workout", [_ride(None), {"steps": []}, {"blocks": []}], ids=["no-numbers", "empty", "other"]
)
def test_a_ride_without_numbers_prefills_no_time(workout: dict[str, JsonValue]) -> None:
    assert _prefilled(workout).activities == [Ride()]


def test_every_sport_with_plans_can_prefill_a_planned_session() -> None:
    """The workout page always offers "Log as planned"."""
    planned = [sport for sport in default_sport_registry().all() if sport.plan is not None]

    assert {sport.id for sport in planned} >= {"gym", "climbing", "cycling"}
    assert [s.id for s in planned if s.plan and s.plan.prefill_draft_payload is None] == []
