from collections.abc import Sequence
from typing import Protocol
from uuid import UUID

from ai_trainer.domain.sports.gym.machines import MachineCandidate, MachineDescription, MachinePick


class MachinePickerPort(Protocol):
    """Which of the athlete's similar machines a reading is, or a new one (B48, ADR-0037 step 0),
    for the draft the athlete still confirms. It never raises."""

    decision_id: str
    decision_version: int

    async def pick(
        self, user_id: UUID, reading: MachineDescription, candidates: Sequence[MachineCandidate]
    ) -> MachinePick:
        """`MACHINE` with the candidate, or `NEW`, only when the pick is confident and the
        reading has a printed brand or model. `ASK` otherwise: a pick below the threshold, a
        kind-only reading, a timeout, an error, and no candidates, which makes no call."""
        ...
