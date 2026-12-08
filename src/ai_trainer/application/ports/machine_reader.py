from typing import Protocol
from uuid import UUID

from ai_trainer.application.ports.llm_gateway import ImageInput
from ai_trainer.domain.sports.gym.machines import MachineReadFailed, MachineReading


class MachineReaderPort(Protocol):
    """Reads a gym machine photo into a structured reading (B48, ADR-0037)."""

    async def read(self, *, user_id: UUID, image: ImageInput) -> MachineReading | MachineReadFailed:
        """Reads `image` once and returns `MachineReading` or `MachineReadFailed`."""
        ...
