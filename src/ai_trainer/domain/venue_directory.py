from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

OSM_SOURCE = "openstreetmap"
# Shown with the fetch date wherever a directory gym is (PRD 0015 G10, B32, ADR-0016 invariant 1).
OSM_ATTRIBUTION = "© OpenStreetMap contributors"
OSM_LICENCE_URL = "https://www.openstreetmap.org/copyright"
OsmElementType = Literal["node", "way", "relation"]
MAX_VENUE_NAME_LENGTH = 200


class VenueDirectoryError(Exception):
    """Raised when a gym directory query is invalid or its upstream source fails."""


class DirectoryVenueEntry(BaseModel):
    """One public climbing gym entry parsed from an external directory source (ADR-0027)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    osm_type: OsmElementType
    osm_id: int = Field(gt=0)
    name: str = Field(min_length=1, max_length=MAX_VENUE_NAME_LENGTH)
    city: str | None = None
    country: str = Field(pattern=r"^[A-Z]{2}$")
    latitude: float = Field(ge=-90.0, le=90.0)
    longitude: float = Field(ge=-180.0, le=180.0)
    climbing_boulder: bool | None = None
    climbing_sport: bool | None = None
    source: str = Field(default=OSM_SOURCE, min_length=1)
    source_url: str = Field(pattern=r"^https://")

    @field_validator("name", mode="before")
    @classmethod
    def _strip_name(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


class DirectoryVenue(DirectoryVenueEntry):
    """A persisted shared climbing gym directory row with UTC fetch time (ADR-0014, ADR-0027)."""

    id: UUID
    fetched_at: datetime

    @field_validator("fetched_at")
    @classmethod
    def _require_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("fetched_at must be timezone-aware UTC")
        return value.astimezone(UTC)


class DirectoryMatch(BaseModel):
    """The directory gym a typed name was matched to, with what its source asks to be shown
    (#1028). Its name has single spaces, as a saved gym's does. It has no coordinates."""

    model_config = ConfigDict(frozen=True)

    directory_venue_id: UUID
    name: str
    city: str | None
    source: str
    source_url: str
    fetched_at: datetime
    attribution: str = OSM_ATTRIBUTION
    licence_url: str = OSM_LICENCE_URL

    @classmethod
    def of(cls, venue: DirectoryVenue) -> Self:
        return cls(
            directory_venue_id=venue.id,
            name=" ".join(venue.name.split()),
            city=venue.city,
            source=venue.source,
            source_url=venue.source_url,
            fetched_at=venue.fetched_at,
        )


@dataclass(frozen=True, slots=True)
class VenueImportSummary:
    """Counts produced by one bulk gym directory import run."""

    country: str
    fetched: int
    upserted: int
