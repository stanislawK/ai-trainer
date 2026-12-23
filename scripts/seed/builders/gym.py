"""Gym training as the app's own domain objects, for scenarios and unit tests (ADR-0013, #881)."""

from datetime import date

from ai_trainer.domain.sports.gym.payload import Exercise, GymPayload, GymSet, Load, measure_of
from ai_trainer.domain.training import SessionDraft


def lift(name: str, *, sets: int, reps: int, kg: float | None = None) -> Exercise:
    """`sets` equal sets, bodyweight without `kg`. The athlete keeps the name, so a confirm makes
    the custom exercise that History and stats group by."""
    load = None if kg is None else Load(original=f"{kg:g} kg", value=kg, unit="kg", kg=kg)
    gym_set = GymSet(reps=reps, load=load)
    return Exercise(
        name_as_typed=name, keep_name=True, measure=measure_of(gym_set), sets=[gym_set] * sets
    )


def gym_session(day: date, *exercises: Exercise, timezone: str = "Europe/Warsaw") -> SessionDraft:
    """The draft of one workout on the athlete's local `day`."""
    return SessionDraft(
        occurred_on=day,
        date_source="stated",
        timezone=timezone,
        payload=GymPayload(activities=list(exercises)).model_dump(mode="json"),
    )
