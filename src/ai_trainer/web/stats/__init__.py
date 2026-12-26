"""`GET /stats` (PRD-0014/0015 B6, F5, F12, #744, #745, #943, #945): gym and cycling statistics
and weekly report views.

All user-facing strings live in templates (G5).
"""

from typing import Annotated, Literal

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict
from starlette.templating import Jinja2Templates

from ai_trainer.application.cycling_report import CyclingReportService
from ai_trainer.application.cycling_stats import CyclingStatsService
from ai_trainer.application.gym_report import GymReportService
from ai_trainer.application.gym_stats import GymStatsService
from ai_trainer.application.ports.clock import ClockPort
from ai_trainer.domain.users import User
from ai_trainer.web.chat.context import UNPROCESSABLE, is_htmx
from ai_trainer.web.stats.cycling_dashboard import (
    CyclingMetricKey,
    CyclingMetricSeriesView,
    CyclingStatsViewModel,
    build_cycling_stats_view,
)
from ai_trainer.web.stats.cycling_report import (
    CyclingReportViewModel,
    build_cycling_report_view,
)
from ai_trainer.web.stats.dashboard import (
    BucketGranularity,
    ChartDatasetSpec,
    ChartSpec,
    CustomDateRange,
    ParsedRangeQuery,
    RangeErrorCode,
    RangeKey,
    RangePreset,
    SportKey,
    StatsCharts,
    StatsNavUrls,
    StatsQueryParams,
    StatsViewModel,
    build_chart_specs,
    build_stats_nav_urls,
    build_stats_view,
    parse_range_query,
    parse_sport_query,
    stats_url,
)
from ai_trainer.web.stats.formatting import zone_for
from ai_trainer.web.stats.report import (
    AvailabilityStatusKey,
    ExerciseHighlightView,
    GoalKindTone,
    ReportAvailabilityView,
    ReportDeltaView,
    ReportGoalView,
    ReportTotalsView,
    ReportViewModel,
    build_report_view,
)
from ai_trainer.web.stats.week import (
    ParsedWeekQuery,
    ReportNavUrls,
    WeekErrorCode,
    build_report_nav_urls,
    parse_week_query,
)

TabKey = Literal["stats", "report"]

__all__ = [
    "AvailabilityStatusKey",
    "BucketGranularity",
    "ChartDatasetSpec",
    "ChartSpec",
    "CustomDateRange",
    "CyclingMetricKey",
    "CyclingMetricSeriesView",
    "CyclingReportViewModel",
    "CyclingStatsViewModel",
    "ExerciseHighlightView",
    "GoalKindTone",
    "ParsedRangeQuery",
    "ParsedWeekQuery",
    "RangeErrorCode",
    "RangeKey",
    "RangePreset",
    "ReportAvailabilityView",
    "ReportDeltaView",
    "ReportGoalView",
    "ReportNavUrls",
    "ReportQueryParams",
    "ReportTotalsView",
    "ReportViewModel",
    "SportKey",
    "StatsCharts",
    "StatsNavUrls",
    "StatsQueryParams",
    "StatsViewModel",
    "TabKey",
    "WeekErrorCode",
    "build_chart_specs",
    "build_cycling_report_view",
    "build_cycling_stats_view",
    "build_report_nav_urls",
    "build_report_view",
    "build_stats_nav_urls",
    "build_stats_router",
    "build_stats_view",
    "parse_range_query",
    "parse_sport_query",
    "parse_week_query",
    "stats_url",
]


class ReportQueryParams(BaseModel):
    """Query parameters accepted at the HTTP boundary for the Weekly Report tab."""

    model_config = ConfigDict(extra="ignore")
    week: str | None = None


class _StatsHandler:
    def __init__(
        self,
        templates: Jinja2Templates,
        *,
        stats: GymStatsService,
        cycling_stats: CyclingStatsService,
        report: GymReportService,
        cycling_report: CyclingReportService,
        clock: ClockPort,
    ) -> None:
        self._templates = templates
        self._stats = stats
        self._cycling_stats = cycling_stats
        self._report = report
        self._cycling_report = cycling_report
        self._clock = clock

    async def render_dashboard(
        self,
        request: Request,
        user: User,
        *,
        sport_raw: str | None,
        range_raw: str | None,
        from_raw: str | None,
        to_raw: str | None,
    ) -> HTMLResponse:
        query = StatsQueryParams.model_validate(
            {"range": range_raw, "from": from_raw, "to": to_raw}
        )
        today = self._clock.now().astimezone(zone_for(user.timezone)).date()
        parsed = parse_range_query(
            range_raw=query.range_raw, from_raw=query.from_raw, to_raw=query.to_raw, today=today
        )
        active_sport = parse_sport_query(sport_raw)
        if active_sport == "cycling":
            cycling_stats = (
                await self._cycling_stats.query(
                    user.id,
                    start_date=parsed.start_date,
                    end_date=parsed.end_date,
                    timezone=user.timezone,
                )
                if parsed.error is None
                else None
            )
            return self._html_response(
                request,
                partial="partials/stats/cycling_dashboard.html",
                context={
                    "vm": build_cycling_stats_view(parsed, cycling_stats),
                    "active_tab": "stats",
                    "active_sport": "cycling",
                },
                has_error=parsed.error is not None,
            )
        gym_stats = (
            await self._stats.query(
                user.id,
                start_date=parsed.start_date,
                end_date=parsed.end_date,
                timezone=user.timezone,
            )
            if parsed.error is None
            else None
        )
        return self._html_response(
            request,
            partial="partials/stats/dashboard.html",
            context={
                "vm": build_stats_view(parsed, gym_stats),
                "active_tab": "stats",
                "active_sport": "gym",
            },
            has_error=parsed.error is not None,
        )

    async def render_report(
        self,
        request: Request,
        user: User,
        *,
        sport_raw: str | None,
        week_raw: str | None,
    ) -> HTMLResponse:
        query = ReportQueryParams.model_validate({"week": week_raw})
        today = self._clock.now().astimezone(zone_for(user.timezone)).date()
        parsed = parse_week_query(query.week, today=today)
        if parse_sport_query(sport_raw) == "cycling":
            cycling_report = (
                await self._cycling_report.get_weekly_report(
                    user.id, week_start=parsed.week_start, timezone=user.timezone
                )
                if parsed.error is None
                else None
            )
            return self._html_response(
                request,
                partial="partials/stats/cycling_report.html",
                context={
                    "vm": build_cycling_report_view(parsed, cycling_report, today=today),
                    "active_tab": "report",
                    "active_sport": "cycling",
                },
                has_error=parsed.error is not None,
            )
        weekly_report = (
            await self._report.get_weekly_report(
                user.id, week_start=parsed.week_start, timezone=user.timezone
            )
            if parsed.error is None
            else None
        )
        return self._html_response(
            request,
            partial="partials/stats/report.html",
            context={
                "vm": build_report_view(parsed, weekly_report, today=today),
                "active_tab": "report",
                "active_sport": "gym",
            },
            has_error=parsed.error is not None,
        )

    def _html_response(
        self,
        request: Request,
        *,
        partial: str,
        context: dict[str, object],
        has_error: bool,
    ) -> HTMLResponse:
        template = partial if is_htmx(request) else "pages/stats/index.html"
        status = UNPROCESSABLE if has_error else 200
        response = self._templates.TemplateResponse(request, template, context, status_code=status)
        if has_error:
            response.headers["HX-Push-Url"] = "false"
        return response


def build_stats_router(
    templates: Jinja2Templates,
    *,
    stats: GymStatsService,
    cycling_stats: CyclingStatsService,
    report: GymReportService,
    cycling_report: CyclingReportService,
    clock: ClockPort,
) -> APIRouter:
    """Builds the `GET /stats` router serving gym/cycling statistics and weekly report tabs."""
    handler = _StatsHandler(
        templates,
        stats=stats,
        cycling_stats=cycling_stats,
        report=report,
        cycling_report=cycling_report,
        clock=clock,
    )
    router = APIRouter()

    @router.get("/stats", response_class=HTMLResponse)
    async def stats_index(
        request: Request,
        *,
        tab: Annotated[TabKey, Query()] = "stats",
        sport: Annotated[str | None, Query()] = None,
        range_raw: Annotated[str | None, Query(alias="range")] = None,
        from_raw: Annotated[str | None, Query(alias="from")] = None,
        to_raw: Annotated[str | None, Query(alias="to")] = None,
        week: Annotated[str | None, Query()] = None,
    ) -> HTMLResponse:
        user: User = request.state.user
        if tab == "report":
            return await handler.render_report(request, user, sport_raw=sport, week_raw=week)
        return await handler.render_dashboard(
            request,
            user,
            sport_raw=sport,
            range_raw=range_raw,
            from_raw=from_raw,
            to_raw=to_raw,
        )

    return router
