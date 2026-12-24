import logging
from uuid import UUID

from ai_trainer.application.ports.clock import ClockPort
from ai_trainer.application.ports.cycling_platform import (
    CyclingPlatformPort,
    PlatformReconnectError,
    PlatformUnavailableError,
)
from ai_trainer.application.ports.external_connections import ExternalConnectionsPort
from ai_trainer.domain.external_connections import (
    ExternalConnection,
    ExternalGrant,
    ExternalProvider,
)

logger = logging.getLogger(__name__)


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
    user_id: UUID,
    provider: ExternalProvider,
    *,
    connections: ExternalConnectionsPort,
    platform: CyclingPlatformPort,
) -> None:
    """Takes the grant back at the provider, best effort, then deletes our copy of the tokens
    whatever it answered. With no token we can read, there is only the row to delete."""
    connection = await connections.get(user_id, provider)
    if connection is not None:
        try:
            await platform.revoke(connection.access_token)
        except (PlatformReconnectError, PlatformUnavailableError) as exc:
            logger.warning("%s revoke failed: %s", provider.value, exc)
    await connections.delete(user_id, provider)
