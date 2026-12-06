from collections.abc import Mapping
from datetime import date
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict

# `exercises.name` and `exercise_aliases.alias` hold at most this much, so a longer typed name
# stays typed-only (ticket #397).
MAX_EXERCISE_NAME = 200


class ExerciseMeasure(StrEnum):
    """What one set of an exercise is measured in (ADR-0032)."""

    LOAD_REPS = "load_reps"
    REPS = "reps"
    TIME = "time"
    DISTANCE = "distance"
    # A set with both a distance and a time, whose pace code works out (ADR-0032, #626).
    DISTANCE_TIME = "distance_time"
    BAND_REPS = "band_reps"


class ExerciseCategory(StrEnum):
    """What kind of exercise a row is (ADR-0031), set in code, never by a model."""

    STRENGTH = "strength"
    CARDIO = "cardio"
    STRETCHING = "stretching"
    MOBILITY = "mobility"
    CLASS = "class"


class ExerciseText(BaseModel):
    """An imported description of an exercise in one language (ADR-0031, G5)."""

    model_config = ConfigDict(frozen=True)

    lang: str
    instructions: str
    steps: tuple[str, ...]


class CatalogueExercise(BaseModel):
    """A shared catalogue row as imported, keyed by `(source, source_ref)` (ADR-0031). It holds
    no user data."""

    model_config = ConfigDict(frozen=True)

    sport_id: str
    source: str
    source_ref: str
    name: str
    equipment: str
    body_part: str
    target: str
    secondary_muscles: tuple[str, ...]
    default_measure: ExerciseMeasure
    category: ExerciseCategory
    attribution: str
    texts: tuple[ExerciseText, ...]


class ImportedCatalogue(BaseModel):
    """Everything one import writes, validated before any of it reaches the database."""

    model_config = ConfigDict(frozen=True)

    exercises: tuple[CatalogueExercise, ...]
    skipped: int


class CatalogueWrite(BaseModel):
    """What an upsert did. A row that already matched is left unwritten and counts as unchanged."""

    model_config = ConfigDict(frozen=True)

    inserted: int
    updated: int
    unchanged: int
    texts_written: int


class CatalogueImportReport(BaseModel):
    """What one import found and wrote."""

    model_config = ConfigDict(frozen=True)

    total: int
    skipped: int
    write: CatalogueWrite
    # How many of the catalogue's knowledge sources it queued for the ingest worker (#427).
    catalogue_queued: int = 0


class Exercise(BaseModel):
    """An exercise as an athlete sees it: a catalogue row, or their own when `owner_user_id` is
    set (ADR-0031 invariant 3)."""

    model_config = ConfigDict(frozen=True)

    id: UUID
    sport_id: str
    owner_user_id: UUID | None
    name: str
    default_measure: ExerciseMeasure


class ExerciseCandidate(BaseModel):
    """A shortlisted exercise for a typed name (ADR-0031): what a choice card tells it apart by.
    `how` is how it's done, the whole English text from `exercise_texts` on one line and never
    from a model (invariant 6, F23); the card clamps it and its More shows the rest (#581)."""

    model_config = ConfigDict(frozen=True)

    id: UUID
    name: str
    equipment: str | None = None
    target: str | None = None
    how: str | None = None
    # How well the typed name fits this exercise's names, from the trigram shortlist (#508);
    # `None` where no name was scored. Neither Jev nor the card reads it.
    name_score: float | None = None


class ExercisePick(BaseModel):
    """What Jev made of a shortlist (ADR-0031, #579): `chosen`, the candidate when the pick is
    confident, and `scores`, its probability for each candidate it scored, by catalogue ID, which
    orders the card when nothing was chosen. Empty when no call was made or it failed."""

    model_config = ConfigDict(frozen=True)

    chosen: ExerciseCandidate | None = None
    scores: Mapping[UUID, float] = {}


class ExerciseLabel(BaseModel):
    """How a draft's card names a settled entry (F23, ticket #402): the exercise's `name`, then
    either `usual`, the athlete's own alias a near match came from, or `wrote`, the name as typed
    when it reads differently from `name`."""

    model_config = ConfigDict(frozen=True)

    name: str
    usual: str | None = None
    wrote: str | None = None


class ExerciseNameError(Exception):
    """A typed exercise name is blank or too long to store as an alias (ticket #402)."""


class ExerciseAlias(BaseModel):
    """A name an athlete confirmed for an exercise (ADR-0031 invariant 1)."""

    model_config = ConfigDict(frozen=True)

    exercise_id: UUID
    alias: str
    alias_norm: str


class ExerciseDatasetError(Exception):
    """The pinned dataset could not be downloaded, or isn't the shape we import."""


class ExerciseCatalogueError(Exception):
    """The committed catalogue files are invalid, or don't fit the pinned dataset."""


class ExerciseDetail(BaseModel):
    """An exercise as a lookup shows it (ADR-0031, ADR-0010): what tells it apart from its
    neighbours and a short description from its imported text, `None` when it has none."""

    model_config = ConfigDict(frozen=True)

    id: UUID
    name: str
    equipment: str | None = None
    target: str | None = None
    category: ExerciseCategory | None = None
    description: str | None = None


class LoggedName(BaseModel):
    """An exercise the athlete has logged, as a lookup shows it (B40): the exercise's `name` and
    ID, or for typed-only entries the name as typed and no ID (ADR-0031)."""

    model_config = ConfigDict(frozen=True)

    exercise_id: UUID | None
    name: str
    entries: int


class LoggedSet(BaseModel):
    """One set of a past entry as stored (ADR-0032): a measure the athlete didn't give is `None`,
    never estimated. `load_original` keeps the load as typed."""

    model_config = ConfigDict(frozen=True)

    set_no: int
    reps: int | None = None
    load_kg: float | None = None
    load_original: str | None = None
    duration_s: int | None = None
    distance_m: float | None = None
    band_label: str | None = None
    incline_pct: float | None = None
    machine_level: int | None = None
    watts: int | None = None


class ExerciseEntry(BaseModel):
    """One time the athlete did an exercise: its day, how they wrote it and its sets."""

    model_config = ConfigDict(frozen=True)

    session_id: UUID
    occurred_on: date
    name_as_typed: str
    measure: ExerciseMeasure
    per_side: bool
    implements: int | None = None
    rir: int | None = None
    sets: tuple[LoggedSet, ...]
    # The athlete's machine it was done on and its label, for the progress filter (ADR-0037, #682).
    machine_id: UUID | None = None
    machine_label: str | None = None
