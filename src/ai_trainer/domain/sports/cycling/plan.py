"""What a cycling plan needs (PRD 0019 B10, #1080). Its steps are timed, so each also keeps its
numbers for a device, and a planned ride prefills a draft from them (#1083). Effort is a feeling,
not a power or a heart rate: the app has measured neither."""

from collections.abc import Mapping

from pydantic import JsonValue, ValidationError

from ai_trainer.domain.plan_workouts import PlannedWorkout
from ai_trainer.domain.sports.base import TRAINING_JARGON, PlanSpec
from ai_trainer.domain.sports.cycling.payload import CyclingPayload, Ride


def prefill_cycling_draft_payload(workout: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
    """One ride as long as the planned steps, or with no time when they hold no numbers."""
    try:
        steps = PlannedWorkout.model_validate(workout).steps
    except ValidationError:
        steps = ()
    rides = [step.intervals for step in steps if step.intervals]
    seconds = sum(ride.repeats * (ride.work_seconds + ride.recovery_seconds) for ride in rides)
    ride = Ride(moving_time_min=max(1, round(seconds / 60)) if seconds else None)
    return CyclingPayload(activities=[ride]).model_dump(mode="json")


CYCLING_PLAN = PlanSpec(
    knowledge_queries=(
        "How should beginner cyclists mix easy and hard riding in a week?",
        "How to increase riding time safely from week to week?",
    ),
    required_fields=("difficulty_guidance", "effort_feel", "rest", "stop_cue"),
    jargon=(
        *TRAINING_JARGON,
        "FTP",
        "TSS",
        "VO2 max",
        "cadence",
        "functional threshold",
        "lactate threshold",
        "over-under",
        "polarized",
        "polarised",
        "sweet spot",
        "training stress",
        "zone 2",
    ),
    prefill_draft_payload=prefill_cycling_draft_payload,
    timed_steps=True,
)
