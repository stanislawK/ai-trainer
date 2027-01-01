"""What a cycling plan needs (PRD 0019 B10, #1080). Its steps are timed, so each also keeps its
numbers for a device. Effort is a feeling, not a power or a heart rate: the app has measured
neither."""

from ai_trainer.domain.sports.base import TRAINING_JARGON, PlanSpec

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
    timed_steps=True,
)
