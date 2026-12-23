from collections.abc import Sequence
from datetime import datetime
from typing import Protocol
from uuid import UUID

from ai_trainer.domain.admin_api_reads import AdminApiRead, NewAdminApiRead


class AdminApiReadsRepositoryPort(Protocol):
    """Persists audit rows for admin token GET reads (ADR-0038, #801).

    `list_for_user` is scoped by `user_id`; `purge_before` is the scheduled retention sweep across
    users, matching `ConversationRepositoryPort.purge_before`.
    """

    async def record(self, read: NewAdminApiRead) -> None: ...

    async def list_for_user(self, user_id: UUID) -> Sequence[AdminApiRead]:
        """Newest first."""
        ...

    async def purge_before(self, cutoff: datetime) -> int:
        """Hard-deletes rows with `created_at < cutoff` across users and returns how many went."""
        ...
