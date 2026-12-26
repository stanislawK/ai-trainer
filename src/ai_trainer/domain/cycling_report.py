"""Weekly cycling report domain models and pure aggregation (PRD-0015 B6, F5, #945)."""

from collections.abc import Sequence
from datetime import date, timedelta

from pydantic import BaseModel, ConfigDict

from ai_trainer.domain.goals import Goal
from ai_trainer.domain.history import StoredRideSession
from ai_trainer.domain.report import (
    AvailabilityComparison,
    ReportGoal,
    SportSchedule,
    compare_with_schedule,
    monday_of,
    report_goals,
)
from ai_trainer.domain.sports.cycling.imports import CYCLING_SPORT_ID
from ai_trainer.domain.sports.cycling.payload import Ride
from ai_trainer.domain.stats import CyclingTotals, aggregate_cycling_stats


class CyclingSchedule(SportSchedule):
    """Cycling training schedule."""


class CyclingWeekDelta(BaseModel):
    """Difference from the prior week. `None` for a measure either week doesn't have."""

    model_config = ConfigDict(frozen=True)

    rides: int
    distance_km: float | None
    moving_time_min: int | None
    elevation_m: int | None


class LongestRide(BaseModel):
    """The week's longest ride. Measures the ride doesn't have stay `None` (ADR-0032)."""

    model_config = ConfigDict(frozen=True)

    occurred_on: date
    distance_km: float | None = None
    moving_time_min: int | None = None
    elevation_m: int | None = None
    avg_watts: int | None = None
    avg_hr: int | None = None
    training_load: float | None = None


class WeeklyCyclingReport(BaseModel):
    """Complete weekly cycling report: totals, schedule comparison, longest ride and goals."""

    model_config = ConfigDict(frozen=True)

    week_start: date
    week_end: date
    totals: CyclingTotals
    availability: AvailabilityComparison
    prior_week_delta: CyclingWeekDelta | None
    longest_ride: LongestRide | None
    goals: tuple[ReportGoal, ...]


def _build_delta(current: CyclingTotals, prior: CyclingTotals) -> CyclingWeekDelta | None:
    if prior.sessions == 0:
        return None
    return CyclingWeekDelta(
        rides=current.ride_count - prior.ride_count,
        distance_km=(
            round(current.distance_km - prior.distance_km, 2)
            if current.distance_km is not None and prior.distance_km is not None
            else None
        ),
        moving_time_min=(
            current.moving_time_min - prior.moving_time_min
            if current.moving_time_min is not None and prior.moving_time_min is not None
            else None
        ),
        elevation_m=(
            current.elevation_m - prior.elevation_m
            if current.elevation_m is not None and prior.elevation_m is not None
            else None
        ),
    )


def _ride_summary(session: StoredRideSession, ride: Ride) -> LongestRide:
    # As in `aggregate_cycling_stats`, a session's length stands in for a missing moving time;
    # with several rides it can't be told whose time it is.
    moving_time_min = ride.moving_time_min
    if moving_time_min is None and len(session.rides) == 1:
        moving_time_min = session.duration_min
    return LongestRide(
        occurred_on=session.span.occurred_on,
        distance_km=ride.distance.km if ride.distance is not None else None,
        moving_time_min=moving_time_min,
        elevation_m=ride.elevation.m if ride.elevation is not None else None,
        avg_watts=ride.avg_watts,
        avg_hr=ride.avg_hr,
        training_load=ride.training_load,
    )


def _longest_ride(week_sessions: Sequence[StoredRideSession]) -> LongestRide | None:
    """The longest ride by distance, or by moving time when no ride has a distance. The earlier
    of equal rides wins; `None` when no ride has either measure."""
    in_order = sorted(
        week_sessions,
        key=lambda session: (
            session.span.occurred_on,
            session.started_at or session.span.first_logged_at,
        ),
    )
    rides = [_ride_summary(session, ride) for session in in_order for ride in session.rides]
    by_distance = [(ride.distance_km, ride) for ride in rides if ride.distance_km is not None]
    by_time = [(ride.moving_time_min, ride) for ride in rides if ride.moving_time_min is not None]
    ranked = by_distance or by_time
    # `max` keeps the first of equal values, so the earlier ride.
    return max(ranked, key=lambda item: item[0])[1] if ranked else None


def build_weekly_cycling_report(
    sessions: Sequence[StoredRideSession],
    *,
    week_start: date,
    today_local: date,
    schedule: CyclingSchedule | None = None,
    goals: Sequence[Goal] = (),
) -> WeeklyCyclingReport:
    """Builds the weekly cycling report for the Monday-to-Sunday week of `week_start`. Totals
    come only from `aggregate_cycling_stats`, so they equal cycling Statistics."""
    target_start = monday_of(week_start)
    target_end = target_start + timedelta(days=6)
    week_sessions = [
        session for session in sessions if target_start <= session.span.occurred_on <= target_end
    ]
    current = aggregate_cycling_stats(week_sessions, start_date=target_start, end_date=target_end)
    prior = aggregate_cycling_stats(
        sessions,
        start_date=target_start - timedelta(days=7),
        end_date=target_start - timedelta(days=1),
    )
    return WeeklyCyclingReport(
        week_start=target_start,
        week_end=target_end,
        totals=current.totals,
        availability=compare_with_schedule(
            schedule,
            completed_sessions=current.totals.sessions,
            completed_days=len(current.daily),
            completed_minutes=current.totals.moving_time_min,
        ),
        prior_week_delta=_build_delta(current.totals, prior.totals),
        longest_ride=_longest_ride(week_sessions),
        goals=report_goals(goals, sport_ids=(CYCLING_SPORT_ID,), today_local=today_local),
    )
