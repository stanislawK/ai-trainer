"""Unit tests for cycling ride digest formatting and per-session sums (PRD 0015 B54, #941)."""

from decimal import Decimal

import pytest

from ai_trainer.domain.sports.cycling.digest import (
    MAX_RIDE_DIGEST_LINES,
    ride_line,
    summarize_rides,
)
from ai_trainer.domain.sports.cycling.payload import Distance, Elevation, Ride, ZoneTime


@pytest.mark.parametrize(
    ("ride", "expected"),
    [
        pytest.param(Ride(), "ride: no measures logged", id="empty-ride"),
        pytest.param(
            Ride(
                distance=Distance(original="42.5 km", value=42.5, unit="km", km=42.5),
                moving_time_min=45,
            ),
            "42.5 km, 45 min",
            id="km-and-under-hour",
        ),
        pytest.param(
            Ride(
                distance=Distance(original="25 mi", value=25.0, unit="mi", km=40.23),
                moving_time_min=120,
                elevation=Elevation(original="1500 ft", value=1500.0, unit="ft", m=457),
            ),
            "40.23 km (25 mi), 2 h, 457 m climbing (1500 ft)",
            id="imperial-originals-and-exact-hours",
        ),
        pytest.param(
            Ride(
                distance=Distance(original="62 km", value=62.0, unit="km", km=62.0),
                moving_time_min=105,
                elevation=Elevation(original="800 m", value=800.0, unit="m", m=800),
                avg_watts=215,
                weighted_watts=232,
                avg_hr=152,
                training_load=118.5,
                intensity=0.845,
                zones=[ZoneTime(zone=2, minutes=70), ZoneTime(zone=4)],
                external_provider="intervals_icu",
                external_activity_id="i999",
            ),
            (
                "62 km, 1 h 45 min, 800 m climbing, 215 W avg, 232 W weighted, "
                "152 bpm avg, load 118.5, intensity 0.845, Z2 1 h 10 min, Z4"
            ),
            id="all-measures-omits-external-ids",
        ),
    ],
)
def test_ride_line_formats_recorded_measures_only(ride: Ride, expected: str) -> None:
    line = ride_line(ride)
    assert line == expected
    assert "intervals_icu" not in line
    assert "i999" not in line


def test_summarize_rides_formats_lines_and_counts_all_rides() -> None:
    """Truncates lines at MAX_RIDE_DIGEST_LINES while summing figures across every ride."""
    rides = [
        Ride(
            distance=Distance(original="10.1 km", value=10.1, unit="km", km=10.1),
            moving_time_min=30,
            elevation=Elevation(original="100 m", value=100.0, unit="m", m=100),
        )
        for _ in range(MAX_RIDE_DIGEST_LINES + 2)
    ]
    # Add one ride with no distance or elevation so per-measure ride counts differ.
    rides.append(Ride(moving_time_min=15))

    digest = summarize_rides(rides)

    assert len(digest.lines) == MAX_RIDE_DIGEST_LINES
    assert digest.truncated is True
    assert digest.rides == MAX_RIDE_DIGEST_LINES + 3
    assert digest.distance_km == Decimal("101.0")
    assert digest.distance_rides == MAX_RIDE_DIGEST_LINES + 2
    assert digest.moving_time_min == 30 * (MAX_RIDE_DIGEST_LINES + 2) + 15
    assert digest.moving_time_rides == MAX_RIDE_DIGEST_LINES + 3
    assert digest.elevation_m == 100 * (MAX_RIDE_DIGEST_LINES + 2)
    assert digest.elevation_rides == MAX_RIDE_DIGEST_LINES + 2
