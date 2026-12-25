from collections.abc import Sequence
from typing import Protocol
from uuid import UUID

from ai_trainer.domain.history import StoredRideSession


class RideSessionReaderPort(Protocol):
    """Reads an athlete's saved cycling sessions for History (PRD 0015 B4, F3, ticket #932),
    scoped to one `user_id` from the authenticated session; another user's session is never
    returned."""

    async def list_sessions(self, user_id: UUID) -> Sequence[StoredRideSession]:
        """Every cycling session of the user, in no set order. One whose payload no longer reads
        is returned with no rides."""
        ...
