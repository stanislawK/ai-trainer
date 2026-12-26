"""Gym statistics range parsing, Chart.js specs, and dashboard view models (F12, #744)."""

from collections.abc import Sequence
from datetime import date, timedelta
from typing import Literal
from urllib.parse import urlencode

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from ai_trainer.domain.stats import GymStats, GymVolumeTotals
from ai_trainer.web.stats.formatting import (
    ISO_DATE_RE,
    format_cardio_duration_parts,
    format_date_label,
    format_distance,
    format_duration_parts,
    format_number,
)

RangePreset = Literal["7d", "30d", "90d"]
RangeKey = Literal["7d", "30d", "90d", "custom"]
RangeErrorCode = Literal["inverted", "malformed", "incomplete", "unknown_range"]
BucketGranularity = Literal["daily", "weekly"]
SportKey = Literal["gym", "cycling"]

_PRESET_MAP: dict[str, RangePreset] = {"7d": "7d", "30d": "30d", "90d": "90d"}
_PRESET_DAYS: dict[RangePreset, int] = {"7d": 7, "30d": 30, "90d": 90}
_DAILY_CUTOFF_DAYS = 14
_MAX_CALENDAR_FILL_WEEKS = 104


class StatsQueryParams(BaseModel):
    """Query parameters accepted at the HTTP boundary for the Statistics tab."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)
    range_raw: str | None = Field(default=None, alias="range")
    from_raw: str | None = Field(default=None, alias="from")
    to_raw: str | None = Field(default=None, alias="to")


class CustomDateRange(BaseModel):
    """Validated inclusive `[from_date, to_date]` custom range."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)
    from_date: date = Field(alias="from")
    to_date: date = Field(alias="to")

    @field_validator("from_date", "to_date", mode="before")
    @classmethod
    def _strict_iso(cls, value: object) -> date:
        if isinstance(value, str) and ISO_DATE_RE.fullmatch(value):
            return date.fromisoformat(value)
        raise ValueError("malformed")

    @model_validator(mode="after")
    def _check_order(self) -> CustomDateRange:
        if self.from_date > self.to_date:
            raise ValueError("inverted")
        return self


class ParsedRangeQuery(BaseModel):
    model_config = ConfigDict(frozen=True)
    active_range: RangeKey
    show_custom: bool
    start_date: date
    end_date: date
    from_value: str
    to_value: str
    error: RangeErrorCode | None = None


class ChartDatasetSpec(BaseModel):
    model_config = ConfigDict(frozen=True)
    key: str
    values: list[int | float]
    style: Literal["primary", "muted"] = "primary"


class StatsNavUrls(BaseModel):
    """Sport- and range-preserving links for the Statistics filter bars."""

    model_config = ConfigDict(frozen=True)
    gym_url: str
    cycling_url: str
    range_7d_url: str
    range_30d_url: str
    range_90d_url: str
    range_custom_url: str


class ChartSpec(BaseModel):
    model_config = ConfigDict(frozen=True)
    type: Literal["bar", "line"]
    labels: list[str]
    unit: str
    order: list[str] = Field(default_factory=list)
    values: Sequence[int | float | None] | None = None
    datasets: list[ChartDatasetSpec] | None = None
    begin_at_zero: bool = True
    integer_ticks: bool = False
    single_accent: bool = False


class StatsCharts(BaseModel):
    model_config = ConfigDict(frozen=True)
    granularity: BucketGranularity
    volume: ChartSpec | None = None
    sessions_sets: ChartSpec | None = None
    cardio: ChartSpec | None = None
    avg_bucket_tonnage_display: str | None = None


class StatsViewModel(BaseModel):
    model_config = ConfigDict(frozen=True)
    query: ParsedRangeQuery
    nav: StatsNavUrls
    range_days: int
    start_label: str
    end_label: str
    charts: StatsCharts
    has_sessions: bool = False
    sessions: int = 0
    sessions_per_week: str | None = None
    sets: int = 0
    reps: int = 0
    tonnage_display: str | None = None
    duration_hours: int | None = None
    duration_minutes: int | None = None
    avg_duration_min: int | None = None
    cardio_distance_display: str | None = None
    cardio_distance_unit: Literal["km", "m"] | None = None
    cardio_duration_hours: int = 0
    cardio_duration_minutes: int = 0
    cardio_duration_seconds: int = 0
    cardio_duration_s: int = 0
    volume_chart_json: dict[str, object] | None = None
    sessions_sets_chart_json: dict[str, object] | None = None
    cardio_chart_json: dict[str, object] | None = None


def parse_sport_query(sport_raw: str | None) -> SportKey:
    """Resolves `sport` query param (`cycling` or fallback to `gym`)."""
    return "cycling" if sport_raw == "cycling" else "gym"


def stats_url(
    *,
    sport: SportKey,
    range_key: RangeKey,
    from_value: str | None = None,
    to_value: str | None = None,
) -> str:
    """Builds a `/stats` URL preserving `sport=cycling` and custom `from`/`to` dates."""
    params: list[tuple[str, str]] = []
    if sport == "cycling":
        params.append(("sport", "cycling"))
    params.append(("range", range_key))
    if range_key == "custom" and from_value and to_value:
        params.append(("from", from_value))
        params.append(("to", to_value))
    return f"/stats?{urlencode(params)}"


def build_stats_nav_urls(sport: SportKey, parsed: ParsedRangeQuery) -> StatsNavUrls:
    """Builds sport-switching and range-switching URLs for the current Statistics view."""
    keep_custom = parsed.active_range == "custom" and parsed.error is None
    from_val = parsed.from_value if keep_custom else None
    to_val = parsed.to_value if keep_custom else None
    return StatsNavUrls(
        gym_url=stats_url(
            sport="gym", range_key=parsed.active_range, from_value=from_val, to_value=to_val
        ),
        cycling_url=stats_url(
            sport="cycling", range_key=parsed.active_range, from_value=from_val, to_value=to_val
        ),
        range_7d_url=stats_url(sport=sport, range_key="7d"),
        range_30d_url=stats_url(sport=sport, range_key="30d"),
        range_90d_url=stats_url(sport=sport, range_key="90d"),
        range_custom_url=stats_url(sport=sport, range_key="custom"),
    )


def _range_result(
    active_range: RangeKey,
    *,
    show_custom: bool,
    window: tuple[date, date],
    values: tuple[str, str] | None = None,
    error: RangeErrorCode | None = None,
) -> ParsedRangeQuery:
    start_date, end_date = window
    from_val, to_val = values or (start_date.isoformat(), end_date.isoformat())
    return ParsedRangeQuery(
        active_range=active_range,
        show_custom=show_custom,
        start_date=start_date,
        end_date=end_date,
        from_value=from_val,
        to_value=to_val,
        error=error,
    )


def _parse_custom_dates(
    *, from_raw: str | None, to_raw: str | None, default_window: tuple[date, date]
) -> ParsedRangeQuery:
    from_text, to_text = (from_raw or "").strip(), (to_raw or "").strip()
    if from_text and to_text:
        try:
            validated = CustomDateRange.model_validate({"from": from_text, "to": to_text})
            return _range_result(
                "custom", show_custom=True, window=(validated.from_date, validated.to_date)
            )
        except ValidationError as exc:
            inverted = any("inverted" in str(err.get("msg", "")) for err in exc.errors())
            code: RangeErrorCode = "inverted" if inverted else "malformed"
    else:
        code = "incomplete"
    return _range_result(
        "custom", show_custom=True, window=default_window, values=(from_text, to_text), error=code
    )


def parse_range_query(
    *,
    range_raw: str | None = None,
    from_raw: str | None = None,
    to_raw: str | None = None,
    today: date,
) -> ParsedRangeQuery:
    """Resolves preset (`7d`/`30d`/`90d`) or `custom` range params against `today`."""
    default_window = (today - timedelta(days=_PRESET_DAYS["30d"] - 1), today)
    if range_raw is not None:
        preset = _PRESET_MAP.get(range_raw)
        if preset is not None:
            window = (today - timedelta(days=_PRESET_DAYS[preset] - 1), today)
            return _range_result(preset, show_custom=False, window=window)
        if range_raw != "custom":
            return _range_result(
                "custom", show_custom=True, window=default_window, error="unknown_range"
            )
    if from_raw is None and to_raw is None:
        show_custom = range_raw == "custom"
        return _range_result(
            "custom" if show_custom else "30d", show_custom=show_custom, window=default_window
        )
    return _parse_custom_dates(from_raw=from_raw, to_raw=to_raw, default_window=default_window)


def _bucket_series(stats: GymStats) -> tuple[BucketGranularity, list[tuple[date, GymVolumeTotals]]]:
    range_days = (stats.end_date - stats.start_date).days + 1
    if range_days <= _DAILY_CUTOFF_DAYS:
        by_day = {bucket.bucket_start: bucket.totals for bucket in stats.daily}
        return "daily", [
            (day := stats.start_date + timedelta(days=offset), by_day.get(day, GymVolumeTotals()))
            for offset in range(range_days)
        ]
    first_monday = stats.start_date - timedelta(days=stats.start_date.weekday())
    last_monday = stats.end_date - timedelta(days=stats.end_date.weekday())
    week_count = ((last_monday - first_monday).days // 7) + 1
    if week_count <= _MAX_CALENDAR_FILL_WEEKS:
        by_week = {bucket.bucket_start: bucket.totals for bucket in stats.weekly}
        weeks = [first_monday + timedelta(days=7 * offset) for offset in range(week_count)]
        return "weekly", [(week, by_week.get(week, GymVolumeTotals())) for week in weeks]
    return "weekly", [(bucket.bucket_start, bucket.totals) for bucket in stats.weekly]


def _cardio_chart(
    buckets: list[tuple[date, GymVolumeTotals]], totals: GymVolumeTotals, labels: list[str]
) -> ChartSpec | None:
    if totals.cardio_distance_m > 0:
        values = [round(t.cardio_distance_m / 1000, 2) for _, t in buckets]
        return ChartSpec(type="bar", labels=labels, values=values, unit="km")
    if totals.cardio_duration_s > 0:
        values = [round(t.cardio_duration_s / 60, 1) for _, t in buckets]
        return ChartSpec(type="bar", labels=labels, values=values, unit="min")
    return None


def build_chart_specs(stats: GymStats) -> StatsCharts:
    """Builds daily (`<= 14d`) or weekly (`> 14d`) Chart.js payloads from `GymStats`."""
    granularity, buckets = _bucket_series(stats)
    if stats.totals.sessions == 0:
        return StatsCharts(granularity=granularity)
    labels = [
        format_date_label(day, spans_years=stats.start_date.year != stats.end_date.year)
        for day, _ in buckets
    ]
    volume: ChartSpec | None = None
    avg_bucket_tonnage_display: str | None = None
    if stats.totals.tonnage_kg > 0:
        volume = ChartSpec(
            type="bar",
            labels=labels,
            values=[round(t.tonnage_kg, 1) for _, t in buckets],
            unit="kg",
        )
        avg_bucket_tonnage_display = format_number(stats.totals.tonnage_kg / len(buckets))
    sessions_sets = ChartSpec(
        type="line",
        labels=labels,
        unit="",
        datasets=[
            ChartDatasetSpec(key="sets", values=[t.sets for _, t in buckets]),
            ChartDatasetSpec(
                key="sessions", values=[t.sessions for _, t in buckets], style="muted"
            ),
        ],
        begin_at_zero=True,
        integer_ticks=True,
        single_accent=True,
    )
    return StatsCharts(
        granularity=granularity,
        volume=volume,
        sessions_sets=sessions_sets,
        cardio=_cardio_chart(buckets, stats.totals, labels),
        avg_bucket_tonnage_display=avg_bucket_tonnage_display,
    )


def _dump_chart(spec: ChartSpec | None) -> dict[str, object] | None:
    return spec.model_dump(exclude_none=True) if spec is not None else None


def build_stats_view(parsed: ParsedRangeQuery, stats: GymStats | None) -> StatsViewModel:
    """Builds the template view model for `partials/stats/dashboard.html`."""
    range_days = (parsed.end_date - parsed.start_date).days + 1
    spans_years = parsed.start_date.year != parsed.end_date.year
    start_label = format_date_label(parsed.start_date, spans_years=spans_years)
    end_label = format_date_label(parsed.end_date, spans_years=spans_years)
    nav = build_stats_nav_urls("gym", parsed)
    if stats is None:
        granularity: BucketGranularity = "daily" if range_days <= _DAILY_CUTOFF_DAYS else "weekly"
        return StatsViewModel(
            query=parsed,
            nav=nav,
            range_days=range_days,
            start_label=start_label,
            end_label=end_label,
            charts=StatsCharts(granularity=granularity),
        )
    totals = stats.totals
    charts = build_chart_specs(stats)
    dur_h, dur_m = (
        format_duration_parts(totals.duration_min) if totals.duration_min > 0 else (None, None)
    )
    dist, dist_unit = (
        format_distance(totals.cardio_distance_m) if totals.cardio_distance_m > 0 else (None, None)
    )
    c_h, c_m, c_s = format_cardio_duration_parts(totals.cardio_duration_s)
    return StatsViewModel(
        query=parsed,
        nav=nav,
        range_days=range_days,
        start_label=start_label,
        end_label=end_label,
        charts=charts,
        has_sessions=totals.sessions > 0,
        sessions=totals.sessions,
        sessions_per_week=f"{totals.sessions * 7 / range_days:.1f}" if range_days >= 7 else None,
        sets=totals.sets,
        reps=totals.reps,
        tonnage_display=format_number(totals.tonnage_kg) if totals.tonnage_kg > 0 else None,
        duration_hours=dur_h,
        duration_minutes=dur_m,
        avg_duration_min=(
            round(totals.duration_min / totals.sessions) if totals.duration_min > 0 else None
        ),
        cardio_distance_display=dist,
        cardio_distance_unit=dist_unit,
        cardio_duration_hours=c_h,
        cardio_duration_minutes=c_m,
        cardio_duration_seconds=c_s,
        cardio_duration_s=totals.cardio_duration_s,
        volume_chart_json=_dump_chart(charts.volume),
        sessions_sets_chart_json=_dump_chart(charts.sessions_sets),
        cardio_chart_json=_dump_chart(charts.cardio),
    )
