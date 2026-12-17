"""`GET /stats` (PRD-0014 F12, #744): gym volume statistics view with preset/custom ranges
and Chart.js series. All user-facing strings live in templates (G5)."""

import re
from datetime import date, timedelta
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator
from starlette.templating import Jinja2Templates

from ai_trainer.application.gym_stats import GymStatsService
from ai_trainer.application.ports.clock import ClockPort
from ai_trainer.domain.stats import GymStats, GymVolumeTotals
from ai_trainer.domain.users import User
from ai_trainer.web.chat.context import UNPROCESSABLE, is_htmx

RangePreset = Literal["7d", "30d", "90d"]
RangeKey = Literal["7d", "30d", "90d", "custom"]
RangeErrorCode = Literal["inverted", "malformed", "incomplete", "unknown_range"]
BucketGranularity = Literal["daily", "weekly"]

_PRESET_MAP: dict[str, RangePreset] = {"7d": "7d", "30d": "30d", "90d": "90d"}
_PRESET_DAYS: dict[RangePreset, int] = {"7d": 7, "30d": 30, "90d": 90}
_DAILY_CUTOFF_DAYS = 14
_MAX_CALENDAR_FILL_WEEKS = 104
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _zone(name: str) -> ZoneInfo:
    """The athlete's zone, UTC when the stored name is unknown (ADR-0014)."""
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError, ValueError:
        return ZoneInfo("UTC")


class StatsQueryParams(BaseModel):
    """Query parameters accepted at the HTTP boundary for `GET /stats`."""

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
        if isinstance(value, str) and _ISO_DATE_RE.fullmatch(value):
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


class ChartSpec(BaseModel):
    model_config = ConfigDict(frozen=True)
    type: Literal["bar", "line"]
    labels: list[str]
    unit: str
    order: list[str] = Field(default_factory=list)
    values: list[int | float] | None = None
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


def _format_number(value: float) -> str:
    rounded = round(value, 1)
    if rounded.is_integer():
        return f"{int(rounded):,}".replace(",", " ")
    return f"{rounded:,.1f}".replace(",", " ")


def _format_distance(meters: float) -> tuple[str, Literal["km", "m"]]:
    if meters >= 1000:
        km = round(meters / 1000, 2)
        return f"{km:,.2f}".rstrip("0").rstrip(".").replace(",", " "), "km"
    return f"{round(meters):,}".replace(",", " "), "m"


def _format_date_label(day: date, *, spans_years: bool) -> str:
    return f"{day.day} {day.strftime('%b %Y' if spans_years else '%b')}"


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
        _format_date_label(day, spans_years=stats.start_date.year != stats.end_date.year)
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
        avg_bucket_tonnage_display = _format_number(stats.totals.tonnage_kg / len(buckets))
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
    start_label = _format_date_label(parsed.start_date, spans_years=spans_years)
    end_label = _format_date_label(parsed.end_date, spans_years=spans_years)
    if stats is None:
        granularity: BucketGranularity = "daily" if range_days <= _DAILY_CUTOFF_DAYS else "weekly"
        return StatsViewModel(
            query=parsed,
            range_days=range_days,
            start_label=start_label,
            end_label=end_label,
            charts=StatsCharts(granularity=granularity),
        )
    totals = stats.totals
    charts = build_chart_specs(stats)
    dur_h, dur_m = divmod(totals.duration_min, 60) if totals.duration_min > 0 else (None, None)
    dist, dist_unit = (
        _format_distance(totals.cardio_distance_m) if totals.cardio_distance_m > 0 else (None, None)
    )
    c_h, c_rem = divmod(totals.cardio_duration_s, 3600)
    c_m, c_s = divmod(c_rem, 60)
    return StatsViewModel(
        query=parsed,
        range_days=range_days,
        start_label=start_label,
        end_label=end_label,
        charts=charts,
        has_sessions=totals.sessions > 0,
        sessions=totals.sessions,
        sessions_per_week=f"{totals.sessions * 7 / range_days:.1f}" if range_days >= 7 else None,
        sets=totals.sets,
        reps=totals.reps,
        tonnage_display=_format_number(totals.tonnage_kg) if totals.tonnage_kg > 0 else None,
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


def build_stats_router(
    templates: Jinja2Templates, *, stats: GymStatsService, clock: ClockPort
) -> APIRouter:
    router = APIRouter()

    @router.get("/stats", response_class=HTMLResponse)
    async def stats_index(
        request: Request,
        range_raw: Annotated[str | None, Query(alias="range")] = None,
        from_raw: Annotated[str | None, Query(alias="from")] = None,
        to_raw: Annotated[str | None, Query(alias="to")] = None,
    ) -> HTMLResponse:
        user: User = request.state.user
        query = StatsQueryParams.model_validate(
            {"range": range_raw, "from": from_raw, "to": to_raw}
        )
        today = clock.now().astimezone(_zone(user.timezone)).date()
        parsed = parse_range_query(
            range_raw=query.range_raw, from_raw=query.from_raw, to_raw=query.to_raw, today=today
        )
        gym_stats = (
            await stats.query(
                user.id,
                start_date=parsed.start_date,
                end_date=parsed.end_date,
                timezone=user.timezone,
            )
            if parsed.error is None
            else None
        )
        template = "partials/stats/dashboard.html" if is_htmx(request) else "pages/stats/index.html"
        status = UNPROCESSABLE if parsed.error is not None else 200
        response = templates.TemplateResponse(
            request, template, {"vm": build_stats_view(parsed, gym_stats)}, status_code=status
        )
        if parsed.error is not None:
            response.headers["HX-Push-Url"] = "false"
        return response

    return router
