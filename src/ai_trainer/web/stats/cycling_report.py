"""Weekly cycling report view model (PRD-0015 B6, F5, #945).

All user-facing strings live in templates (G5).
"""

from datetime import date

from pydantic import BaseModel, ConfigDict

from ai_trainer.domain.cycling_report import CyclingWeekDelta, LongestRide, WeeklyCyclingReport
from ai_trainer.domain.stats import CyclingTotals
from ai_trainer.web.stats.formatting import (
    format_date_label,
    format_duration_parts,
    format_number,
    format_signed_duration_min,
    format_signed_int,
    format_signed_number,
)
from ai_trainer.web.stats.report import (
    ReportAvailabilityView,
    ReportGoalView,
    build_availability_view,
    build_goal_view,
)
from ai_trainer.web.stats.week import (
    ParsedWeekQuery,
    ReportNavUrls,
    build_report_nav_urls,
    week_labels,
)


class CyclingReportTotalsView(BaseModel):
    """Formatted weekly ride totals. `None` is a measure no ride has."""

    model_config = ConfigDict(frozen=True)
    rides: int
    distance_display: str | None
    elevation_display: str | None
    moving_time_hours: int | None
    moving_time_minutes: int | None


class CyclingReportDeltaView(BaseModel):
    """Formatted change from the prior week. `None` is a measure either week lacks."""

    model_config = ConfigDict(frozen=True)
    rides_display: str
    distance_display: str | None
    distance_up: bool
    elevation_display: str | None
    elevation_up: bool
    moving_time_display: str | None


class LongestRideView(BaseModel):
    """Formatted longest ride, with only the measures the ride has."""

    model_config = ConfigDict(frozen=True)
    date_label: str
    distance_display: str | None
    moving_time_hours: int | None
    moving_time_minutes: int | None
    elevation_display: str | None
    avg_watts: int | None
    avg_hr: int | None
    training_load_display: str | None


class CyclingReportViewModel(BaseModel):
    """Template view model for `partials/stats/cycling_report.html`."""

    model_config = ConfigDict(frozen=True)
    query: ParsedWeekQuery
    nav: ReportNavUrls
    start_label: str
    end_label: str
    has_rides: bool = False
    totals: CyclingReportTotalsView | None = None
    availability: ReportAvailabilityView | None = None
    prior_week_delta: CyclingReportDeltaView | None = None
    longest_ride: LongestRideView | None = None
    goals: tuple[ReportGoalView, ...] = ()


def _number(value: float | None) -> str | None:
    return format_number(value) if value is not None else None


def _duration(minutes: int | None) -> tuple[int, int] | tuple[None, None]:
    return format_duration_parts(minutes) if minutes is not None else (None, None)


def _build_totals_view(totals: CyclingTotals) -> CyclingReportTotalsView:
    hours, minutes = _duration(totals.moving_time_min)
    return CyclingReportTotalsView(
        rides=totals.ride_count,
        distance_display=_number(totals.distance_km),
        elevation_display=_number(totals.elevation_m),
        moving_time_hours=hours,
        moving_time_minutes=minutes,
    )


def _build_delta_view(delta: CyclingWeekDelta) -> CyclingReportDeltaView:
    return CyclingReportDeltaView(
        rides_display=format_signed_int(delta.rides),
        distance_display=(
            format_signed_number(delta.distance_km) if delta.distance_km is not None else None
        ),
        distance_up=delta.distance_km is not None and round(delta.distance_km, 1) > 0,
        elevation_display=(
            format_signed_int(delta.elevation_m) if delta.elevation_m is not None else None
        ),
        elevation_up=delta.elevation_m is not None and delta.elevation_m > 0,
        moving_time_display=(
            format_signed_duration_min(delta.moving_time_min)
            if delta.moving_time_min is not None
            else None
        ),
    )


def _build_longest_ride_view(ride: LongestRide, *, today: date) -> LongestRideView:
    hours, minutes = _duration(ride.moving_time_min)
    return LongestRideView(
        date_label=format_date_label(
            ride.occurred_on, spans_years=ride.occurred_on.year != today.year
        ),
        distance_display=_number(ride.distance_km),
        moving_time_hours=hours,
        moving_time_minutes=minutes,
        elevation_display=_number(ride.elevation_m),
        avg_watts=ride.avg_watts,
        avg_hr=ride.avg_hr,
        training_load_display=_number(ride.training_load),
    )


def build_cycling_report_view(
    parsed: ParsedWeekQuery, report: WeeklyCyclingReport | None, *, today: date
) -> CyclingReportViewModel:
    """Builds the template view model for `partials/stats/cycling_report.html`."""
    start_label, end_label = week_labels(parsed.week_start, parsed.week_end, today=today)
    nav = build_report_nav_urls("cycling", parsed)
    if report is None:
        return CyclingReportViewModel(
            query=parsed, nav=nav, start_label=start_label, end_label=end_label
        )
    delta, longest = report.prior_week_delta, report.longest_ride
    return CyclingReportViewModel(
        query=parsed,
        nav=nav,
        start_label=start_label,
        end_label=end_label,
        has_rides=report.totals.sessions > 0,
        totals=_build_totals_view(report.totals),
        availability=build_availability_view(
            report.availability, is_current_week=parsed.is_current_week
        ),
        prior_week_delta=_build_delta_view(delta) if delta is not None else None,
        longest_ride=(
            _build_longest_ride_view(longest, today=today) if longest is not None else None
        ),
        goals=tuple(build_goal_view(goal, today=today) for goal in report.goals),
    )
