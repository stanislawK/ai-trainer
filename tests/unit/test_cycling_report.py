"""Unit tests for the weekly cycling report aggregation and service (PRD-0015 B6, F5, #945)."""

from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

import pytest

from ai_trainer.application.cycling_report import CyclingReportService
from ai_trainer.application.cycling_stats import CyclingStatsService
from ai_trainer.domain.cycling_report import (
    CyclingSchedule,
    CyclingWeekDelta,
    LongestRide,
    build_weekly_cycling_report,
)
from ai_trainer.domain.goals import Goal, GoalKind
from ai_trainer.domain.history import StoredRideSession
from ai_trainer.domain.report import AvailabilityComparison, ReportGoal
from ai_trainer.domain.sports.cycling.normalize import normalize_distance, normalize_elevation
from ai_trainer.domain.sports.cycling.payload import Ride
from ai_trainer.domain.training import SessionSpan

_WEEK = date(2026, 12, 14)
_TODAY = date(2026, 12, 17)


class _FakeClock:
    def __init__(self, now: datetime) -> None:
        self._now = now

    def now(self) -> datetime:
        return self._now


class _FakeRideReader:
    def __init__(self, *sessions: StoredRideSession) -> None:
        self._sessions = sessions
        self.calls: list[tuple[UUID, date, date]] = []

    async def list_sessions_in_range(
        self, user_id: UUID, *, start_date: date, end_date: date
    ) -> Sequence[StoredRideSession]:
        self.calls.append((user_id, start_date, end_date))
        return [s for s in self._sessions if start_date <= s.span.occurred_on <= end_date]


class _FakeReportReader:
    def __init__(
        self, *, schedule: CyclingSchedule | None = None, goals: Sequence[Goal] = ()
    ) -> None:
        self._schedule = schedule
        self._goals = goals
        self.calls: list[UUID] = []

    async def get_cycling_schedule(self, user_id: UUID) -> CyclingSchedule | None:
        self.calls.append(user_id)
        return self._schedule

    async def list_cycling_goals(self, user_id: UUID) -> Sequence[Goal]:
        self.calls.append(user_id)
        return self._goals


def _ride(
    km: float | None = None,
    minutes: int | None = None,
    climb: int | None = None,
    *,
    watts: int | None = None,
    hr: int | None = None,
    load: float | None = None,
) -> Ride:
    return Ride(
        distance=normalize_distance(f"{km} km", km, "km") if km is not None else None,
        moving_time_min=minutes,
        elevation=normalize_elevation(f"{climb} m", climb, "m") if climb is not None else None,
        avg_watts=watts,
        avg_hr=hr,
        training_load=load,
    )


def _session(
    day: date, *rides: Ride, duration_min: int | None = None, hour: int = 18
) -> StoredRideSession:
    logged_at = datetime(day.year, day.month, day.day, hour, 0, tzinfo=UTC)
    return StoredRideSession(
        span=SessionSpan(
            id=uuid4(), occurred_on=day, first_logged_at=logged_at, last_logged_at=logged_at
        ),
        updated_at=logged_at,
        rides=rides,
        duration_min=duration_min,
    )


async def test_weekly_cycling_report_compares_schedule_prior_week_and_longest_ride() -> None:
    # 2026-12-13 23:30 UTC is already Monday 14 December in Warsaw (ADR-0014).
    clock = _FakeClock(datetime(2026, 12, 13, 23, 30, tzinfo=UTC))
    user_id = uuid4()
    rides = _FakeRideReader(
        _session(date(2026, 12, 6), _ride(200.0, 400, 3000)),  # two weeks back: never counted
        _session(date(2026, 12, 8), _ride(40.4, 100, 300)),
        _session(date(2026, 12, 13), _ride(36.0, 86, 410)),
        _session(_WEEK, _ride(20.2, 50, 110)),
        _session(
            date(2026, 12, 16),
            _ride(52.4, 128, 610, watts=198, hr=152, load=142.0),
            _ride(22.0, 44, 200),
        ),
    )
    reader = _FakeReportReader(
        schedule=CyclingSchedule(sessions_per_week=3, session_minutes=70),
        goals=[
            Goal(
                text="Ride 100 km in one day",
                sport_id="cycling",
                kind=GoalKind.ENDURANCE,
                target_date=date(2026, 12, 24),
            ),
            Goal(text="Squat 120 kg", sport_id="gym"),
            Goal(text="Stay healthy"),
        ],
    )

    report = await CyclingReportService(rides, reader, clock).get_weekly_report(
        user_id, timezone="Europe/Warsaw"
    )

    assert (report.week_start, report.week_end) == (_WEEK, date(2026, 12, 20))
    assert report.availability == AvailabilityComparison(
        planned_sessions=3,
        planned_minutes=210,
        completed_sessions=2,
        completed_days=2,
        completed_duration_min=222,
        sessions_delta=-1,
        minutes_delta=12,
    )
    assert report.totals.distance_km == 94.6
    assert report.totals.ride_count == 3
    assert report.prior_week_delta == CyclingWeekDelta(
        rides=1, distance_km=18.2, moving_time_min=36, elevation_m=210
    )
    assert report.longest_ride == LongestRide(
        occurred_on=date(2026, 12, 16),
        distance_km=52.4,
        moving_time_min=128,
        elevation_m=610,
        avg_watts=198,
        avg_hr=152,
        training_load=142.0,
    )
    assert report.goals == (
        ReportGoal(
            text="Ride 100 km in one day",
            sport_id="cycling",
            kind=GoalKind.ENDURANCE,
            target_date=date(2026, 12, 24),
            days_remaining=10,
        ),
    )
    assert rides.calls == [(user_id, date(2026, 12, 7), date(2026, 12, 20))]
    assert reader.calls == [user_id, user_id]


async def test_report_totals_equal_cycling_statistics_for_the_same_week() -> None:
    clock = _FakeClock(datetime(2026, 12, 17, 12, 0, tzinfo=UTC))
    rides = _FakeRideReader(
        _session(date(2026, 12, 9), _ride(30.0, 60)),
        _session(date(2026, 12, 14), _ride(20.15, None, 90), duration_min=55),
        _session(date(2026, 12, 15), duration_min=40),  # payload no longer reads
        _session(date(2026, 12, 20), _ride(40.33, 95, watts=180)),
    )
    user_id = uuid4()

    report = await CyclingReportService(rides, _FakeReportReader(), clock).get_weekly_report(
        user_id, week_start=date(2026, 12, 16)
    )
    stats = await CyclingStatsService(rides, clock).query(
        user_id, start_date=_WEEK, end_date=_WEEK + timedelta(days=6)
    )

    assert stats.totals.sessions == 3
    assert report.totals == stats.totals
    assert report.totals.ride_count == 3
    assert report.availability.completed_duration_min == stats.totals.moving_time_min == 190


def test_longest_ride_falls_back_to_moving_time_and_breaks_ties() -> None:
    def longest(*sessions: StoredRideSession) -> LongestRide | None:
        return build_weekly_cycling_report(
            sessions, week_start=_WEEK, today_local=_TODAY
        ).longest_ride

    # Distance decides as soon as one ride has it, even against a longer time.
    by_distance = longest(
        _session(date(2026, 12, 14), _ride(None, 300)),
        _session(date(2026, 12, 15), _ride(12.0, 30)),
    )
    assert by_distance == LongestRide(
        occurred_on=date(2026, 12, 15), distance_km=12.0, moving_time_min=30
    )

    # Without a distance: moving time, and a one-ride session's length counts as in Statistics.
    by_time = longest(
        _session(date(2026, 12, 14), _ride(None, 60)),
        _session(date(2026, 12, 15), _ride(None, None, 200), duration_min=90),
    )
    assert by_time == LongestRide(
        occurred_on=date(2026, 12, 15), moving_time_min=90, elevation_m=200
    )

    # Equal rides: the earlier one, whatever order the sessions come in.
    tied = longest(
        _session(date(2026, 12, 16), _ride(50.0, 100)),
        _session(date(2026, 12, 15), _ride(50.0, 120), hour=19),
        _session(date(2026, 12, 15), _ride(50.0, 110), hour=8),
    )
    assert tied == LongestRide(
        occurred_on=date(2026, 12, 15), distance_km=50.0, moving_time_min=110
    )

    # Neither measure, or a length that can't be split over two rides: no longest ride.
    assert (
        longest(
            _session(date(2026, 12, 14), _ride(climb=300)),
            _session(date(2026, 12, 15), _ride(), _ride(), duration_min=90),
        )
        is None
    )


def test_missing_measures_and_schedule_give_no_comparison() -> None:
    report = build_weekly_cycling_report(
        [
            _session(date(2026, 12, 8), _ride(40.0, None, 300)),
            _session(date(2026, 12, 15), _ride(50.0)),
        ],
        week_start=_WEEK,
        today_local=_TODAY,
        schedule=CyclingSchedule(session_minutes=60, preferred_days=(1, 5)),
    )
    assert report.prior_week_delta == CyclingWeekDelta(
        rides=0, distance_km=10.0, moving_time_min=None, elevation_m=None
    )
    assert report.availability.planned_sessions == 2
    assert report.availability.planned_minutes == 120
    assert report.availability.minutes_delta is None

    alone = build_weekly_cycling_report(
        [_session(date(2026, 12, 15), _ride(50.0))], week_start=_WEEK, today_local=_TODAY
    )
    assert alone.prior_week_delta is None
    assert alone.availability.planned_sessions is None
    assert alone.availability.planned_minutes is None


async def test_cycling_report_rejects_a_future_week() -> None:
    clock = _FakeClock(datetime(2026, 12, 17, 12, 0, tzinfo=UTC))
    service = CyclingReportService(_FakeRideReader(), _FakeReportReader(), clock)
    with pytest.raises(ValueError, match="must not be in the future"):
        await service.get_weekly_report(uuid4(), week_start=date(2026, 12, 21))
