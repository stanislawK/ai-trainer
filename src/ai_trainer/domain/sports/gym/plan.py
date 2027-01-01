"""What a gym plan needs (PRD 0019 B10, #1079)."""

from ai_trainer.domain.sports.base import TRAINING_JARGON, GoalChoice, PlanSpec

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
)
