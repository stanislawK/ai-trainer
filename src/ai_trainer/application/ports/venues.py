from collections.abc import Sequence
from datetime import datetime
from typing import Protocol
from uuid import UUID

from ai_trainer.domain.venues import Venue, VenueDetails


class VenuesPort(Protocol):
    """An athlete's own climbing gyms (ADR-0027), every method scoped to that athlete."""

    async def list(self, user_id: UUID) -> Sequence[Venue]:
        """By name, whatever its case."""
        ...

    async def add(self, user_id: UUID, details: VenueDetails, *, when: datetime) -> Venue:
        """Raises `DuplicateVenueNameError` when the athlete has a gym of that name."""
        ...

    async def edit(
        self,
        user_id: UUID,
        venue_id: UUID,
        details: VenueDetails,
        *,
        when: datetime,
        keep_equivalents: bool = True,
    ) -> Venue:
        """Replaces the details, keeping the equivalents of the steps that stay when
        `keep_equivalents` is true (`carry_equivalents`). Raises `VenueNotFoundError` or
        `DuplicateVenueNameError`."""
        ...

    async def remove(self, user_id: UUID, venue_id: UUID) -> None:
        """Raises `VenueNotFoundError`."""
        ...
