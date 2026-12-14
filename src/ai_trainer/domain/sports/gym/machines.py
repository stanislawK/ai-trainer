"""The athlete's machines (B49, ADR-0037): one per athlete across gyms, written only when the
athlete confirms a draft, through the gym's `ActivityStore` (invariant 6)."""

from collections.abc import Collection, Mapping
from datetime import datetime
from enum import StrEnum
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ai_trainer.domain.exercises import ExerciseMeasure
from ai_trainer.domain.sports.gym.payload import MAX_MACHINE_DESCRIPTION, Measure


class UnknownMachineError(Exception):
    """A draft names a `machine_id` the athlete doesn't have: another athlete's, or one deleted
    since the draft was made (ticket #676). The confirm writes nothing."""

    def __init__(self, machine_id: UUID) -> None:
        super().__init__(f"no machine {machine_id} for this athlete")
        self.machine_id = machine_id


class DuplicateMachineLabelError(Exception):
    """The athlete already has another machine with that label (case-insensitive, ADR-0037)."""


MAX_MACHINE_LABEL = 100
type MachineLabelIssue = Literal["blank", "duplicate", "too_long"]


class MachineLabelError(Exception):
    """Edited machine labels on a draft confirm were blank, too long or duplicated (#687)."""

    def __init__(self, errors: Mapping[int, MachineLabelIssue]) -> None:
        super().__init__("invalid machine label")
        self.errors: dict[int, MachineLabelIssue] = dict(errors)


def suffixed(label: str, taken: Collection[str]) -> str:
    """The first of `label`, `label 2`, `label 3`, … whose lowercase isn't in `taken`, as the
    label key `(user_id, lower(label))` compares them (ADR-0037)."""
    candidate, n = label, 1
    while candidate.lower() in taken:
        n += 1
        candidate = f"{label} {n}"
    return candidate


class MachineDescription(BaseModel):
    """A machine in words, read from a photo (#680) or typed (#684): what the `machine_pick`
    decision reads. Never an image (ADR-0037 invariant 5)."""

    model_config = ConfigDict(frozen=True)

    kind: str
    brand: str | None
    model: str | None
    description: str | None

    @property
    def has_printed_identity(self) -> bool:
        """Whether a brand or a model was printed on it. Without one a pick is never confident
        (ADR-0037 invariant 5)."""
        return any(part and part.strip() for part in (self.brand, self.model))


class MachineCandidate(BaseModel):
    """One of the athlete's saved machines that may be the one in a reading (ADR-0037 step 0)."""

    model_config = ConfigDict(frozen=True)

    id: UUID
    label: str
    kind: str
    brand: str | None
    model: str | None
    last_used_at: datetime | None = None


class MachineExercise(BaseModel):
    """An exercise the athlete has logged on a saved machine (ADR-0037 step 1)."""

    model_config = ConfigDict(frozen=True)

    id: UUID
    name: str
    default_measure: ExerciseMeasure
    equipment: str | None = None
    target: str | None = None
    how: str | None = None


class ExerciseMachineCount(BaseModel):
    """Entry count per `(exercise_id, machine_id)` for an athlete, including unlinked entries
    (`machine_id=None`) so the share denominator counts every entry of the exercise (B49, #685)."""

    model_config = ConfigDict(frozen=True)

    exercise_id: UUID
    machine_id: UUID | None
    entries: int = Field(ge=1)


_MACHINE_EQUIPMENT_RULES: tuple[tuple[tuple[str, ...], frozenset[str]], ...] = (
    (("smith",), frozenset({"smith machine"})),
    (("cable", "pulley", "functional trainer", "crossover"), frozenset({"cable"})),
    (("pulldown", "pushdown"), frozenset({"cable", "leverage machine"})),
    (("assisted",), frozenset({"assisted", "leverage machine"})),
    (("leg press", "hack squat", "sled"), frozenset({"sled machine", "leverage machine"})),
    (("ergometer", "arm bike"), frozenset({"upper body ergometer"})),
    (("bike", "cycle", "spin"), frozenset({"stationary bike"})),
    (("elliptical", "cross trainer"), frozenset({"elliptical machine"})),
    (("stair", "stepmill", "stepper"), frozenset({"stepmill machine"})),
    (("ski",), frozenset({"skierg machine"})),
    (("treadmill", "stretch", "rower", "rowing"), frozenset()),
)
_GENERAL_MACHINE_EQUIPMENT = frozenset(
    {"leverage machine", "sled machine", "cable", "smith machine", "assisted"}
)
_TIMED_MACHINE_KEYWORDS = (
    "bike",
    "cycle",
    "spin",
    "elliptical",
    "cross trainer",
    "stair",
    "stepmill",
    "stepper",
    "ski",
    "ergometer",
    "arm bike",
    "treadmill",
    "stretch",
    "rower",
    "rowing",
)


def machine_query(reading: MachineDescription) -> str:
    """The text compared against `athlete_machines.match_text` by trigram (ADR-0037 step 0)."""
    return " ".join(
        part.strip()
        for part in (reading.kind, reading.brand, reading.model)
        if part and part.strip()
    )


def default_machine_label(reading: MachineDescription) -> str:
    """A prefilled label for a new machine from its reading (ADR-0037): `<brand> [model] <kind>`
    when printed, else `<Kind>`."""
    kind = reading.kind.strip()
    parts = [part.strip() for part in (reading.brand, reading.model) if part and part.strip()]
    if parts:
        return " ".join((*parts, kind))
    return f"{kind[:1].upper()}{kind[1:]}"


def equipment_for_machine(kind: str) -> frozenset[str]:
    """The `exercises-dataset` equipment tags for a machine `kind` (ADR-0037 step 1). Empty means
    do not narrow (e.g. treadmill, rower, or stretch trainer)."""
    norm = " ".join(kind.lower().split())
    for keywords, equipment in _MACHINE_EQUIPMENT_RULES:
        if any(keyword in norm for keyword in keywords):
            return equipment
    return _GENERAL_MACHINE_EQUIPMENT


def default_measure_for_machine(kind: str) -> Measure:
    """Default exercise measure when a machine photo arrives with no sets (B47, ADR-0037)."""
    norm = " ".join(kind.lower().split())
    if any(keyword in norm for keyword in _TIMED_MACHINE_KEYWORDS):
        return "time"
    return "load_reps"


class MachinePickOutcome(StrEnum):
    MACHINE = "machine"
    NEW = "new"
    # Unsure, failed, or no printed brand or model: the choice card asks (ADR-0015).
    ASK = "ask"


class MachinePick(BaseModel):
    """What the pick made of a reading: one saved `machine`, a new machine, or ask."""

    model_config = ConfigDict(frozen=True)

    outcome: MachinePickOutcome
    machine: MachineCandidate | None = None

    @model_validator(mode="after")
    def _machine_only_when_one(self) -> Self:
        if (self.outcome is MachinePickOutcome.MACHINE) != (self.machine is not None):
            raise ValueError("a machine is named exactly when the outcome is a machine")
        return self


class MachineReadDeps(BaseModel):
    """`gym.machine_read` template variables: none (ADR-0037 invariant 1 & 4 — reads only the
    photo, with no athlete identity or dynamic text)."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class MachineReading(BaseModel):
    """Structured output of `gym.machine_read` (B48, ADR-0037 invariant 4): names the machine and
    up to three likely exercises, never people, settings or loads."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    is_machine: bool
    kind: str | None = None
    brand: str | None = None
    model: str | None = None
    description: str | None = Field(default=None, max_length=MAX_MACHINE_DESCRIPTION)
    likely_exercises: list[str] = Field(default_factory=list, max_length=3)

    @field_validator("kind", "brand", "model", "description", mode="before")
    @classmethod
    def _blank_to_none(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip() or None
        return value

    @field_validator("likely_exercises", mode="before")
    @classmethod
    def _clean_exercises(cls, value: object) -> object:
        if not isinstance(value, list):
            return value
        return [
            item.strip() if isinstance(item, str) else item
            for item in value
            if not isinstance(item, str) or item.strip()
        ]

    @model_validator(mode="after")
    def _consistent_with_is_machine(self) -> Self:
        if not self.is_machine:
            for attr, empty in (
                ("kind", None),
                ("brand", None),
                ("model", None),
                ("description", None),
                ("likely_exercises", []),
            ):
                object.__setattr__(self, attr, empty)
            return self
        if self.kind is None:
            raise ValueError("kind is required when is_machine is true")
        return self

    def to_description(self) -> MachineDescription | None:
        """The machine as text for `machine_pick`, or `None` when not a machine."""
        if not self.is_machine or self.kind is None:
            return None
        return MachineDescription(
            kind=self.kind,
            brand=self.brand,
            model=self.model,
            description=self.description,
        )


class MachineReadFailed(BaseModel):
    """A failed machine photo read (ADR-0037)."""

    model_config = ConfigDict(frozen=True)

    reason: Literal["timeout", "rate_limited", "error"]
