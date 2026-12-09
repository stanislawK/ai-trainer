"""What `gym.extract` returns (ADR-0008, ADR-0014): an absolute date, how it was found, and
each exercise with its sets, reps, load exactly as typed, time, distance, band, sides, implements,
RIR and a machine's incline, level and watts (B38, B44), and the circuit it is done in with its
rounds (B43). The model copies the numbers and text
and picks the unit; code, not the model, converts to kg, seconds and metres, and reads the
measure. A log it can't read safely is a question instead: which movement an exercise name
means, or which unit a load typed without one is in, its readings likeliest first (B17, ticket
#206)."""

import math
import re
from collections.abc import Mapping, Sequence
from typing import Literal, Self, get_args

from pydantic import BaseModel, Field, JsonValue, field_validator, model_validator

from ai_trainer.domain.clarification import ChoiceOption
from ai_trainer.domain.sports.base import ExtractionQuestion, SessionEnvelope, SessionExtraction
from ai_trainer.domain.sports.gym.normalize import (
    SECONDS_PER_MINUTE,
    DistanceUnit,
    DurationUnit,
    normalize_load,
    to_metres,
    to_seconds,
)
from ai_trainer.domain.sports.gym.payload import (
    MAX_CIRCUIT,
    MAX_DISTANCE_M,
    MAX_DURATION_S,
    MAX_IMPLEMENTS,
    MAX_INCLINE_PCT,
    MAX_MACHINE_LEVEL,
    MAX_RIR,
    MAX_ROUNDS,
    MAX_SETS,
    MAX_WATTS,
    MIN_INCLINE_PCT,
    BandLabel,
    Exercise,
    ExerciseName,
    GymPayload,
    GymSet,
    LoadUnit,
    MachineText,
    check_circuits_hold_together,
    measure_of,
)
from ai_trainer.domain.sports.gym.rows import RecentGymSession

# A movement option's other readings, in one param (params are strings); no name holds a newline.
_OTHERS_SEPARATOR = "\n"
# How `recent_exercises` marks an entry's unit.
_RECENT_UNIT = re.compile(r"\s*\((?:kg|lb)\)\s*$")
# A load typed with its unit has letters in it ("60kg", "225 lb", "60 funtów"); "60" has none.
_UNIT_TEXT = re.compile(r"[^\W\d_]")


class ExtractedLoad(BaseModel):
    original: str = Field(min_length=1)
    value: float = Field(gt=0)
    # None when the message gives no unit ("@ 60") and the athlete's recent sessions don't
    # settle it; it is read as kg, owner-chosen at #159's plan gate and confirmed at #206's (all
    # athletes are in Europe), and the athlete can change it before confirming.
    unit: LoadUnit | None = None


class ExtractedDuration(BaseModel):
    value: float = Field(gt=0)
    unit: DurationUnit

    # Checked here, on the model's own output, so a wild value is sent back to it: the athlete
    # has no field to correct one until #398.
    @model_validator(mode="after")
    def _fits_a_set(self) -> Self:
        if to_seconds(self.value, self.unit) > MAX_DURATION_S:
            raise ValueError("a set's time is too long")
        return self


class ExtractedDistance(BaseModel):
    value: float = Field(gt=0)
    unit: DistanceUnit

    @model_validator(mode="after")
    def _fits_a_set(self) -> Self:
        if to_metres(self.value, self.unit) > MAX_DISTANCE_M:
            raise ValueError("a set's distance is too long")
        return self


class ExtractedExercise(BaseModel):
    name: ExerciseName
    sets: int | None = Field(default=None, ge=1, le=MAX_SETS)
    reps: int | None = Field(default=None, ge=1)
    load: ExtractedLoad | None = None
    duration: ExtractedDuration | None = None
    distance: ExtractedDistance | None = None
    band: BandLabel | None = None
    per_side: bool = False
    implements: int | None = Field(default=None, ge=1, le=MAX_IMPLEMENTS)
    rir: int | None = Field(default=None, ge=0, le=MAX_RIR)
    # A machine's settings, only as the message gives them, on every set (B44, ticket #631).
    incline: float | None = Field(
        default=None, ge=MIN_INCLINE_PCT, le=MAX_INCLINE_PCT, allow_inf_nan=False
    )
    level: int | None = Field(default=None, ge=1, le=MAX_MACHINE_LEVEL)
    watts: int | None = Field(default=None, ge=1, le=MAX_WATTS)
    # The circuit this exercise is done in, as the model numbers it, and its rounds, only when
    # the message says rounds, a circuit or EMOM (B43, ticket #633). The fields hold one round.
    circuit: int | None = Field(default=None, ge=1, le=MAX_CIRCUIT)
    rounds: int | None = Field(default=None, ge=1, le=MAX_ROUNDS)
    # A specific machine name, brand, model or qualifier typed in the log (B49, ticket #684).
    machine_phrase: MachineText | None = None

    @field_validator("machine_phrase", mode="before")
    @classmethod
    def _blank_machine_phrase_to_none(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip() or None
        return value

    # Checked on the model's own output, so a bad circuit is sent back to it.
    @model_validator(mode="after")
    def _rounds_are_its_sets(self) -> Self:
        if (self.circuit is None) != (self.rounds is None):
            raise ValueError("circuit and rounds are both given or both empty")
        if self.circuit is not None and self.sets is not None:
            raise ValueError("a circuit exercise leaves sets empty: its rounds are its sets")
        return self

    def to_exercise(self) -> Exercise:
        """No set count is one set with what was given (ADR-0032, #376's plan gate); a circuit
        exercise is one set per round, set *n* being round *n* (ADR-0032 #632 amendment)."""
        load = self.load
        gym_set = GymSet(
            reps=self.reps,
            load=None
            if load is None
            else normalize_load(load.original, load.value, load.unit or "kg"),
            duration_s=None
            if self.duration is None
            else to_seconds(self.duration.value, self.duration.unit),
            distance_m=None
            if self.distance is None
            else to_metres(self.distance.value, self.distance.unit),
            band_label=self.band,
            incline_pct=self.incline,
            machine_level=self.level,
            watts=self.watts,
        )
        return Exercise(
            name_as_typed=self.name,
            measure=measure_of(gym_set),
            per_side=self.per_side,
            implements=self.implements,
            rir=self.rir,
            sets=[gym_set] * (self.rounds or self.sets or 1),
            circuit=self.circuit,
            rounds=self.rounds,
            machine_phrase=self.machine_phrase,
        )


# The copy key of a movement option, and the prefix of a unit option's, in
# `components/gym_copy.html`.
_MOVEMENT_COPY_KEY = "gym_reading_movement"
_UNIT_COPY_KEY = "gym_reading_"


MAX_RPE = 10

# How hard the athlete said the session was, as a closed word the model picks ("hard",
# "ciężko"); code reads it as an RPE through `RPE_OF_EFFORT` (owner's table, ticket #622).
type Effort = Literal["very_easy", "easy", "moderate", "hard", "very_hard", "max"]

RPE_OF_EFFORT: Mapping[Effort, int] = {
    "very_easy": 2,
    "easy": 3,
    "moderate": 5,
    "hard": 7,
    "very_hard": 9,
    "max": 10,
}


class GymExtraction(SessionExtraction):
    """Besides the exercises, the session's own length when the log states it or is one class
    alone, and its effort as a word or a stated RPE (PRD 0013 B41, ticket #622); each is empty
    when the log doesn't give it. Every one is optional, so v1 to v6 outputs still read."""

    activities: list[ExtractedExercise] = Field(min_length=1)
    session_duration: ExtractedDuration | None = None
    effort: Effort | None = None
    rpe: int | None = Field(default=None, ge=1, le=MAX_RPE)

    # Held to the payload's rule here, so a split circuit is sent back to the model rather than
    # failing at `to_payload` (ticket #633).
    @model_validator(mode="after")
    def _circuits_hold_together(self) -> Self:
        check_circuits_hold_together([(e.circuit, e.rounds) for e in self.activities])
        return self

    def envelope(self) -> SessionEnvelope:
        """The length in whole minutes, a part minute counted as one; a stated RPE over the
        effort word's."""
        duration = self.session_duration
        return SessionEnvelope(
            duration_min=None
            if duration is None
            else max(1, math.ceil(to_seconds(duration.value, duration.unit) / SECONDS_PER_MINUTE)),
            rpe=self.rpe
            if self.rpe is not None
            else (None if self.effort is None else RPE_OF_EFFORT[self.effort]),
        )

    def answered(self, answer: ChoiceOption) -> Self:
        """A movement pick names every exercise typed as the question asked, or written as one
        of its other readings by the resumed run; a unit pick sets
        the unit of every load typed without one, also where the resumed run gave it one. Every
        other exercise stays as the message said. An option that is no reading changes
        nothing."""
        exercise = answer.params.get("exercise")
        movement = answer.params.get("movement")
        if exercise is not None and movement is not None:
            others = answer.params.get("others", "").split(_OTHERS_SEPARATOR)
            return self._named((exercise, *others), movement)
        if answer.id in get_args(LoadUnit.__value__) and "load" in answer.params:
            return self._in_unit(answer.id)
        return self

    def _named(self, asked_as: Sequence[str], movement: str) -> Self:
        asked = {_key(name) for name in asked_as if name}
        return self.model_copy(
            update={
                "activities": [
                    entry.model_copy(update={"name": movement})
                    if _key(entry.name) in asked
                    else entry
                    for entry in self.activities
                ]
            }
        )

    def _in_unit(self, unit: str) -> Self:
        return self.model_copy(
            update={
                "activities": [
                    entry.model_copy(update={"load": entry.load.model_copy(update={"unit": unit})})
                    if entry.load is not None and not _UNIT_TEXT.search(entry.load.original)
                    else entry
                    for entry in self.activities
                ]
            }
        )

    def to_payload(self) -> GymPayload:
        return GymPayload(
            activities=_merge_neighbours(
                _numbered_from_one([exercise.to_exercise() for exercise in self.activities])
            )
        )


def _key(name: str) -> str:
    return name.strip().casefold()


def _numbered_from_one(exercises: Sequence[Exercise]) -> list[Exercise]:
    """Each log numbers its circuits 1, 2, … in order (ADR-0032 #632 amendment), whatever
    numbers the model gave them."""
    numbers: dict[int, int] = {}
    return [
        exercise
        if exercise.circuit is None
        else exercise.model_copy(
            update={"circuit": numbers.setdefault(exercise.circuit, len(numbers) + 1)}
        )
        for exercise in exercises
    ]


def _merge_neighbours(exercises: Sequence[Exercise]) -> list[Exercise]:
    """The model lists one activity per scheme, so a pyramid ("10 @ 60, 8 @ 70, 6 @ 80") comes
    as three one-set entries; payload v2 holds it as one entry of three sets, and the athlete
    names it once (ADR-0032, ticket #410). Neighbours merge when they match in name (case
    folded), side, implements, RIR and measure, and the merge stays within `MAX_SETS`. An
    exercise in a circuit never merges: its sets are its rounds (ticket #633)."""
    merged: list[Exercise] = []
    for exercise in exercises:
        previous = merged[-1] if merged else None
        if previous is not None and _merges(previous, exercise):
            merged[-1] = previous.model_copy(update={"sets": [*previous.sets, *exercise.sets]})
        else:
            merged.append(exercise)
    return merged


def _phrase_key(phrase: str | None) -> str | None:
    return None if phrase is None else _key(phrase)


def _merges(first: Exercise, second: Exercise) -> bool:
    return (
        first.circuit is None
        and second.circuit is None
        and _key(first.name_as_typed) == _key(second.name_as_typed)
        and first.per_side == second.per_side
        and first.implements == second.implements
        and first.rir == second.rir
        and first.measure == second.measure
        and _phrase_key(first.machine_phrase) == _phrase_key(second.machine_phrase)
        and len(first.sets) + len(second.sets) <= MAX_SETS
    )


class GymQuestion(ExtractionQuestion):
    """`exercise` is the name as typed; `readings` are the movements it may mean, or, for a
    load typed without its unit (`load`, as typed), the units it may be in."""

    about: Literal["movement", "unit"]
    exercise: ExerciseName
    load: str | None = None
    readings: list[ExerciseName] = Field(min_length=2)

    # A tap matches the typed name whatever its case (`GymExtraction.answered`), and a
    # movement's label starts upper case on the card, so the model's casing says nothing.
    @field_validator("exercise")
    @classmethod
    def _exercise_in_lower_case(cls, exercise: str) -> str:
        return exercise.casefold()

    @field_validator("readings")
    @classmethod
    def _readings_in_lower_case(cls, readings: list[str]) -> list[str]:
        # A movement copied from the recent sessions keeps no unit ("overhead press (kg)").
        return [_RECENT_UNIT.sub("", reading).strip().casefold() for reading in readings]

    @model_validator(mode="after")
    def _distinct_readings_of_what_it_asks(self) -> Self:
        # Each reading is an option's ID, which the athlete's tap sends back (ADR-0015
        # invariant 4).
        if len({_key(reading) for reading in self.readings}) != len(self.readings):
            raise ValueError("each reading needs to be distinct")
        if self.about == "unit":
            if not set(self.readings) <= set(get_args(LoadUnit.__value__)):
                raise ValueError("a unit question reads only kg or lb")
            if self.load is None or not self.load.strip() or _UNIT_TEXT.search(self.load):
                raise ValueError("a unit question needs the load as typed, without a unit")
        return self

    def options(self) -> tuple[ChoiceOption, ...]:
        if self.about == "movement":
            return tuple(
                ChoiceOption(
                    id=movement,
                    copy_key=_MOVEMENT_COPY_KEY,
                    params={
                        "exercise": self.exercise,
                        "movement": movement,
                        "others": _OTHERS_SEPARATOR.join(
                            other for other in self.readings if other != movement
                        ),
                    },
                )
                for movement in self.readings
            )
        assert self.load is not None  # checked above
        return tuple(
            ChoiceOption(
                id=unit,
                copy_key=f"{_UNIT_COPY_KEY}{unit}",
                params={"exercise": self.exercise, "load": self.load.strip()},
            )
            for unit in self.readings
        )


def recent_exercises(payloads: Sequence[Mapping[str, JsonValue]]) -> tuple[str, ...]:
    """The exercises of the athlete's recent sessions, each once with the unit its load was in
    ("bench press (lb)"), from the most recent session first (ticket #206), as the gym's
    `ActivityStore` reads them from the rows (ticket #376)."""
    seen: dict[tuple[str, str | None], str] = {}
    for session in payloads:
        for exercise in RecentGymSession.model_validate(session).activities:
            unit = exercise.unit
            entry = exercise.name if unit is None else f"{exercise.name} ({unit})"
            seen.setdefault((_key(exercise.name), unit), entry)
    return tuple(seen.values())
