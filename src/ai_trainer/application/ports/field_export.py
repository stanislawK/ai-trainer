"""Port for the self-chat export's reads (ADR-0038, #805, #806)."""

from collections.abc import Sequence
from datetime import datetime
from typing import Protocol
from uuid import UUID

from ai_trainer.domain.field_export import StoredFieldDraft, StoredTurn


class FieldChatRepositoryPort(Protocol):
    async def list_turns(
        self,
        user_id: UUID,
        *,
        active_since: datetime,
        conversation_limit: int,
        turn_limit: int,
    ) -> Sequence[StoredTurn]:
        """Every turn of the user's own conversations whose last message is at or after
        `active_since`: at most `conversation_limit` conversations, latest activity first, and
        `turn_limit` turns in all. A conversation's turns are adjacent and newest first, so the
        limit cuts the oldest turns of the last conversation."""
        ...

    async def list_drafts(
        self, user_id: UUID, message_ids: Sequence[UUID], *, limit: int
    ) -> Sequence[StoredFieldDraft]:
        """The user's own drafts extracted from the turns `message_ids`, newest first, at most
        `limit`. A draft is `edited` when one of the user's own `draft_edited` events names it."""
        ...
