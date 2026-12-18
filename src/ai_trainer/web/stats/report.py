"""Weekly gym report week validation and view model building (PRD-0014 B6, F5, #745)."""

from contextlib import suppress
from datetime import date, timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict

from ai_trainer.domain.goals import GoalKind
from ai_trainer.domain.report import (
    AvailabilityComparison,
    ExerciseHighlight,
    GymWeekDelta,
    ReportGoal,
    WeeklyGymReport,
)
from ai_trainer.domain.stats import GymVolumeTotals
from ai_trainer.web.stats.formatting import (
    ISO_DATE_RE,
    format_cardio_duration_parts,
    format_date_label,
    format_distance,
    format_duration_parts,
    format_number,
    format_signed_cardio_duration,
    format_signed_distance,
    format_signed_duration_min,
    format_signed_int,
    format_signed_number,
    monday_of,
)

WeekErrorCode = Literal["future", "malformed"]
AvailabilityStatusKey = Literal["met", "in_progress", "under", "unscheduled"]
GoalKindTone = Literal["primary", "info", "neutral"]

_GOAL_KIND_TONES: dict[GoalKind, GoalKindTone] = {
    GoalKind.STRENGTH: "primary",
    GoalKind.MUSCLE: "primary",
    GoalKind.ENDURANCE: "info",
    GoalKind.WEIGHT_LOSS: "neutral",
    GoalKind.MOBILITY: "neutral",
    GoalKind.GENERAL_FITNESS: "neutral",
}


class ParsedWeekQuery(BaseModel):
    """Resolved target week and navigation links for the Weekly Report tab."""

    model_config = ConfigDict(frozen=True)
    week_start: date
    week_end: date
    is_current_week: bool
    prev_week: str
    next_week: str | None
    week_value: str
    error: WeekErrorCode | None = None


class ReportAvailabilityView(BaseModel):
    """Formatted schedule comparison against weekly gym availability."""

    model_config = ConfigDict(frozen=True)
    planned_sessions: int | None
    planned_duration_hours: int | None
    planned_duration_minutes: int | None
    completed_sessions: int
    completed_days: int
    completed_duration_hours: int | None
    completed_duration_minutes: int | None
    sessions_delta: int | None
    minutes_delta: int | None
    progress_pct: int | None
    status_key: AvailabilityStatusKey


class ReportTotalsView(BaseModel):
    """Formatted weekly gym volume and cardio totals."""

    model_config = ConfigDict(frozen=True)
    sessions: int = 0
    sets: int = 0
    reps: int = 0
    tonnage_display: str | None = None
    duration_hours: int | None = None
    duration_minutes: int | None = None
    cardio_distance_display: str | None = None
    cardio_distance_unit: Literal["km", "m"] | None = None
    cardio_duration_hours: int = 0
    cardio_duration_minutes: int = 0
    cardio_duration_seconds: int = 0
    cardio_duration_s: int = 0


class ReportDeltaView(BaseModel):
    """Formatted signed deltas relative to the prior week."""

    model_config = ConfigDict(frozen=True)
    sessions: int
    sessions_display: str
    duration_min: int
    duration_display: str | None = None
    sets: int
    sets_display: str
    reps: int
    reps_display: str
    tonnage_display: str | None = None
    cardio_distance_display: str | None = None
    cardio_distance_unit: Literal["km", "m"] | None = None
    cardio_duration_display: str | None = None


class ExerciseHighlightView(BaseModel):
    """Formatted top-exercise highlight row."""

    model_config = ConfigDict(frozen=True)
    name: str
    sessions: int
    sets: int
    reps: int
    tonnage_display: str | None = None
    best_load_display: str | None = None
    cardio_distance_display: str | None = None
    cardio_distance_unit: Literal["km", "m"] | None = None
    cardio_duration_hours: int = 0
    cardio_duration_minutes: int = 0
    cardio_duration_seconds: int = 0
    cardio_duration_s: int = 0


class ReportGoalView(BaseModel):
    """Formatted active goal with kind badge tone and signed countdown."""

    model_config = ConfigDict(frozen=True)
    text: str
    sport_id: str | None
    kind: GoalKind | None
    kind_tone: GoalKindTone | None
    target_date_label: str | None
    days_remaining: int | None
    days_remaining_abs: int | None


class ReportViewModel(BaseModel):
    """Template view model for `partials/stats/report.html`."""

    model_config = ConfigDict(frozen=True)
    query: ParsedWeekQuery
    start_label: str
    end_label: str
    has_sessions: bool = False
    totals: ReportTotalsView | None = None
    availability: ReportAvailabilityView | None = None
    prior_week_delta: ReportDeltaView | None = None
    top_exercises: tuple[ExerciseHighlightView, ...] = ()
    goals: tuple[ReportGoalView, ...] = ()


def _week_result(
    week_start: date,
    *,
    current_week_start: date,
    week_value: str | None = None,
    error: WeekErrorCode | None = None,
) -> ParsedWeekQuery:
    is_current = week_start == current_week_start
    return ParsedWeekQuery(
        week_start=week_start,
        week_end=week_start + timedelta(days=6),
        is_current_week=is_current,
        prev_week=(week_start - timedelta(days=7)).isoformat(),
        next_week=None if is_current else (week_start + timedelta(days=7)).isoformat(),
        week_value=week_value if week_value is not None else week_start.isoformat(),
        error=error,
    )


def parse_week_query(week_raw: str | None, *, today: date) -> ParsedWeekQuery:
    """Validates `week` (`YYYY-MM-DD`) and rejects invalid formats or future weeks."""
    current_week_start = monday_of(today)
    if week_raw is None:
        return _week_result(current_week_start, current_week_start=current_week_start)
    text = week_raw.strip()
    parsed_date: date | None = None
    if ISO_DATE_RE.fullmatch(text):
        with suppress(ValueError):
            parsed_date = date.fromisoformat(text)
    if parsed_date is None:
        return _week_result(
            current_week_start,
            current_week_start=current_week_start,
            week_value=text,
            error="malformed",
        )
    target_start = monday_of(parsed_date)
    if target_start > current_week_start:
        return _week_result(
            current_week_start,
            current_week_start=current_week_start,
            week_value=text,
            error="future",
        )
    return _week_result(target_start, current_week_start=current_week_start)


def _week_labels(week_start: date, week_end: date, *, today: date) -> tuple[str, str]:
    spans_years = week_start.year != week_end.year or week_start.year != today.year
    return (
        format_date_label(week_start, spans_years=spans_years),
        format_date_label(week_end, spans_years=spans_years),
    )


def _availability_status(
    availability: AvailabilityComparison, *, is_current_week: bool
) -> AvailabilityStatusKey:
    if availability.planned_sessions is None:
        return "unscheduled"
    if availability.completed_sessions >= availability.planned_sessions:
        return "met"
    return "in_progress" if is_current_week else "under"


def _build_availability_view(
    availability: AvailabilityComparison, *, is_current_week: bool
) -> ReportAvailabilityView:
    planned_h, planned_m = (
        format_duration_parts(availability.planned_minutes)
        if availability.planned_minutes is not None
        else (None, None)
    )
    completed_h, completed_m = (
        format_duration_parts(availability.completed_duration_min)
        if availability.completed_duration_min > 0
        else (None, None)
    )
    progress_pct = (
        min(100, round(availability.completed_sessions * 100 / availability.planned_sessions))
        if availability.planned_sessions is not None and availability.planned_sessions > 0
        else None
    )
    return ReportAvailabilityView(
        planned_sessions=availability.planned_sessions,
        planned_duration_hours=planned_h,
        planned_duration_minutes=planned_m,
        completed_sessions=availability.completed_sessions,
        completed_days=availability.completed_days,
        completed_duration_hours=completed_h,
        completed_duration_minutes=completed_m,
        sessions_delta=availability.sessions_delta,
        minutes_delta=availability.minutes_delta,
        progress_pct=progress_pct,
        status_key=_availability_status(availability, is_current_week=is_current_week),
    )


def _build_totals_view(totals: GymVolumeTotals) -> ReportTotalsView:
    dur_h, dur_m = (
        format_duration_parts(totals.duration_min) if totals.duration_min > 0 else (None, None)
    )
    dist, dist_unit = (
        format_distance(totals.cardio_distance_m) if totals.cardio_distance_m > 0 else (None, None)
    )
    c_h, c_m, c_s = format_cardio_duration_parts(totals.cardio_duration_s)
    return ReportTotalsView(
        sessions=totals.sessions,
        sets=totals.sets,
        reps=totals.reps,
        tonnage_display=format_number(totals.tonnage_kg) if totals.tonnage_kg > 0 else None,
        duration_hours=dur_h,
        duration_minutes=dur_m,
        cardio_distance_display=dist,
        cardio_distance_unit=dist_unit,
        cardio_duration_hours=c_h,
        cardio_duration_minutes=c_m,
        cardio_duration_seconds=c_s,
        cardio_duration_s=totals.cardio_duration_s,
    )


def _build_delta_view(
    delta: GymWeekDelta | None, totals: GymVolumeTotals
) -> ReportDeltaView | None:
    if delta is None:
        return None
    cardio_dist, cardio_unit = (
        format_signed_distance(delta.cardio_distance_m)
        if totals.cardio_distance_m > 0 or delta.cardio_distance_m != 0
        else (None, None)
    )
    return ReportDeltaView(
        sessions=delta.sessions,
        sessions_display=format_signed_int(delta.sessions),
        duration_min=delta.duration_min,
        duration_display=(
            format_signed_duration_min(delta.duration_min)
            if totals.duration_min > 0 or delta.duration_min != 0
            else None
        ),
        sets=delta.sets,
        sets_display=format_signed_int(delta.sets),
        reps=delta.reps,
        reps_display=format_signed_int(delta.reps),
        tonnage_display=(
            format_signed_number(delta.tonnage_kg)
            if totals.tonnage_kg > 0 or delta.tonnage_kg != 0
            else None
        ),
        cardio_distance_display=cardio_dist,
        cardio_distance_unit=cardio_unit,
        cardio_duration_display=(
            format_signed_cardio_duration(delta.cardio_duration_s)
            if totals.cardio_duration_s > 0 or delta.cardio_duration_s != 0
            else None
        ),
    )


def _build_exercise_highlight(item: ExerciseHighlight) -> ExerciseHighlightView:
    dist, dist_unit = (
        format_distance(item.cardio_distance_m) if item.cardio_distance_m > 0 else (None, None)
    )
    c_h, c_m, c_s = format_cardio_duration_parts(item.cardio_duration_s)
    return ExerciseHighlightView(
        name=item.name,
        sessions=item.sessions,
        sets=item.sets,
        reps=item.reps,
        tonnage_display=format_number(item.tonnage_kg) if item.tonnage_kg > 0 else None,
        best_load_display=format_number(item.best_load_kg)
        if item.best_load_kg is not None
        else None,
        cardio_distance_display=dist,
        cardio_distance_unit=dist_unit,
        cardio_duration_hours=c_h,
        cardio_duration_minutes=c_m,
        cardio_duration_seconds=c_s,
        cardio_duration_s=item.cardio_duration_s,
    )


def _build_goal_view(goal: ReportGoal, *, today: date) -> ReportGoalView:
    target_date_label = (
        format_date_label(goal.target_date, spans_years=goal.target_date.year != today.year)
        if goal.target_date is not None
        else None
    )
    return ReportGoalView(
        text=goal.text,
        sport_id=goal.sport_id,
        kind=goal.kind,
        kind_tone=_GOAL_KIND_TONES[goal.kind] if goal.kind is not None else None,
        target_date_label=target_date_label,
        days_remaining=goal.days_remaining,
        days_remaining_abs=abs(goal.days_remaining) if goal.days_remaining is not None else None,
    )


def build_report_view(
    parsed: ParsedWeekQuery,
    report: WeeklyGymReport | None,
    *,
    today: date,
) -> ReportViewModel:
    """Builds the template view model for `partials/stats/report.html`."""
    if report is None:
        start_label, end_label = _week_labels(parsed.week_start, parsed.week_end, today=today)
        return ReportViewModel(
            query=parsed,
            start_label=start_label,
            end_label=end_label,
        )
    start_label, end_label = _week_labels(report.week_start, report.week_end, today=today)
    return ReportViewModel(
        query=parsed,
        start_label=start_label,
        end_label=end_label,
        has_sessions=report.totals.sessions > 0,
        totals=_build_totals_view(report.totals),
        availability=_build_availability_view(
            report.availability, is_current_week=parsed.is_current_week
        ),
        prior_week_delta=_build_delta_view(report.prior_week_delta, report.totals),
        top_exercises=tuple(_build_exercise_highlight(item) for item in report.top_exercises),
        goals=tuple(_build_goal_view(goal, today=today) for goal in report.goals),
    )
