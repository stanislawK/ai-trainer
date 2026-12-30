from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

OSM_SOURCE = "openstreetmap"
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


@dataclass(frozen=True, slots=True)
class VenueImportSummary:
    """Counts produced by one bulk gym directory import run."""

    country: str
    fetched: int
    upserted: int
