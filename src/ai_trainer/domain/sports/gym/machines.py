"""The athlete's machines (B49, ADR-0037): one per athlete across gyms, written only when the
athlete confirms a draft, through the gym's `ActivityStore` (invariant 6)."""

from enum import StrEnum
from typing import Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, model_validator


class UnknownMachineError(Exception):
    """A draft names a `machine_id` the athlete doesn't have: another athlete's, or one deleted
    since the draft was made (ticket #676). The confirm writes nothing."""

    def __init__(self, machine_id: UUID) -> None:
        super().__init__(f"no machine {machine_id} for this athlete")
        self.machine_id = machine_id


def suffixed(label: str, taken: set[str]) -> str:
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
