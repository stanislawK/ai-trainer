from collections.abc import Sequence
from typing import Protocol
from uuid import UUID

from ai_trainer.domain.sports.gym.machines import MachineCandidate, MachineExercise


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
