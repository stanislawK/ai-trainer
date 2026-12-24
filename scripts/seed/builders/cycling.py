"""Cycling training as the app's own domain objects, for scenarios (ADR-0013, #883)."""

from datetime import date

from ai_trainer.domain.sport_profile import SportProfile
from ai_trainer.domain.sports.cycling.normalize import normalize_distance, normalize_elevation
from ai_trainer.domain.sports.cycling.payload import CyclingPayload, Ride, ZoneTime
from ai_trainer.domain.training import SessionDraft

# One profile for every scenario that logs a ride, so combining them merges to the same one.
CYCLING_PROFILE = SportProfile(
    level="Road riding for three seasons",
    exercises="Endurance rides, hill repeats",
    sessions_per_week=3,
    session_minutes=90,
    preferred_days=(2, 5, 6),
)


def ride(
    *,
    km: float,
    minutes: int,
    climb_m: int,
    zones: dict[int, int],
    avg_watts: int | None = None,
    weighted_watts: int | None = None,
    avg_hr: int | None = None,
    training_load: float | None = None,
) -> Ride:
    """A ride typed in km and metres, with the minutes spent in each of `zones`."""
    return Ride(
        distance=normalize_distance(f"{km:g} km", km, "km"),
        moving_time_min=minutes,
        elevation=normalize_elevation(f"{climb_m} m", climb_m, "m"),
        zones=[ZoneTime(zone=zone, minutes=spent) for zone, spent in zones.items()],
        avg_watts=avg_watts,
        weighted_watts=weighted_watts,
        avg_hr=avg_hr,
        training_load=training_load,
    )


def cycling_session(day: date, *rides: Ride, timezone: str = "Europe/Warsaw") -> SessionDraft:
    """The draft of the rides on the athlete's local `day`."""
    return SessionDraft(
        occurred_on=day,
        date_source="stated",
        timezone=timezone,
        payload=CyclingPayload(activities=list(rides)).model_dump(mode="json"),
    )
