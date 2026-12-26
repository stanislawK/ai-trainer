"""Port for copying a past saved session into a new pre-settled draft (ADR-0006, ADR-0032,
ticket #953). Core reply orchestration looks up a sport's copier by `sport_id` without branching
on sport names."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Protocol
from uuid import UUID

from pydantic import JsonValue

from ai_trainer.domain.sports.base import DateSource
from ai_trainer.domain.training import SessionDraft


@dataclass(frozen=True, slots=True)
class CopyableSession:
    """One saved session that can be copied into a new draft: its identity, local date, start
    time, pure-data summary values for disambiguation, and payload."""

    session_id: UUID
    occurred_on: date
    first_logged_at: datetime
    summary: str
    payload: dict[str, JsonValue]
    payload_version: int
    extra_count: int = 0
    duration_min: int | None = None
    rpe: int | None = None
    exercise_names: tuple[str, ...] = ()


class PastSessionCopierPort(Protocol):
    """Sport-specific reader and draft builder for copying a past saved session (#953)."""

    async def list_on_date(self, user_id: UUID, *, source_date: date) -> Sequence[CopyableSession]:
        """Every copyable saved session of `user_id` on `source_date`."""
        ...

    async def get_session(self, user_id: UUID, session_id: UUID) -> CopyableSession | None:
        """One copyable saved session of `user_id`, or `None` if unknown or another user's."""
        ...

    def build_draft(
        self,
        session: CopyableSession,
        *,
        target_date: date,
        date_source: DateSource,
        timezone: str,
    ) -> tuple[SessionDraft, int]:
        """Builds `(SessionDraft, payload_version)` targeting `target_date` with
        `copied_from=session.occurred_on`."""
        ...
