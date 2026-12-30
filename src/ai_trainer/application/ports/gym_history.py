from collections.abc import Mapping, Sequence
from datetime import date, datetime
from typing import Protocol
from uuid import UUID

from pydantic import JsonValue

from ai_trainer.domain.history import SessionLength, StoredGymSession


class GymSessionReaderPort(Protocol):
    """Reads an athlete's saved gym sessions from the gym's own tables (ADR-0032). Every method
    is scoped to one `user_id` from the authenticated session; another user's session is never
    returned."""

    async def list_sessions(self, user_id: UUID) -> Sequence[StoredGymSession]:
        """Every gym session of the user, in no set order."""
        ...

    async def get_session(self, user_id: UUID, session_id: UUID) -> StoredGymSession | None:
        """One gym session of the user, or `None` for an unknown one or another user's."""
        ...


class GymSessionRangeReaderPort(Protocol):
    """Reads an athlete's saved gym sessions within an inclusive local date range (ADR-0032)."""

    async def list_sessions_in_range(
        self, user_id: UUID, *, start_date: date, end_date: date
    ) -> Sequence[StoredGymSession]:
        """Every gym session of the user with `start_date <= occurred_on <= end_date`."""
        ...


class SessionEditorPort(Protocol):
    """Writes the athlete's edit of a saved session (B4, ADR-0022 invariant 3, ticket #516):
    only the athlete's own edit calls it, with `user_id` from the authenticated session."""

    async def replace_activities(
        self,
        user_id: UUID,
        session_id: UUID,
        *,
        sport_id: str,
        payload: Mapping[str, JsonValue],
        expected_updated_at: datetime,
        length: SessionLength | None = None,
        payload_version: int | None = None,
    ) -> None:
        """In one transaction, replaces the session's activities with `payload` through its sport's
        activity store, sets its `duration_min` when a `length` is given (ticket #933) and its
        `payload_version` when one is given (ticket #978; left as it is otherwise), and bumps
        `updated_at`. Raises `SessionNotFoundError` for an unknown session, another user's, or one
        of another sport, and `SessionChangedError` when the locked row's `updated_at` is not
        `expected_updated_at` (the session changed since the form was rendered) or it no longer
        holds the activities the edit was made on."""
        ...


class SessionDeleterPort(Protocol):
    """Deletes a saved session for good (B4, ADR-0022's hard delete, ticket #518): only the
    athlete's own confirm in History calls it, with `user_id` from the authenticated session."""

    async def delete(self, user_id: UUID, session_id: UUID) -> None:
        """Deletes the session with its sources and its sport's rows; the drafts that made it
        keep their row with no session, marked with when it was deleted (#931), and the athlete's
        aliases, custom exercises and bands stay. Raises `SessionNotFoundError` for an unknown
        session, another user's, or one already deleted, and then deletes and marks nothing."""
        ...
