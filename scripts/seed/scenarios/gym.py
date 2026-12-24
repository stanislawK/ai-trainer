"""Gym training to look at in History and stats (ADR-0013, #881)."""

from collections.abc import Sequence
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from ai_trainer.domain.athlete_profile import AthleteProfile
from ai_trainer.domain.exercises import ExerciseMeasure
from ai_trainer.domain.goals import Goal, GoalKind
from ai_trainer.domain.sports.gym.payload import Exercise
from scripts.seed.builders.gym import GYM_PROFILE, gym_session, lift
from scripts.seed.scenario import Scenario, SeedData, SeedExercise, SeedSession

_ZONE = ZoneInfo("Europe/Warsaw")
_TRAINED_AT = time(18)


def _lower(squat_kg: float, deadlift_kg: float) -> tuple[Exercise, ...]:
    return (
        lift("Back squat", sets=3, reps=5, kg=squat_kg),
        lift("Romanian deadlift", sets=3, reps=8, kg=deadlift_kg),
    )


def _upper(bench_kg: float, pull_up_reps: int) -> tuple[Exercise, ...]:
    return (
        lift("Bench press", sets=3, reps=8, kg=bench_kg),
        lift("Pull-up", sets=3, reps=pull_up_reps),
    )


# Days before the run, with what was trained: two workouts a week, each lift harder every week.
# The latest is two days back, so none is in the future whatever the hour of the run.
_WORKOUTS = (
    (26, _lower(80, 60)),
    (23, _upper(55, 5)),
    (19, _lower(82.5, 65)),
    (16, _upper(57.5, 6)),
    (12, _lower(85, 70)),
    (9, _upper(60, 7)),
    (5, _lower(87.5, 75)),
    (2, _upper(62.5, 8)),
)


def _typed(exercise: Exercise) -> str:
    first = exercise.sets[0]
    at = f" at {first.load.original}" if first.load else ""
    return f"{exercise.name_as_typed} {len(exercise.sets)}x{first.reps}{at}"


def _sessions(
    anchor: datetime, workouts: Sequence[tuple[int, tuple[Exercise, ...]]]
) -> tuple[SeedSession, ...]:
    today = anchor.astimezone(_ZONE).date()
    sessions = []
    for days_ago, exercises in workouts:
        day = today - timedelta(days=days_ago)
        sessions.append(
            SeedSession(
                sport_id="gym",
                text=", ".join(_typed(exercise) for exercise in exercises),
                logged_at=datetime.combine(day, _TRAINED_AT, _ZONE).astimezone(anchor.tzinfo),
                draft=gym_session(day, *exercises, timezone=_ZONE.key),
            )
        )
    return tuple(sessions)


def _build(anchor: datetime) -> SeedData:
    today = anchor.astimezone(_ZONE).date()
    return SeedData(
        sport_profiles={"gym": GYM_PROFILE},
        goals=(
            Goal(
                text="Squat 100 kg for 5 reps",
                target_date=today + timedelta(days=90),
                sport_id="gym",
                kind=GoalKind.STRENGTH,
            ),
        ),
        profile=AthleteProfile(birth_year=today.year - 34, height_cm=178, weight_kg=76.5),
        sessions=_sessions(anchor, _WORKOUTS),
    )


def _two_names(anchor: datetime) -> SeedData:
    raises = SeedExercise("Dumbbell lateral raise", ExerciseMeasure.LOAD_REPS)
    workouts = (
        (9, (lift("rising straight arms", sets=4, reps=10, kg=6),)),
        (2, (lift("rising arms to sides", sets=4, reps=10, kg=7),)),
    )
    return SeedData(
        sport_profiles={"gym": GYM_PROFILE},
        aliases={
            exercise.name_as_typed: raises for _, exercises in workouts for exercise in exercises
        },
        sessions=_sessions(anchor, workouts),
    )


SCENARIOS = (
    Scenario(
        "gym",
        "8 gym sessions over the last four weeks with rising loads, a strength goal and a profile.",
        "training",
        _build,
    ),
    Scenario(
        "two-names",
        "2 gym sessions a week apart, one exercise logged under two typed names.",
        "training",
        _two_names,
    ),
)
