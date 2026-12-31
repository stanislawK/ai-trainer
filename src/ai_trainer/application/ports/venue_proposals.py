from datetime import datetime
from typing import Protocol
from uuid import UUID

from ai_trainer.domain.clarification import CONFIRM_OPTION, Clarification, StoredClarification


class VenueProposalsPort(Protocol):
    """Confirms the gym an athlete said they arrived at (ADR-0015, ADR-0027, #1026)."""

    async def confirm(
        self,
        user_id: UUID,
        clarification_id: UUID,
        *,
        confirmed_at: datetime,
        option_id: str = CONFIRM_OPTION,
        gym_name: str | None = None,
    ) -> StoredClarification:
        """Answers the user's open `venue_proposal` question with the tapped option and, in the
        same transaction, creates its gym or reuses the athlete's own, which is never changed.
        `gym_name`, already valid, replaces the proposed name (#1028). The answered question's
        context names the gym. Raises `ClarificationNotFoundError`, `ClarificationResolvedError`,
        `UnknownOptionError` for an option the question no longer offers or, for a gym that is no
        longer the athlete's, `VenueNotFoundError`; nothing is written then."""
        ...

    async def keep_open(
        self, user_id: UUID, clarification_id: UUID, question: Clarification
    ) -> StoredClarification:
        """The user's open `venue_proposal` question, now asking `question` instead (#1028).
        Raises `ClarificationNotFoundError` or `ClarificationResolvedError`."""
        ...
