"""A completed ride read from a cycling platform, and the draft it becomes (B52, ADR-0040)."""

import math
from datetime import date, datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, FiniteFloat, StringConstraints, ValidationError

from ai_trainer.domain.sports.cycling.normalize import to_km
from ai_trainer.domain.sports.cycling.payload import CyclingPayload, Ride
from ai_trainer.domain.training import SessionDraft

CYCLING_SPORT_ID = "cycling"


class PlatformRide(BaseModel):
    """One ride as the platform measured it. A measure the platform didn't give is None."""

    model_config = ConfigDict(frozen=True)

    provider: Annotated[str, StringConstraints(min_length=1, max_length=64)]
    # Printable ASCII without spaces, so it is always storable and comparable.
    external_id: Annotated[str, StringConstraints(max_length=128, pattern=r"^[!-~]+$")]
    # The ride's own local day, and its start as a UTC moment when the platform says it.
    occurred_on: date
    started_at: datetime | None = None
    moving_time_s: FiniteFloat | None = None
    distance_m: FiniteFloat | None = None
    avg_watts: FiniteFloat | None = None
    weighted_watts: FiniteFloat | None = None
    avg_hr: FiniteFloat | None = None
    training_load: FiniteFloat | None = None


def ride_to_draft(ride: PlatformRide, timezone: str) -> SessionDraft | None:
    """The ride as a draft session of its own. A measure outside what a ride can store is left
    out, never clamped. None when neither a duration nor a distance is left: there is no ride to
    show."""
    activity = _activity(ride)
    if activity.moving_time_min is None and activity.distance is None:
        return None
    return SessionDraft(
        occurred_on=ride.occurred_on,
        date_source="stated",
        timezone=timezone,
        started_at=ride.started_at,
        duration_min=activity.moving_time_min,
        payload=CyclingPayload(activities=[activity]).model_dump(mode="json"),
    )


def _activity(ride: PlatformRide) -> Ride:
    values: dict[str, object] = {
        "distance": _distance(ride.distance_m),
        "moving_time_min": _rounded(ride.moving_time_s, per=60),
        "avg_watts": _rounded(ride.avg_watts),
        "weighted_watts": _rounded(ride.weighted_watts),
        "avg_hr": _rounded(ride.avg_hr),
        "training_load": ride.training_load,
        "external_provider": ride.provider,
        "external_activity_id": ride.external_id,
    }
    try:
        return Ride.model_validate(values)
    except ValidationError as exc:
        # Only measures can fail here: `PlatformRide` holds the source to the payload's bounds.
        rejected = {error["loc"][0] for error in exc.errors()}
        return Ride.model_validate(
            {name: value for name, value in values.items() if name not in rejected}
        )


def _rounded(value: float | None, *, per: int = 1) -> int | None:
    return None if value is None else math.floor(value / per + 0.5)


def _distance(metres: float | None) -> dict[str, object] | None:
    """In km, the unit the card and the edit form use."""
    if metres is None:
        return None
    km = to_km(metres / 1000, "km")
    return {"original": f"{km:g} km", "value": km, "unit": "km", "km": km}
