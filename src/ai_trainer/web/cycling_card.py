"""What the cycling sync card in Settings shows (PRD 0015 F26, #856). The words are the
template's (`partials/settings/cycling_sync.html`)."""

from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from ai_trainer.application.ports.external_connections import ExternalConnectionsPort
from ai_trainer.domain.external_connections import ExternalProvider

CYCLING_CARD_TEMPLATE = "partials/settings/cycling_sync.html"


@dataclass(frozen=True, slots=True)
class CyclingCard:
    """`athlete_id` is None while nothing is connected. The card never holds the connection
    itself, so no token can reach a template (ADR-0040 invariant 2)."""

    athlete_id: str | None
    # How many days a sync reads, today included.
    sync_window_days: int
    # The `?intervals=` flag the connect flow came back with; the template ignores any other.
    outcome: str | None = None
    # New rides of a sync that just ran, None when none did.
    imported: int | None = None
    error: Literal["connect", "reconnect", "retry"] | None = None


async def connected_athlete_id(
    user_id: UUID, *, connections: ExternalConnectionsPort
) -> str | None:
    connection = await connections.get(user_id, ExternalProvider.INTERVALS_ICU)
    return None if connection is None else connection.external_athlete_id
