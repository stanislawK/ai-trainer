from uuid import UUID

from ai_trainer.application.ports.clock import ClockPort
from ai_trainer.application.ports.external_connections import ExternalConnectionsPort
from ai_trainer.domain.external_connections import (
    ExternalConnection,
    ExternalGrant,
    ExternalProvider,
)


async def connect_external_account(
    user_id: UUID,
    grant: ExternalGrant,
    *,
    connections: ExternalConnectionsPort,
    clock: ClockPort,
) -> None:
    """Stores what the athlete just granted, in place of any earlier connection (ADR-0040)."""
    now = clock.now()
    await connections.save(
        ExternalConnection(
            user_id=user_id,
            provider=grant.provider,
            external_athlete_id=grant.external_athlete_id,
            access_token=grant.access_token,
            refresh_token=grant.refresh_token,
            scopes=grant.scopes,
            expires_at=None if grant.expires_in is None else now + grant.expires_in,
            created_at=now,
            updated_at=now,
        )
    )


async def disconnect_external_account(
    user_id: UUID, provider: ExternalProvider, *, connections: ExternalConnectionsPort
) -> None:
    """Deletes our copy of the tokens. The provider still lists the app until the athlete removes
    it there: the remote call belongs to `CyclingPlatformPort` (ADR-0040 amendment, #855)."""
    await connections.delete(user_id, provider)
