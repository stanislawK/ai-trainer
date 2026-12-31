"""What `plan.generate` writes, for the tests of #1079: a sound gym or climbing plan, which a test
breaks in one place."""

from typing import Any

from ai_trainer.domain.plan_workouts import PlanContent

PASSAGE = "Beginners who trained each muscle twice a week gained more strength than once a week."
CLAIM = {
    "claim": "Training a muscle twice a week builds more strength than once.",
    "passage_key": "p1",
    "quote": "trained each muscle twice a week gained more strength",
}


def step(sport_id: str, kind: str = "main", phases: int = 2, **changes: object) -> dict[str, Any]:
    written: dict[str, Any] = {
        "kind": kind,
        "what_to_do": "Move with control.",
        "amounts": [f"3 sets of {10 + phase} repetitions" for phase in range(phases)],
        "exercise_key": None,
        "difficulty_guidance": "",
        "effort_feel": "",
        "rest": "",
        "stop_cue": "",
        "alternative_keys": [],
    }
    if kind == "main":
        written |= {
            "difficulty_guidance": "Start with a weight you could lift 15 times.",
            "effort_feel": "You could do three more.",
            "rest": "2 minutes",
        }
        written |= (
            {"exercise_key": "e1", "alternative_keys": ["e2"]}
            if sport_id == "gym"
            else {"stop_cue": "Stop when your feet start to slip."}
        )
    return written | changes


def workout(sport_id: str, phases: int = 2, **changes: Any) -> dict[str, Any]:
    return {
        "title": "Full body",
        "effort_label": "Easy",
        "steps": [
            step(sport_id, "warm_up", phases),
            step(sport_id, "main", phases),
            step(sport_id, "cool_down", phases),
        ],
        "heavy": ["pulling"],
        "what": "One round of the whole body.",
        "why": "It teaches the movements your goal needs.",
        "personal_tailoring": "It fits your 60 minutes.",
        "scientific_basis": [CLAIM],
        "sources_conflict": False,
        "uncertainty_or_conflict": "The passage says little about people over 60.",
    } | changes


def content(
    sport_id: str = "gym", *workouts: dict[str, Any], phases: int = 2, **changes: object
) -> dict[str, Any]:
    return {
        "title": "First 4 weeks",
        "why_summary": "Two days a week, a little more each time.",
        "assumptions": ["You train at one gym."],
        "phases": [{"name": f"Stage {n}", "focus_summary": "Build."} for n in range(phases)],
        "workouts": list(workouts) or [workout(sport_id, phases), workout(sport_id, phases)],
    } | changes


def plan_content(sport_id: str = "gym", **changes: Any) -> PlanContent:
    return PlanContent.model_validate(content(sport_id, **changes))
