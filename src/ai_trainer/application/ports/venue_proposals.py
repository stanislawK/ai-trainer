from datetime import datetime
from typing import Protocol
from uuid import UUID

from ai_trainer.domain.clarification import StoredClarification


class VenueProposalsPort(Protocol):
    """Confirms the gym an athlete said they arrived at (ADR-0015, ADR-0027, #1026)."""

    async def confirm(
        self, user_id: UUID, clarification_id: UUID, *, confirmed_at: datetime
    ) -> StoredClarification:
        """Answers the user's open `venue_proposal` question and, in the same transaction, creates
        its gym or reuses the athlete's own, which is never changed. The answered question's
        context names the gym. Raises `ClarificationNotFoundError`, `ClarificationResolvedError`
        or, for a matched gym that is no longer the athlete's, `VenueNotFoundError`; nothing is
        written then."""
        ...
