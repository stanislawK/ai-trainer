from collections.abc import Sequence
from datetime import datetime
from typing import Protocol
from uuid import UUID

from ai_trainer.domain.field_export import StoredDecision
from ai_trainer.domain.routing_decisions import RoutingDecision


class RoutingDecisionRepositoryPort(Protocol):
    """The routing decisions of allow-listed accounts (ADR-0039)."""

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

    async def list_for_messages(
        self,
        user_id: UUID,
        message_ids: Sequence[UUID],
        *,
        active_since: datetime,
        limit: int,
    ) -> Sequence[StoredDecision]:
        """The user's own decisions about `message_ids`, in conversations whose last message is
        at or after `active_since`: the newest message first, each one's latest step first, at
        most `limit`. A call of a tool that is no longer registered is left out. The caller
        checks that the user is still listed."""
        ...
