from collections.abc import Sequence
from uuid import UUID

from ai_trainer.application.ports.clock import ClockPort
from ai_trainer.application.ports.venues import VenuesPort
from ai_trainer.domain.venues import Venue, VenueDetails


class MyGyms:
    """The athlete's list of climbing gyms (PRD 0015 B27, F18). A missing gym or a taken name
    raises the domain's own error, as the port says."""

    def __init__(self, venues: VenuesPort, clock: ClockPort) -> None:
        self._venues = venues
        self._clock = clock

    async def list(self, user_id: UUID) -> Sequence[Venue]:
        return await self._venues.list(user_id)

    async def add(self, user_id: UUID, details: VenueDetails) -> Venue:
        return await self._venues.add(user_id, details, when=self._clock.now())

    async def edit(
        self,
        user_id: UUID,
        venue_id: UUID,
        details: VenueDetails,
        *,
        keep_equivalents: bool = True,
    ) -> Venue:
        return await self._venues.edit(
            user_id,
            venue_id,
            details,
            when=self._clock.now(),
            keep_equivalents=keep_equivalents,
        )

    async def remove(self, user_id: UUID, venue_id: UUID) -> None:
        await self._venues.remove(user_id, venue_id)
