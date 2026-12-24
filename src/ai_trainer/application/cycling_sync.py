"""Importing an athlete's completed rides as drafts they confirm (B52, ADR-0040)."""

from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from ai_trainer.application.ports.clock import ClockPort
from ai_trainer.application.ports.conversation import FixedReply
from ai_trainer.application.ports.cycling_platform import (
    CyclingPlatformPort,
    RideImport,
    RideImports,
    RideImportsPort,
)
from ai_trainer.application.ports.external_connections import ExternalConnectionsPort
from ai_trainer.domain.external_connections import ExternalProvider
from ai_trainer.domain.sports.cycling.imports import CYCLING_SPORT_ID, ride_to_draft
from ai_trainer.domain.sports.cycling.payload import CYCLING_PAYLOAD_VERSION
from ai_trainer.domain.training import RIDES_IMPORTED_LOG

# How far back a sync reads, in the athlete's local days, today included.
RECENT_DAYS = 14


class NotConnectedError(Exception):
    """The athlete has no usable connection to the platform."""


@dataclass(frozen=True, slots=True)
class SyncResult:
    """What became of every activity the platform listed; the three add up to all of them."""

    imported: int
    already_imported: int
    skipped: int


class SyncCyclingRides:
    """Reads the recent rides with the athlete's own token and stores the new ones as pending
    drafts. The platform has answered in full before anything is written."""

    def __init__(
        self,
        *,
        platform: CyclingPlatformPort,
        connections: ExternalConnectionsPort,
        imports: RideImportsPort,
        clock: ClockPort,
        reply: FixedReply,
        retention_days: int,
    ) -> None:
        self._platform = platform
        self._connections = connections
        self._imports = imports
        self._clock = clock
        self._reply = reply
        # No further back than a conversation lives (ADR-0021): a discarded ride has left the
        # window before the draft that remembers the discard is purged (ADR-0040 amendment).
        self._recent_days = min(RECENT_DAYS, retention_days)

    async def __call__(self, user_id: UUID, *, timezone: str) -> SyncResult:
        """Raises `NotConnectedError`, `PlatformReconnectError` or `PlatformUnavailableError`,
        with nothing written."""
        provider = ExternalProvider.INTERVALS_ICU
        connection = await self._connections.get(user_id, provider)
        if connection is None:
            raise NotConnectedError
        now = self._clock.now()
        oldest = now.astimezone(ZoneInfo(timezone)).date() - timedelta(days=self._recent_days - 1)
        found = await self._platform.completed_rides(connection.access_token, oldest)
        rides = [
            RideImport(external_id=ride.external_id, draft=draft)
            for ride in reversed(found.rides)
            if (draft := ride_to_draft(ride, timezone)) is not None
        ]
        imported = await self._imports.add_new(
            user_id,
            RideImports(
                provider=provider.value,
                sport_id=CYCLING_SPORT_ID,
                payload_version=CYCLING_PAYLOAD_VERSION,
                rides=rides,
                request=RIDES_IMPORTED_LOG,
                reply=self._reply,
            ),
            now=now,
        )
        return SyncResult(
            imported=imported,
            already_imported=len(rides) - imported,
            skipped=found.skipped + len(found.rides) - len(rides),
        )
