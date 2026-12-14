from collections.abc import Collection, Sequence
from datetime import datetime
from typing import Protocol
from uuid import UUID

from ai_trainer.domain.exercises import ExerciseEntry
from ai_trainer.domain.sports.gym.machines import (
    ExerciseMachineCount,
    MachineCandidate,
    MachineExercise,
)


class MachineRepositoryPort(Protocol):
    """User-scoped reads over `athlete_machines` and their logged exercises (ADR-0037 step 0 & 1).
    Writes happen only on draft confirm through the gym `ActivityStore` (invariant 6)."""

    async def shortlist(
        self, user_id: UUID, query: str, *, threshold: float, limit: int
    ) -> Sequence[MachineCandidate]:
        """At most `limit` of `user_id`'s saved machines whose `match_text` trigram similarity
        with `query` is at or above `threshold`, best match first."""
        ...

    async def get(self, user_id: UUID, machine_id: UUID) -> MachineCandidate | None:
        """One saved machine of `user_id`, or `None` if missing or another athlete's."""
        ...

    async def label_set(self, user_id: UUID) -> frozenset[str]:
        """Lowercase labels of all `user_id`'s saved machines, for suffixing clashing prefilled
        labels (ADR-0037)."""
        ...

    async def exercises_on_machine(
        self, user_id: UUID, machine_id: UUID
    ) -> Sequence[MachineExercise]:
        """Distinct linked exercises `user_id` has logged on `machine_id`, most-logged and most
        recent first."""
        ...

    async def rename(
        self, user_id: UUID, machine_id: UUID, label: str, *, updated_at: datetime
    ) -> MachineCandidate:
        """Renames `user_id`'s saved machine `machine_id` to `label` (`updated_at`), raising
        `UnknownMachineError` if missing or `DuplicateMachineLabelError` on label clash."""
        ...


class MachineContextPort(Protocol):
    """User-scoped machine history reads for filling a gym draft's machine context (B49, B50,
    ADR-0037, #685). Never writes."""

    async def last_entry_on_machine(
        self, user_id: UUID, *, machine_id: UUID, exercise_id: UUID
    ) -> ExerciseEntry | None:
        """Latest entry `user_id` logged for `exercise_id` on `machine_id`, or `None`."""
        ...

    async def exercise_machine_counts(
        self, user_id: UUID, exercise_ids: Collection[UUID]
    ) -> Sequence[ExerciseMachineCount]:
        """Entry counts per `(exercise_id, athlete_machine_id)` for `user_id` across the given
        exercises, including entries with `athlete_machine_id IS NULL`."""
        ...
