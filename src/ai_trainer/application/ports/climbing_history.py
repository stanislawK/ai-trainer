from collections.abc import Sequence
from typing import Protocol
from uuid import UUID

from ai_trainer.domain.history import StoredClimbingSession


class ClimbingSessionReaderPort(Protocol):
    """Reads an athlete's saved climbing sessions for History (PRD 0015 B4, F3, ticket #977),
    scoped to one `user_id` from the authenticated session; another user's session is never
    returned."""

    async def list_sessions(self, user_id: UUID) -> Sequence[StoredClimbingSession]:
        """Every climbing session of the user, in no set order. One whose payload no longer reads
        is returned with no climbs and `unreadable=True`."""
        ...

    async def get_session(self, user_id: UUID, session_id: UUID) -> StoredClimbingSession | None:
        """One climbing session of the user, or `None` for an unknown one, another user's or one
        of another sport. It has no climbs and `unreadable=True` when its payload no longer
        reads."""
        ...
