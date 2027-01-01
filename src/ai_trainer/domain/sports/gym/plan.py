"""What a gym plan needs (PRD 0019 B10, #1079) and how a planned workout prefills a draft
(#1083)."""

import re
from collections.abc import Mapping
from uuid import UUID

from pydantic import JsonValue

from ai_trainer.domain.sports.base import TRAINING_JARGON, GoalChoice, PlanSpec
from ai_trainer.domain.sports.gym.payload import (
    MAX_SETS,
    Exercise,
    GymPayload,
    GymSet,
    measure_of,
)
from ai_trainer.domain.sports.session_fields import MAX_DURATION_S

_SETS_BY_TIME = re.compile(
    r"(?P<sets>\d+)\s*(?:sets?\s*)?[x\u00d7]\s*(?P<val>\d+)\s*(?P<unit>min|m|sec|s)\b",
    re.IGNORECASE,
)
_SETS_BY_REPS = re.compile(r"(?P<sets>\d+)\s*(?:sets?\s*)?[x\u00d7]\s*(?P<reps>\d+)", re.IGNORECASE)
_SINGLE_TIME = re.compile(r"\b(?P<val>\d+)\s*(?P<unit>min|sec|s)\b", re.IGNORECASE)
_ONLY_SETS = re.compile(r"\b(?P<sets>\d+)\s*sets?\b", re.IGNORECASE)


def _seconds(value: int, unit: str) -> int:
    raw = value * 60 if unit.lower().startswith("m") else value
    return max(1, min(raw, MAX_DURATION_S))


def _sets_from_amount(amount: str) -> list[GymSet]:
    if match := _SETS_BY_TIME.search(amount):
        count = max(1, min(int(match.group("sets")), MAX_SETS))
        return [GymSet(duration_s=_seconds(int(match.group("val")), match.group("unit")))] * count
    if match := _SETS_BY_REPS.search(amount):
        count = max(1, min(int(match.group("sets")), MAX_SETS))
        reps = max(1, int(match.group("reps")))
        return [GymSet(reps=reps)] * count
    if match := _SINGLE_TIME.search(amount):
        return [GymSet(duration_s=_seconds(int(match.group("val")), match.group("unit")))]
    if match := _ONLY_SETS.search(amount):
        count = max(1, min(int(match.group("sets")), MAX_SETS))
        return [GymSet()] * count
    return [GymSet()]


def _parse_exercise_id(raw: object) -> UUID | None:
    if not isinstance(raw, str):
        return None
    try:
        return UUID(raw)
    except ValueError:
        return None


def _exercise_from_step(step: JsonValue) -> Exercise | None:
    if isinstance(step, str):
        name = step.strip()
        if not name:
            return None
        sets = _sets_from_amount(name)
        return Exercise(name_as_typed=name, measure=measure_of(sets[0]), sets=sets)
    if not isinstance(step, Mapping):
        return None
    exercise_ref = step.get("exercise")
    exercise_id: UUID | None = None
    ref_name = ""
    if isinstance(exercise_ref, Mapping):
        exercise_id = _parse_exercise_id(exercise_ref.get("exercise_id"))
        raw_name = exercise_ref.get("name")
        if isinstance(raw_name, str):
            ref_name = raw_name.strip()
    what = step.get("what_to_do")
    name = ref_name or (what.strip() if isinstance(what, str) else "")
    if not name:
        return None
    raw_amount = step.get("amount")
    sets = _sets_from_amount(raw_amount if isinstance(raw_amount, str) else "")
    return Exercise(
        exercise_id=exercise_id,
        name_as_typed=name,
        measure=measure_of(sets[0]),
        sets=sets,
    )


def prefill_gym_draft_payload(workout: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
    """Converts a planned gym workout document into a validated `GymPayload` dict."""
    raw_steps = workout.get("steps")
    steps = list(raw_steps) if isinstance(raw_steps, list) else []
    main_steps = [
        step for step in steps if isinstance(step, Mapping) and step.get("kind") == "main"
    ]
    selected = main_steps or steps
    exercises = [ex for step in selected if (ex := _exercise_from_step(step)) is not None]
    if not exercises:
        exercises = [Exercise(name_as_typed="Planned gym workout", measure="reps", sets=[GymSet()])]
    return GymPayload(activities=exercises).model_dump(mode="json")


GYM_PLAN = PlanSpec(
    movements=(
        "squat",
        "leg press",
        "lunge",
        "deadlift",
        "hip thrust",
        "bench press",
        "push-up",
        "shoulder press",
        "row",
        "lat pulldown",
        "plank",
    ),
    knowledge_queries=(
        "How many sets, repetitions and sessions a week build strength in beginners?",
        "How to increase weight safely from week to week in strength training?",
    ),
    required_fields=(
        "exercise_key",
        "alternative_keys",
        "difficulty_guidance",
        "effort_feel",
        "rest",
    ),
    jargon=(
        *TRAINING_JARGON,
        "1RM",
        "one-rep max",
        "AMRAP",
        "RIR",
        "reps in reserve",
        "concentric",
        "eccentric",
        "superset",
    ),
    goal_choices=(
        GoalChoice(id="get_stronger", text="Get stronger"),
        GoalChoice(id="build_muscle", text="Build muscle"),
        GoalChoice(id="lose_weight", text="Lose weight"),
        GoalChoice(id="move_better", text="Move with less stiffness"),
        GoalChoice(id="stay_healthy", text="Stay healthy"),
    ),
    prefill_draft_payload=prefill_gym_draft_payload,
)
