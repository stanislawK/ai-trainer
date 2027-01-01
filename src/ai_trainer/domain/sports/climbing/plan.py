"""What a climbing plan needs (PRD 0019 B10, #1079). The exercise catalogue holds no climbing, so
its steps are described in words."""

from ai_trainer.domain.sports.base import TRAINING_JARGON, GoalChoice, PlanSpec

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
)
