from typing import Protocol
from uuid import UUID

from ai_trainer.domain.external_connections import ExternalConnection, ExternalProvider


class ExternalConnectionsPort(Protocol):
    """An athlete's connected accounts (ADR-0040), at most one per provider. Tokens are encrypted
    at rest behind this port."""

    async def save(self, connection: ExternalConnection) -> None:
        """Stores the connection, replacing the user's earlier one with that provider but keeping
        its `created_at`."""
        ...

    async def get(self, user_id: UUID, provider: ExternalProvider) -> ExternalConnection | None:
        """The user's own connection. None when there is none, or when its tokens can no longer
        be decrypted: the athlete has to connect again either way."""
        ...

    async def delete(self, user_id: UUID, provider: ExternalProvider) -> None:
        """Does nothing when the user has no such connection."""
        ...
