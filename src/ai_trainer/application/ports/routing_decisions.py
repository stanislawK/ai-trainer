from collections.abc import Sequence
from typing import Protocol
from uuid import UUID

from ai_trainer.domain.routing_decisions import RoutingDecision


class RoutingDecisionRepositoryPort(Protocol):
    """The routing decisions of allow-listed accounts (ADR-0039). Write-only: reads come with
    their own retention filter (#813)."""

    async def sync_accounts(self, user_ids: Sequence[UUID]) -> None:
        """Makes `user_ids` the accounts that may have decisions: any other account goes with
        its decisions, and an ID that is no user's is ignored."""
        ...

    async def append(
        self,
        user_id: UUID,
        conversation_id: UUID,
        message_id: UUID,
        decisions: Sequence[RoutingDecision],
    ) -> None:
        """Adds one attempt's decisions after the message's earlier ones, all or none. Raises
        when the user is not a listed account; writes nothing when the message is not the
        user's own in that conversation, or is gone."""
        ...
