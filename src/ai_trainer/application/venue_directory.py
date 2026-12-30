import re

from ai_trainer.application.ports.clock import ClockPort
from ai_trainer.application.ports.venue_directory import (
    VenueDirectoryRepositoryPort,
    VenueDirectorySource,
)
from ai_trainer.domain.venue_directory import (
    DirectoryVenueEntry,
    VenueDirectoryError,
    VenueImportSummary,
)

_COUNTRY_RE = re.compile(r"^[A-Z]{2}$")


def validate_country_code(country: str) -> str:
    """Normalize and validate an ISO 3166-1 alpha-2 country code."""
    normalized = country.strip().upper()
    if _COUNTRY_RE.match(normalized) is None:
        raise VenueDirectoryError(f"invalid country code: {country!r}")
    return normalized


def _deduplicate(entries: list[DirectoryVenueEntry]) -> list[DirectoryVenueEntry]:
    by_osm_key: dict[tuple[str, int], DirectoryVenueEntry] = {}
    for entry in entries:
        by_osm_key[(entry.osm_type, entry.osm_id)] = entry
    return list(by_osm_key.values())


async def import_venues(
    *,
    country: str,
    source: VenueDirectorySource,
    repository: VenueDirectoryRepositoryPort,
    clock: ClockPort,
) -> VenueImportSummary:
    """Fetch all climbing gyms for a country first, then upsert them in one call.

    Fetching before touching the repository ensures a source failure preserves existing rows.
    """
    code = validate_country_code(country)
    fetched = list(await source.fetch_country(code))
    unique = _deduplicate(fetched)
    upserted = await repository.upsert_many(unique, fetched_at=clock.now())
    return VenueImportSummary(country=code, fetched=len(fetched), upserted=upserted)
