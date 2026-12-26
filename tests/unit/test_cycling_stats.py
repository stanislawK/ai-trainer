"""Unit tests for cycling statistics aggregation and service (PRD-0015 F12, #943)."""

from collections.abc import Sequence
from datetime import UTC, date, datetime
from uuid import UUID, uuid4

import pytest

from ai_trainer.application.cycling_stats import CyclingStatsService
from ai_trainer.domain.history import StoredRideSession
from ai_trainer.domain.sports.cycling.payload import Distance, Elevation, Ride
from ai_trainer.domain.stats import (
    CyclingStats,
    CyclingStatsBucket,
    CyclingTotals,
    aggregate_cycling_stats,
)
from ai_trainer.domain.training import SessionSpan


class _FakeClock:
    def __init__(self, now: datetime) -> None:
        self._now = now

    def now(self) -> datetime:
        return self._now


class _FakeRideRangeReader:
    def __init__(self, *sessions: StoredRideSession) -> None:
        self._sessions = sessions
        self.calls: list[tuple[UUID, date, date]] = []

    async def list_sessions_in_range(
        self, user_id: UUID, *, start_date: date, end_date: date
    ) -> Sequence[StoredRideSession]:
        self.calls.append((user_id, start_date, end_date))
        return [s for s in self._sessions if start_date <= s.span.occurred_on <= end_date]


def _km(value: float) -> Distance:
    return Distance(original=f"{value} km", value=value, unit="km", km=value)


def _elev(value: int) -> Elevation:
    return Elevation(original=f"{value} m", value=float(value), unit="m", m=value)


def _session(
    occurred_on: date,
    *rides: Ride,
    duration_min: int | None = None,
) -> StoredRideSession:
    logged_at = datetime(occurred_on.year, occurred_on.month, occurred_on.day, 18, 0, tzinfo=UTC)
    return StoredRideSession(
        span=SessionSpan(
            id=uuid4(),
            occurred_on=occurred_on,
            first_logged_at=logged_at,
            last_logged_at=logged_at,
        ),
        updated_at=logged_at,
        rides=rides,
        duration_min=duration_min,
    )


async def test_cycling_stats_respects_user_timezone_and_aggregates_buckets() -> None:
    # 2026-11-01 23:30 UTC is already 2026-11-02 in Europe/Warsaw (CET, UTC+1).
    # Default 30-day window in Europe/Warsaw is [2026-10-04, 2026-11-02].
    outside_before = _session(
        date(2026, 10, 3),
        Ride(distance=_km(50.0), moving_time_min=100, elevation=_elev(600), avg_watts=210),
    )
    # Week 1: Mon 2026-10-19 (two sessions on Wed 2026-10-21 and one on Sun 2026-10-25)
    wed_morning = _session(
        date(2026, 10, 21),
        Ride(
            distance=_km(42.5),
            moving_time_min=85,
            elevation=_elev(420),
            avg_watts=200,
            avg_hr=148,
            training_load=72.5,
        ),
    )
    wed_evening = _session(
        date(2026, 10, 21),
        Ride(
            distance=_km(17.5),
            moving_time_min=35,
            # No elevation, power, HR, or load logged on this commute ride.
        ),
    )
    sun_ride = _session(
        date(2026, 10, 25),
        Ride(
            distance=_km(80.0),
            moving_time_min=160,
            elevation=_elev(980),
            avg_watts=220,
            avg_hr=156,
            training_load=140.0,
        ),
    )
    # Week 2: Mon 2026-11-02 (on the Warsaw "today" boundary — excluded in UTC!)
    warsaw_today = _session(
        date(2026, 11, 2),
        Ride(
            distance=_km(30.0),
            moving_time_min=60,
            elevation=_elev(250),
            avg_hr=140,
        ),
    )
    outside_after = _session(
        date(2026, 11, 3),
        Ride(distance=_km(99.0), moving_time_min=180),
    )

    user_id = uuid4()
    reader = _FakeRideRangeReader(
        outside_before, wed_morning, wed_evening, sun_ride, warsaw_today, outside_after
    )
    clock = _FakeClock(datetime(2026, 11, 1, 23, 30, tzinfo=UTC))
    service = CyclingStatsService(reader, clock)

    stats = await service.query(user_id, timezone="Europe/Warsaw")

    expected = CyclingStats(
        start_date=date(2026, 10, 4),
        end_date=date(2026, 11, 2),
        totals=CyclingTotals(
            sessions=4,
            rides=4,
            distance_km=170.0,
            distance_rides=4,
            moving_time_min=340,
            moving_time_rides=4,
            elevation_m=1650,
            elevation_rides=3,
            avg_watts=210.0,
            power_rides=2,
            avg_hr=148.0,
            hr_rides=3,
            training_load=212.5,
            load_rides=2,
        ),
        daily=(
            CyclingStatsBucket(
                bucket_start=date(2026, 10, 21),
                totals=CyclingTotals(
                    sessions=2,
                    rides=2,
                    distance_km=60.0,
                    distance_rides=2,
                    moving_time_min=120,
                    moving_time_rides=2,
                    elevation_m=420,
                    elevation_rides=1,
                    avg_watts=200.0,
                    power_rides=1,
                    avg_hr=148.0,
                    hr_rides=1,
                    training_load=72.5,
                    load_rides=1,
                ),
            ),
            CyclingStatsBucket(
                bucket_start=date(2026, 10, 25),
                totals=CyclingTotals(
                    sessions=1,
                    rides=1,
                    distance_km=80.0,
                    distance_rides=1,
                    moving_time_min=160,
                    moving_time_rides=1,
                    elevation_m=980,
                    elevation_rides=1,
                    avg_watts=220.0,
                    power_rides=1,
                    avg_hr=156.0,
                    hr_rides=1,
                    training_load=140.0,
                    load_rides=1,
                ),
            ),
            CyclingStatsBucket(
                bucket_start=date(2026, 11, 2),
                totals=CyclingTotals(
                    sessions=1,
                    rides=1,
                    distance_km=30.0,
                    distance_rides=1,
                    moving_time_min=60,
                    moving_time_rides=1,
                    elevation_m=250,
                    elevation_rides=1,
                    avg_watts=None,
                    power_rides=0,
                    avg_hr=140.0,
                    hr_rides=1,
                    training_load=None,
                    load_rides=0,
                ),
            ),
        ),
        weekly=(
            CyclingStatsBucket(
                bucket_start=date(2026, 10, 19),
                totals=CyclingTotals(
                    sessions=3,
                    rides=3,
                    distance_km=140.0,
                    distance_rides=3,
                    moving_time_min=280,
                    moving_time_rides=3,
                    elevation_m=1400,
                    elevation_rides=2,
                    avg_watts=210.0,
                    power_rides=2,
                    avg_hr=152.0,
                    hr_rides=2,
                    training_load=212.5,
                    load_rides=2,
                ),
            ),
            CyclingStatsBucket(
                bucket_start=date(2026, 11, 2),
                totals=CyclingTotals(
                    sessions=1,
                    rides=1,
                    distance_km=30.0,
                    distance_rides=1,
                    moving_time_min=60,
                    moving_time_rides=1,
                    elevation_m=250,
                    elevation_rides=1,
                    avg_watts=None,
                    power_rides=0,
                    avg_hr=140.0,
                    hr_rides=1,
                    training_load=None,
                    load_rides=0,
                ),
            ),
        ),
    )
    assert stats == expected
    assert reader.calls == [(user_id, date(2026, 10, 4), date(2026, 11, 2))]

    # Direct domain aggregation also filters out-of-range sessions regardless of input order.
    direct = aggregate_cycling_stats(
        [outside_after, sun_ride, wed_evening, warsaw_today, outside_before, wed_morning],
        start_date=date(2026, 10, 4),
        end_date=date(2026, 11, 2),
    )
    assert direct == expected

    # Unknown timezone falls back to UTC (2026-11-01 at 23:30 UTC), so warsaw_today is excluded.
    utc_fallback = await service.query(user_id, timezone="Not/AZone")
    assert utc_fallback.start_date == date(2026, 10, 3)
    assert utc_fallback.end_date == date(2026, 11, 1)
    assert utc_fallback.totals.sessions == 4  # outside_before (Oct 3) + 3 rides in Oct 21-25


def test_imported_ride_moving_time_counted_once_not_added_to_session_duration() -> None:
    # Imported ride stores moving_time_min on the ride AND duplicates it in session.duration_min.
    imported = _session(
        date(2026, 11, 4),
        Ride(
            distance=_km(55.0),
            moving_time_min=110,
            external_provider="intervals_icu",
            external_activity_id="i12345",
        ),
        duration_min=110,
    )
    # Multi-ride session where one ride has moving_time_min and session also has duration_min:
    # only the ride's moving_time_min is counted, never session.duration_min.
    multi_ride = _session(
        date(2026, 11, 5),
        Ride(distance=_km(20.0), moving_time_min=45),
        Ride(distance=_km(10.0), moving_time_min=None),
        duration_min=75,
    )
    # Duration-only session where no ride has moving_time_min falls back to session.duration_min.
    duration_only = _session(
        date(2026, 11, 6),
        Ride(distance=_km(25.0), moving_time_min=None),
        duration_min=50,
    )
    # Session with neither ride moving_time_min nor session duration_min leaves moving time out.
    no_time = _session(
        date(2026, 11, 7),
        Ride(distance=_km(15.0), moving_time_min=None),
        duration_min=None,
    )

    stats = aggregate_cycling_stats(
        [imported, multi_ride, duration_only, no_time],
        start_date=date(2026, 11, 4),
        end_date=date(2026, 11, 7),
    )

    # 110 (imported, once) + 45 (multi_ride) + 50 (duration_only fallback) + 0 (no_time) = 205
    assert stats.totals.moving_time_min == 205
    assert stats.totals.moving_time_rides == 3
    assert stats.daily[0].totals.moving_time_min == 110
    assert stats.daily[1].totals.moving_time_min == 45
    assert stats.daily[2].totals.moving_time_min == 50
    assert stats.daily[3].totals.moving_time_min is None
    assert stats.daily[3].totals.moving_time_rides == 0


def test_missing_measures_stay_none_never_invented_as_zero() -> None:
    bare_session = _session(date(2026, 11, 5), Ride(), duration_min=None)

    stats = aggregate_cycling_stats(
        [bare_session], start_date=date(2026, 11, 5), end_date=date(2026, 11, 5)
    )

    assert stats.totals == CyclingTotals(
        sessions=1,
        rides=1,
        distance_km=None,
        distance_rides=0,
        moving_time_min=None,
        moving_time_rides=0,
        elevation_m=None,
        elevation_rides=0,
        avg_watts=None,
        power_rides=0,
        avg_hr=None,
        hr_rides=0,
        training_load=None,
        load_rides=0,
    )


async def test_empty_range_returns_none_measures_and_empty_series() -> None:
    reader = _FakeRideRangeReader()
    service = CyclingStatsService(reader, _FakeClock(datetime(2026, 11, 10, 12, 0, tzinfo=UTC)))

    stats = await service.query(uuid4(), start_date=date(2026, 11, 1), end_date=date(2026, 11, 10))

    assert stats == CyclingStats(
        start_date=date(2026, 11, 1),
        end_date=date(2026, 11, 10),
        totals=CyclingTotals(),
        daily=(),
        weekly=(),
    )


async def test_rejects_inverted_date_range() -> None:
    with pytest.raises(ValueError, match="start_date"):
        aggregate_cycling_stats([], start_date=date(2026, 11, 10), end_date=date(2026, 11, 1))

    reader = _FakeRideRangeReader()
    service = CyclingStatsService(reader, _FakeClock(datetime(2026, 11, 10, 12, 0, tzinfo=UTC)))

    with pytest.raises(ValueError, match="start_date"):
        await service.query(uuid4(), start_date=date(2026, 11, 10), end_date=date(2026, 11, 1))

    assert reader.calls == []
