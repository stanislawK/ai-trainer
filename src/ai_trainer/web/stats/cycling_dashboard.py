"""Cycling statistics Chart.js specs and dashboard view models (PRD-0015 F12, #943).

All user-facing strings live in templates (G5).
"""

from datetime import date, timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict

from ai_trainer.domain.stats import CyclingStats, CyclingTotals
from ai_trainer.web.stats.dashboard import (
    BucketGranularity,
    ChartSpec,
    ParsedRangeQuery,
    StatsNavUrls,
    build_stats_nav_urls,
)
from ai_trainer.web.stats.formatting import (
    format_date_label,
    format_duration_parts,
    format_number,
    monday_of,
)

CyclingMetricKey = Literal["dist", "time", "climb", "power", "hr", "load"]

_DAILY_CUTOFF_DAYS = 14
_MAX_CALENDAR_FILL_WEEKS = 104


class CyclingMetricSeriesView(BaseModel):
    """One switchable metric tab in the cycling Chart.js card."""

    model_config = ConfigDict(frozen=True)
    key: CyclingMetricKey
    has_data: bool
    logged_rides: int
    total_rides: int
    avg_display: str | None = None
    chart_json: dict[str, object] | None = None


class CyclingStatsViewModel(BaseModel):
    """Template view model for `partials/stats/cycling_dashboard.html`."""

    model_config = ConfigDict(frozen=True)
    query: ParsedRangeQuery
    nav: StatsNavUrls
    range_days: int
    start_label: str
    end_label: str
    granularity: BucketGranularity
    has_rides: bool = False
    sessions: int = 0
    rides: int = 0
    rides_per_week: str | None = None
    distance_display: str | None = None
    avg_distance_display: str | None = None
    moving_time_hours: int | None = None
    moving_time_minutes: int | None = None
    avg_moving_time_min: int | None = None
    elevation_display: str | None = None
    avg_elevation_display: str | None = None
    avg_power_display: str | None = None
    power_rides: int = 0
    avg_hr_display: str | None = None
    hr_rides: int = 0
    training_load_display: str | None = None
    load_rides: int = 0
    default_metric: CyclingMetricKey = "dist"
    metrics: tuple[CyclingMetricSeriesView, ...] = ()


def _bucket_series(
    stats: CyclingStats,
) -> tuple[BucketGranularity, list[tuple[date, CyclingTotals]]]:
    range_days = (stats.end_date - stats.start_date).days + 1
    if range_days <= _DAILY_CUTOFF_DAYS:
        by_day = {bucket.bucket_start: bucket.totals for bucket in stats.daily}
        return "daily", [
            (day := stats.start_date + timedelta(days=offset), by_day.get(day, CyclingTotals()))
            for offset in range(range_days)
        ]
    first_monday = monday_of(stats.start_date)
    last_monday = monday_of(stats.end_date)
    week_count = ((last_monday - first_monday).days // 7) + 1
    if week_count <= _MAX_CALENDAR_FILL_WEEKS:
        by_week = {bucket.bucket_start: bucket.totals for bucket in stats.weekly}
        weeks = [first_monday + timedelta(days=7 * offset) for offset in range(week_count)]
        return "weekly", [(week, by_week.get(week, CyclingTotals())) for week in weeks]
    return "weekly", [(bucket.bucket_start, bucket.totals) for bucket in stats.weekly]


def _series_view(
    key: CyclingMetricKey,
    *,
    has_data: bool,
    logged_rides: int,
    total_rides: int,
    avg_display: str | None,
    labels: list[str],
    values: list[int | float | None],
    unit: str,
    integer_ticks: bool = False,
) -> CyclingMetricSeriesView:
    if not has_data:
        return CyclingMetricSeriesView(
            key=key,
            has_data=False,
            logged_rides=0,
            total_rides=total_rides,
        )
    spec = ChartSpec(
        type="bar",
        labels=labels,
        values=values,
        unit=unit,
        integer_ticks=integer_ticks,
    )
    return CyclingMetricSeriesView(
        key=key,
        has_data=True,
        logged_rides=logged_rides,
        total_rides=total_rides,
        avg_display=avg_display,
        chart_json=spec.model_dump(exclude_none=True),
    )


def _build_metrics(
    stats: CyclingStats,
    buckets: list[tuple[date, CyclingTotals]],
    *,
    total_rides: int,
) -> tuple[CyclingMetricSeriesView, ...]:
    totals = stats.totals
    spans_years = stats.start_date.year != stats.end_date.year
    labels = [format_date_label(day, spans_years=spans_years) for day, _ in buckets]
    bucket_count = len(buckets)
    return (
        _series_view(
            "dist",
            has_data=totals.distance_km is not None,
            logged_rides=totals.distance_rides,
            total_rides=total_rides,
            avg_display=(
                format_number(totals.distance_km / bucket_count)
                if totals.distance_km is not None
                else None
            ),
            labels=labels,
            values=[
                round(t.distance_km, 1) if t.distance_km is not None else None for _, t in buckets
            ],
            unit="km",
        ),
        _series_view(
            "time",
            has_data=totals.moving_time_min is not None,
            logged_rides=totals.moving_time_rides,
            total_rides=total_rides,
            avg_display=(
                format_number(round(totals.moving_time_min / bucket_count))
                if totals.moving_time_min is not None
                else None
            ),
            labels=labels,
            values=[t.moving_time_min for _, t in buckets],
            unit="min",
            integer_ticks=True,
        ),
        _series_view(
            "climb",
            has_data=totals.elevation_m is not None,
            logged_rides=totals.elevation_rides,
            total_rides=total_rides,
            avg_display=(
                format_number(round(totals.elevation_m / bucket_count))
                if totals.elevation_m is not None
                else None
            ),
            labels=labels,
            values=[t.elevation_m for _, t in buckets],
            unit="m",
            integer_ticks=True,
        ),
        _series_view(
            "power",
            has_data=totals.avg_watts is not None,
            logged_rides=totals.power_rides,
            total_rides=total_rides,
            avg_display=(
                format_number(round(totals.avg_watts)) if totals.avg_watts is not None else None
            ),
            labels=labels,
            values=[round(t.avg_watts) if t.avg_watts is not None else None for _, t in buckets],
            unit="W",
            integer_ticks=True,
        ),
        _series_view(
            "hr",
            has_data=totals.avg_hr is not None,
            logged_rides=totals.hr_rides,
            total_rides=total_rides,
            avg_display=(
                format_number(round(totals.avg_hr)) if totals.avg_hr is not None else None
            ),
            labels=labels,
            values=[round(t.avg_hr) if t.avg_hr is not None else None for _, t in buckets],
            unit="bpm",
            integer_ticks=True,
        ),
        _series_view(
            "load",
            has_data=totals.training_load is not None,
            logged_rides=totals.load_rides,
            total_rides=total_rides,
            avg_display=(
                format_number(totals.training_load / bucket_count)
                if totals.training_load is not None
                else None
            ),
            labels=labels,
            values=[
                round(t.training_load, 1) if t.training_load is not None else None
                for _, t in buckets
            ],
            unit="",
        ),
    )


def build_cycling_stats_view(
    parsed: ParsedRangeQuery, stats: CyclingStats | None
) -> CyclingStatsViewModel:
    """Builds the template view model for `partials/stats/cycling_dashboard.html`."""
    range_days = (parsed.end_date - parsed.start_date).days + 1
    spans_years = parsed.start_date.year != parsed.end_date.year
    start_label = format_date_label(parsed.start_date, spans_years=spans_years)
    end_label = format_date_label(parsed.end_date, spans_years=spans_years)
    nav = build_stats_nav_urls("cycling", parsed)
    if stats is None or stats.totals.sessions == 0:
        granularity: BucketGranularity = "daily" if range_days <= _DAILY_CUTOFF_DAYS else "weekly"
        return CyclingStatsViewModel(
            query=parsed,
            nav=nav,
            range_days=range_days,
            start_label=start_label,
            end_label=end_label,
            granularity=granularity,
        )
    totals = stats.totals
    total_rides = max(totals.rides, totals.sessions)
    granularity, buckets = _bucket_series(stats)
    metrics = _build_metrics(stats, buckets, total_rides=total_rides)
    default_metric: CyclingMetricKey = next(
        (m.key for m in metrics if m.has_data),
        "dist",
    )
    time_h, time_m = (
        format_duration_parts(totals.moving_time_min)
        if totals.moving_time_min is not None
        else (None, None)
    )
    return CyclingStatsViewModel(
        query=parsed,
        nav=nav,
        range_days=range_days,
        start_label=start_label,
        end_label=end_label,
        granularity=granularity,
        has_rides=True,
        sessions=totals.sessions,
        rides=total_rides,
        rides_per_week=f"{total_rides * 7 / range_days:.1f}" if range_days >= 7 else None,
        distance_display=(
            format_number(totals.distance_km) if totals.distance_km is not None else None
        ),
        avg_distance_display=(
            format_number(totals.distance_km / totals.distance_rides)
            if totals.distance_km is not None and totals.distance_rides > 0
            else None
        ),
        moving_time_hours=time_h,
        moving_time_minutes=time_m,
        avg_moving_time_min=(
            round(totals.moving_time_min / totals.moving_time_rides)
            if totals.moving_time_min is not None and totals.moving_time_rides > 0
            else None
        ),
        elevation_display=(
            format_number(totals.elevation_m) if totals.elevation_m is not None else None
        ),
        avg_elevation_display=(
            format_number(round(totals.elevation_m / totals.elevation_rides))
            if totals.elevation_m is not None and totals.elevation_rides > 0
            else None
        ),
        avg_power_display=(
            format_number(round(totals.avg_watts)) if totals.avg_watts is not None else None
        ),
        power_rides=totals.power_rides,
        avg_hr_display=(format_number(round(totals.avg_hr)) if totals.avg_hr is not None else None),
        hr_rides=totals.hr_rides,
        training_load_display=(
            format_number(totals.training_load) if totals.training_load is not None else None
        ),
        load_rides=totals.load_rides,
        default_metric=default_metric,
        metrics=metrics,
    )
