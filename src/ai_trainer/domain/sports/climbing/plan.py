"""What a climbing plan needs (PRD 0019 B10, #1079) and how a planned workout prefills a draft
(#1083). The exercise catalogue holds no climbing, so its steps are described in words."""

import re
from collections.abc import Mapping

from pydantic import JsonValue

from ai_trainer.domain.sports.base import TRAINING_JARGON, GoalChoice, PlanSpec
from ai_trainer.domain.sports.climbing.payload import (
    ClimbingActivity,
    ClimbingDrill,
    ClimbingKind,
    ClimbingPayload,
    LoggedActivity,
)

_SETS_BY_REPS = re.compile(r"(?P<sets>\d+)\s*(?:sets?\s*)?[x\u00d7]\s*(?P<reps>\d+)", re.IGNORECASE)
_FIRST_INT = re.compile(r"\b(?P<count>\d+)\b")


def _climbing_kind(text: str) -> ClimbingKind | None:
    lowered = text.lower()
    if "boulder" in lowered:
        return "boulder"
    if "top rope" in lowered or "top-rope" in lowered or "toprope" in lowered:
        return "top_rope"
    if "lead" in lowered:
        return "lead"
    return None


def _activity_from_step(step: JsonValue) -> LoggedActivity | None:
    if isinstance(step, str):
        name, amount = step.strip(), step.strip()
    elif isinstance(step, Mapping):
        raw_what = step.get("what_to_do")
        raw_amount = step.get("amount")
        name = raw_what.strip() if isinstance(raw_what, str) else ""
        amount = raw_amount.strip() if isinstance(raw_amount, str) else ""
    else:
        return None
    if not name:
        return None
    kind = _climbing_kind(f"{name} {amount}")
    if kind is not None:
        match = _FIRST_INT.search(amount)
        count = max(1, int(match.group("count"))) if match else 1
        return ClimbingActivity(kind=kind, count=count)
    sets: int | None = None
    reps: int | None = None
    if match := _SETS_BY_REPS.search(amount):
        sets = max(1, int(match.group("sets")))
        reps = max(1, int(match.group("reps")))
    return ClimbingDrill(type="drill", name=name, sets=sets, reps=reps)


def prefill_climbing_draft_payload(workout: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
    """Converts a planned climbing workout document into a validated `ClimbingPayload` dict."""
    raw_steps = workout.get("steps")
    steps = list(raw_steps) if isinstance(raw_steps, list) else []
    main_steps = [
        step for step in steps if isinstance(step, Mapping) and step.get("kind") == "main"
    ]
    selected = main_steps or steps
    activities = [act for step in selected if (act := _activity_from_step(step)) is not None]
    if not activities:
        activities = [ClimbingDrill(type="drill", name="Planned climbing session")]
    return ClimbingPayload(activities=activities).model_dump(mode="json")


CLIMBING_PLAN = PlanSpec(
    knowledge_queries=(
        "How should climbing training be structured to climb harder grades?",
        "How much rest do fingers need between hard climbing sessions to avoid injury?",
    ),
    required_fields=("difficulty_guidance", "effort_feel", "rest", "stop_cue"),
    jargon=(
        *TRAINING_JARGON,
        "4x4",
        "antagonist",
        "ARC",
        "campusing",
        "crimp",
        "hangboard",
        "limit bouldering",
        "power endurance",
    ),
    goal_choices=(
        GoalChoice(id="climb_harder", text="Climb harder grades"),
        GoalChoice(id="climb_longer", text="Climb longer without tiring"),
        GoalChoice(id="better_technique", text="Climb with better technique"),
        GoalChoice(id="stay_healthy", text="Stay healthy"),
    ),
    prefill_draft_payload=prefill_climbing_draft_payload,
)
