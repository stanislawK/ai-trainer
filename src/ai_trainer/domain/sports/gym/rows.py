"""Gym payload read into the typed rows of ADR-0032 (tickets #376 and #395), and what the rows
give back to the extraction. Only the gym's `ActivityStore` writes these rows; a draft stays
JSONB. A value the message didn't give stays `None`, never estimated (B38, ADR-0032 invariant
4)."""

import re
from collections.abc import Mapping, Sequence
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, JsonValue

from ai_trainer.domain.sports.gym.normalize import to_kg
from ai_trainer.domain.sports.gym.payload import (
    Exercise,
    GymPayload,
    GymSet,
    Load,
    LoadUnit,
    MachineNew,
    Measure,
)
from ai_trainer.domain.sports.gym.schemes import name_key

# The first number in a load as typed: "45kg", "22,5 kg", "225 lb".
_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")


class GymSetRow(BaseModel):
    """One `gym_sets` row: "3 x 8" is three equal rows."""

    model_config = ConfigDict(frozen=True)

    set_no: int
    reps: int | None
    load_kg: Decimal | None
    load_original: str | None
    duration_s: int | None = None
    distance_m: Decimal | None = None
    band_label: str | None = None
    incline_pct: Decimal | None = None
    machine_level: int | None = None
    watts: int | None = None


class GymEntryRow(BaseModel):
    """One `gym_exercise_entries` row and its sets, in the order logged."""

    model_config = ConfigDict(frozen=True)

    exercise_id: UUID | None = None
    name_as_typed: str
    measure: Measure
    per_side: bool = False
    implements: int | None = None
    rir: int | None
    sets: tuple[GymSetRow, ...]
    # The entry's circuit within its log and the circuit's rounds, both None outside one (#632).
    circuit: int | None = None
    rounds: int | None = None
    # The draft's machine (ADR-0037, #676), which the store turns into `athlete_machine_id`.
    machine_id: UUID | None = None
    machine_new: MachineNew | None = None


# What the store writes in place of a `GymEntryRow`'s own columns.
NOT_COLUMNS = frozenset({"sets", "machine_id", "machine_new"})


def _set(set_no: int, gym_set: GymSet) -> GymSetRow:
    load = gym_set.load
    distance = gym_set.distance_m
    incline = gym_set.incline_pct
    return GymSetRow(
        set_no=set_no,
        reps=gym_set.reps,
        load_kg=None if load is None else Decimal(str(load.kg)),
        load_original=None if load is None else load.original,
        duration_s=gym_set.duration_s,
        distance_m=None if distance is None else Decimal(str(distance)),
        band_label=gym_set.band_label,
        incline_pct=None if incline is None else Decimal(str(incline)),
        machine_level=gym_set.machine_level,
        watts=gym_set.watts,
    )


def _entry(exercise: Exercise) -> GymEntryRow:
    return GymEntryRow(
        exercise_id=exercise.exercise_id,
        name_as_typed=exercise.name_as_typed,
        measure=exercise.measure,
        per_side=exercise.per_side,
        implements=exercise.implements,
        rir=exercise.rir,
        sets=tuple(_set(set_no, gym_set) for set_no, gym_set in enumerate(exercise.sets, start=1)),
        circuit=exercise.circuit,
        rounds=exercise.rounds,
        machine_id=exercise.machine_id,
        machine_new=exercise.machine_new,
    )


def entries_of(payload: GymPayload) -> tuple[GymEntryRow, ...]:
    return tuple(_entry(exercise) for exercise in payload.activities)


def unit_of(load_original: str, load_kg: Decimal) -> LoadUnit | None:
    """The unit a stored load was typed in, read back from its first typed number and its kg,
    for the recent exercises' unit hint (#206); `None` when neither unit gives that kg.
    Owner-chosen at #376's plan gate: the rows keep kg and the text, not the unit."""
    number = _NUMBER.search(load_original)
    if number is None:
        return None
    value = float(number.group().replace(",", "."))
    kg = float(load_kg)
    if to_kg(value, "kg") == kg:
        return "kg"
    if to_kg(value, "lb") == kg:
        return "lb"
    return None


def load_of(original: str | None, load_kg: Decimal) -> Load:
    """A stored load read back as a `Load` for display (ticket #515): the text as typed, its kg,
    and the unit and number read from that text. Not validated: the row was valid when written,
    and a tiny load can sit at 0 kg."""
    text = original if original is not None else f"{load_kg:g} kg"
    unit = unit_of(text, load_kg) or "kg"
    number = _NUMBER.search(text)
    value = float(number.group().replace(",", ".")) if number else float(load_kg)
    return Load.model_construct(original=text, value=value, unit=unit, kg=float(load_kg))


class RecentExercise(BaseModel):
    """An exercise of a recent session as the rows give it back: the name as typed and the
    unit its load was in."""

    name: str
    unit: LoadUnit | None = None


class RecentGymSession(BaseModel):
    activities: list[RecentExercise]


def recent_exercises(payloads: Sequence[Mapping[str, JsonValue]]) -> tuple[str, ...]:
    """The exercises of the athlete's recent sessions, each once with the unit its load was in
    ("bench press (lb)"), from the most recent session first (ticket #206), as the gym's
    `ActivityStore` reads them from the rows (ticket #376)."""
    seen: dict[tuple[str, str | None], str] = {}
    for session in payloads:
        for exercise in RecentGymSession.model_validate(session).activities:
            unit = exercise.unit
            entry = exercise.name if unit is None else f"{exercise.name} ({unit})"
            seen.setdefault((name_key(exercise.name), unit), entry)
    return tuple(seen.values())
