"""Rides to look at in Chat and History (ADR-0013, #883, #932)."""

from datetime import datetime, time, timedelta

from ai_trainer.domain.goals import Goal, GoalKind
from ai_trainer.domain.sports.cycling.imports import PlatformRide, ride_to_draft
from ai_trainer.domain.training import RIDES_IMPORTED_LOG
from scripts.seed.builders.chat import ZONE, at, local_day, session
from scripts.seed.builders.cycling import CYCLING_PROFILE, cycling_session, ride
from scripts.seed.scenario import Scenario, SeedData, SeedSession

# Days before the run, what was typed, and what it became. All within chat retention.
_RIDES = (
    (
        12,
        "Endurance ride 62 km, 2 h 20, 540 m up, mostly Z2",
        ride(km=62, minutes=140, climb_m=540, zones={2: 110, 3: 30}),
    ),
    (
        9,
        "Hill repeats: 38 km, 1 h 30, 720 m, 20 min in Z4",
        ride(km=38, minutes=90, climb_m=720, zones={2: 70, 4: 20}),
    ),
    (
        6,
        "Easy spin 25 km in an hour, 110 m, all Z1",
        ride(km=25, minutes=60, climb_m=110, zones={1: 60}),
    ),
    (
        3,
        "Long one: 94 km, 3 h 35, 980 m, Z2 and some Z3",
        ride(km=94, minutes=215, climb_m=980, zones={2: 170, 3: 45}),
    ),
)


def _imported(anchor: datetime) -> SeedSession:
    """A morning ride imported that evening, so History shows its own start, not the import's."""
    days_ago = 8
    draft = ride_to_draft(
        PlatformRide(
            provider="intervals_icu",
            external_id="i-seed-1",
            occurred_on=local_day(anchor, days_ago),
            started_at=at(anchor, days_ago, time(9, 12)),
            moving_time_s=6300,
            distance_m=48300,
            avg_watts=178,
            weighted_watts=195,
            avg_hr=139,
            training_load=84.5,
        ),
        ZONE.key,
    )
    assert draft is not None  # it has a distance
    return session("cycling", RIDES_IMPORTED_LOG, at(anchor, days_ago, time(20)), draft)


def _build(anchor: datetime) -> SeedData:
    return SeedData(
        sport_profiles={"cycling": CYCLING_PROFILE},
        goals=(
            Goal(
                text="Ride 150 km in one day",
                target_date=local_day(anchor, 0) + timedelta(days=150),
                sport_id="cycling",
                kind=GoalKind.ENDURANCE,
            ),
        ),
        sessions=(
            *(
                session(
                    "cycling",
                    text,
                    at(anchor, days_ago, time(17)),
                    cycling_session(local_day(anchor, days_ago), one, timezone=ZONE.key),
                )
                for days_ago, text, one in _RIDES
            ),
            _imported(anchor),
        ),
    )


SCENARIOS = (
    Scenario(
        "cycling",
        "5 rides over the last two weeks: 4 with distance, elevation and zones, 1 imported with "
        "power and heart rate, plus a goal and a profile.",
        "training",
        _build,
    ),
)
