from collections.abc import Sequence
from datetime import datetime
from typing import Protocol

from ai_trainer.domain.venue_directory import DirectoryVenueEntry


class VenueDirectorySource(Protocol):
    """Fetches public climbing gym directory entries for a country (ADR-0027 invariant 6)."""

    async def fetch_country(self, country: str) -> Sequence[DirectoryVenueEntry]: ...


class VenueDirectoryRepositoryPort(Protocol):
    """Persistence port for the shared `venues` reference table (ADR-0027)."""

    async def upsert_many(
        self, entries: Sequence[DirectoryVenueEntry], *, fetched_at: datetime
    ) -> int: ...
