"""Cycling payload v2 (ADR-0006, ADR-0022, ADR-0032, ADR-0040). Only this model reads or writes
a cycling session's `payload`; a change bumps `CYCLING_PAYLOAD_VERSION` and older versions are
upcast on read (ADR-0022 invariant 4)."""

from collections.abc import Mapping
from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

CYCLING_PAYLOAD_VERSION = 2

type DistanceUnit = Literal["km", "mi"]
type ElevationUnit = Literal["m", "ft"]

# Power zones run 1-7; heart-rate zones 1-5 fit inside.
MAX_ZONE = 7

# Bounds matching PostgreSQL column types in `cycling_rides` (ADR-0032).
_MAX_PG_INT = 2_147_483_647
MAX_DISTANCE_KM = 99999.99
MAX_ELEVATION_M = _MAX_PG_INT
_MAX_TRAINING_LOAD = 99999.9
_MAX_INTENSITY = 99.999

type _ExternalProvider = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)
]
type _ExternalActivityId = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)
]


def _quantize(value: float, quantum: str) -> float:
    return float(Decimal(str(value)).quantize(Decimal(quantum), rounding=ROUND_HALF_UP))


class Distance(BaseModel):
    """A distance as the athlete typed it. `original`, `value` and `unit` are the truth;
    `km` is derived by code, never by the model."""

    model_config = ConfigDict(frozen=True)

    original: str = Field(min_length=1)
    value: float = Field(gt=0, allow_inf_nan=False)
    unit: DistanceUnit
    # A tiny typed distance can round to 0 km; only what was typed must be above 0.
    km: float = Field(ge=0, le=MAX_DISTANCE_KM, allow_inf_nan=False)

    @field_validator("km")
    @classmethod
    def _round_km(cls, value: float) -> float:
        return _quantize(value, "0.01")


class Elevation(BaseModel):
    """Elevation gain as the athlete typed it. `m` is derived by code, never by the model."""

    model_config = ConfigDict(frozen=True)

    original: str = Field(min_length=1)
    value: float = Field(ge=0, allow_inf_nan=False)
    unit: ElevationUnit
    m: int = Field(ge=0, le=MAX_ELEVATION_M)


class ZoneTime(BaseModel):
    """Time spent in one training zone."""

    zone: int = Field(ge=1, le=MAX_ZONE)
    minutes: int | None = Field(default=None, ge=1, le=1440)


class Ride(BaseModel):
    distance: Distance | None = None
    moving_time_min: int | None = Field(default=None, ge=1, le=1440)
    elevation: Elevation | None = None
    zones: list[ZoneTime] = []
    # Optional power, heart-rate, load and external-source fields (v2, ADR-0032, ADR-0040).
    # Missing values are always None, never estimated.
    avg_watts: int | None = Field(default=None, ge=0, le=_MAX_PG_INT)
    weighted_watts: int | None = Field(default=None, ge=0, le=_MAX_PG_INT)
    avg_hr: int | None = Field(default=None, ge=20, le=260)
    training_load: float | None = Field(
        default=None, ge=0, le=_MAX_TRAINING_LOAD, allow_inf_nan=False
    )
    intensity: float | None = Field(default=None, ge=0, le=_MAX_INTENSITY, allow_inf_nan=False)
    external_provider: _ExternalProvider | None = None
    external_activity_id: _ExternalActivityId | None = None

    @field_validator("training_load")
    @classmethod
    def _round_training_load(cls, value: float | None) -> float | None:
        return None if value is None else _quantize(value, "0.1")

    @field_validator("intensity")
    @classmethod
    def _round_intensity(cls, value: float | None) -> float | None:
        return None if value is None else _quantize(value, "0.001")

    @model_validator(mode="after")
    def _external_source_is_complete(self) -> Self:
        if (self.external_provider is None) != (self.external_activity_id is None):
            raise ValueError("external_provider and external_activity_id must both be set or None")
        return self


class CyclingPayload(BaseModel):
    sport: Literal["cycling"] = "cycling"
    activities: list[Ride] = Field(min_length=1)


def upcast_cycling_payload(data: Mapping[str, object], *, version: int = 1) -> CyclingPayload:
    """Upcasts a stored cycling payload from `version` (1 or 2) to v2 without data loss
    (ADR-0022 invariant 4)."""
    if version < 1 or version > CYCLING_PAYLOAD_VERSION:
        raise ValueError(f"Unsupported cycling payload version: {version}")
    return CyclingPayload.model_validate(data)
