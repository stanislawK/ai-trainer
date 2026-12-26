from collections.abc import Sequence
from datetime import date
from typing import Protocol
from uuid import UUID

from ai_trainer.domain.history import StoredRideSession


class RideSessionReaderPort(Protocol):
    """Reads an athlete's saved cycling sessions for History (PRD 0015 B4, F3, tickets #932 and
    #933), scoped to one `user_id` from the authenticated session; another user's session is never
    returned."""

    async def list_sessions(self, user_id: UUID) -> Sequence[StoredRideSession]:
        """Every cycling session of the user, in no set order. One whose payload no longer reads
        is returned with no rides."""
        ...

    async def get_session(self, user_id: UUID, session_id: UUID) -> StoredRideSession | None:
        """One cycling session of the user, or `None` for an unknown one, another user's or one
        of another sport. It has no rides when its payload no longer reads."""
        ...


class RideSessionRangeReaderPort(Protocol):
    """Reads an athlete's saved cycling sessions within an inclusive local date range
    (ADR-0032, PRD 0015 F12, ticket #943)."""

    async def list_sessions_in_range(
        self, user_id: UUID, *, start_date: date, end_date: date
    ) -> Sequence[StoredRideSession]:
        """Every cycling session of the user with `start_date <= occurred_on <= end_date`."""
        ...
