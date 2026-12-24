"""Gym training as the app's own domain objects, for scenarios and unit tests (ADR-0013, #881)."""

from datetime import date

from ai_trainer.domain.sport_profile import SportProfile
from ai_trainer.domain.sports.base import DateSource
from ai_trainer.domain.sports.gym.payload import Exercise, GymPayload, GymSet, Load, measure_of
from ai_trainer.domain.training import SessionDraft

# One profile for every scenario that logs gym training, so combining them merges to the same one.
GYM_PROFILE = SportProfile(
    level="Two years of barbell training",
    exercises="Back squat, bench press, Romanian deadlift, pull-up",
    sessions_per_week=2,
    session_minutes=60,
    preferred_days=(1, 4),
)


def _exercise(
    name: str, *sets: GymSet, circuit: int | None = None, rounds: int | None = None
) -> Exercise:
    """The athlete keeps the name, so a confirm makes the custom exercise that History and stats
    group by."""
    return Exercise(
        name_as_typed=name,
        keep_name=True,
        measure=measure_of(sets[0]),
        sets=list(sets),
        circuit=circuit,
        rounds=rounds,
    )


def lift(name: str, *, sets: int, reps: int, kg: float | None = None) -> Exercise:
    """`sets` equal sets, bodyweight without `kg`."""
    load = None if kg is None else Load(original=f"{kg:g} kg", value=kg, unit="kg", kg=kg)
    return _exercise(name, *[GymSet(reps=reps, load=load)] * sets)


def hold(name: str, *, seconds: int) -> Exercise:
    """One timed set, such as a stretch or a plank."""
    return _exercise(name, GymSet(duration_s=seconds))


def cardio(name: str, *, metres: float, seconds: int) -> Exercise:
    """One distance with its time, whose pace the app works out (B42)."""
    return _exercise(name, GymSet(distance_m=metres, duration_s=seconds))


def circuit(rounds: int, *exercises: tuple[str, int]) -> tuple[Exercise, ...]:
    """A session's one circuit of `(name, reps)` exercises, each round a set (B43)."""
    return tuple(
        _exercise(name, *[GymSet(reps=reps)] * rounds, circuit=1, rounds=rounds)
        for name, reps in exercises
    )


def gym_session(
    day: date,
    *exercises: Exercise,
    timezone: str = "Europe/Warsaw",
    duration_min: int | None = None,
    rpe: int | None = None,
    date_source: DateSource = "stated",
) -> SessionDraft:
    """The draft of one workout on the athlete's local `day`."""
    return SessionDraft(
        occurred_on=day,
        date_source=date_source,
        timezone=timezone,
        duration_min=duration_min,
        rpe=rpe,
        payload=GymPayload(activities=list(exercises)).model_dump(mode="json"),
    )
