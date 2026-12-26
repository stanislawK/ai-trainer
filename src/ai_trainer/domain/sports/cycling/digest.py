"""A cycling ride's line and session totals for `query_sessions` (PRD 0015 B54, ticket #941):
built in code from only the measures the ride holds, never estimated (ADR-0032 invariant 4),
and omitting internal/source fields."""

from collections.abc import Sequence
from decimal import Decimal

from pydantic import BaseModel, ConfigDict

from ai_trainer.domain.sports.cycling.payload import Ride

# The most ride lines one session's digest lists; a session with more says it was cut.
MAX_RIDE_DIGEST_LINES = 8


class RideSummaryDigest(BaseModel):
    """Domain summary of a session's rides: up to 8 formatted lines and exact sums/counts
    across all rides in the session."""

    model_config = ConfigDict(frozen=True)

    lines: tuple[str, ...]
    truncated: bool
    rides: int
    distance_km: Decimal
    distance_rides: int
    moving_time_min: int
    moving_time_rides: int
    elevation_m: int
    elevation_rides: int


def _number(value: float, places: int = 2) -> str:
    return f"{round(value, places):g}"


def _duration(minutes: int) -> str:
    hours, rem = divmod(minutes, 60)
    if hours == 0:
        return f"{rem} min"
    if rem == 0:
        return f"{hours} h"
    return f"{hours} h {rem} min"


def _core_parts(ride: Ride) -> list[str]:
    parts: list[str] = []
    if ride.distance is not None:
        dist = f"{_number(ride.distance.km)} km"
        if ride.distance.unit != "km":
            dist = f"{dist} ({ride.distance.original})"
        parts.append(dist)
    if ride.moving_time_min is not None:
        parts.append(_duration(ride.moving_time_min))
    if ride.elevation is not None:
        elev = f"{ride.elevation.m} m climbing"
        if ride.elevation.unit != "m":
            elev = f"{elev} ({ride.elevation.original})"
        parts.append(elev)
    return parts


def _telemetry_parts(ride: Ride) -> list[str]:
    parts: list[str] = []
    if ride.avg_watts is not None:
        parts.append(f"{ride.avg_watts} W avg")
    if ride.weighted_watts is not None:
        parts.append(f"{ride.weighted_watts} W weighted")
    if ride.avg_hr is not None:
        parts.append(f"{ride.avg_hr} bpm avg")
    if ride.training_load is not None:
        parts.append(f"load {_number(ride.training_load, 1)}")
    if ride.intensity is not None:
        parts.append(f"intensity {_number(ride.intensity, 3)}")
    for zone in ride.zones:
        if zone.minutes is not None:
            parts.append(f"Z{zone.zone} {_duration(zone.minutes)}")
        else:
            parts.append(f"Z{zone.zone}")
    return parts


def ride_line(ride: Ride) -> str:
    """One formatted line for a ride, containing only the measures it holds and never its
    internal external-source identifiers."""
    parts = [*_core_parts(ride), *_telemetry_parts(ride)]
    if not parts:
        return "ride: no measures logged"
    return ", ".join(parts)


def summarize_rides(rides: Sequence[Ride]) -> RideSummaryDigest:
    """Formats up to `MAX_RIDE_DIGEST_LINES` lines while summing distance, moving time and
    climbing across every ride in `rides`."""
    distance_km = Decimal(0)
    distance_rides = 0
    moving_time_min = 0
    moving_time_rides = 0
    elevation_m = 0
    elevation_rides = 0
    for ride in rides:
        if ride.distance is not None:
            distance_km += Decimal(str(ride.distance.km))
            distance_rides += 1
        if ride.moving_time_min is not None:
            moving_time_min += ride.moving_time_min
            moving_time_rides += 1
        if ride.elevation is not None:
            elevation_m += ride.elevation.m
            elevation_rides += 1
    return RideSummaryDigest(
        lines=tuple(ride_line(ride) for ride in rides[:MAX_RIDE_DIGEST_LINES]),
        truncated=len(rides) > MAX_RIDE_DIGEST_LINES,
        rides=len(rides),
        distance_km=distance_km,
        distance_rides=distance_rides,
        moving_time_min=moving_time_min,
        moving_time_rides=moving_time_rides,
        elevation_m=elevation_m,
        elevation_rides=elevation_rides,
    )
