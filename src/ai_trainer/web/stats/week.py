"""Week query, labels and navigation shared by every sport's Weekly Report (#745, #945)."""

from contextlib import suppress
from datetime import date, timedelta
from typing import Literal
from urllib.parse import urlencode

from pydantic import BaseModel, ConfigDict

from ai_trainer.web.stats.dashboard import SportKey
from ai_trainer.web.stats.formatting import ISO_DATE_RE, format_date_label, monday_of

WeekErrorCode = Literal["future", "malformed"]

_WEEK = timedelta(days=7)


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


class ReportNavUrls(BaseModel):
    """Links of the Weekly Report: switching sport keeps the week, changing week the sport."""

    model_config = ConfigDict(frozen=True)
    gym_url: str
    cycling_url: str
    previous_week_url: str
    next_week_url: str | None
    current_week_url: str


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
        prev_week=(week_start - _WEEK).isoformat(),
        next_week=None if is_current else (week_start + _WEEK).isoformat(),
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
    # The first week a `date` can hold has no week before it to link to or compare with.
    if parsed_date is None or parsed_date < date.min + _WEEK:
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


def week_labels(week_start: date, week_end: date, *, today: date) -> tuple[str, str]:
    """First and last day of the week, with years only when they aren't all this year."""
    spans_years = week_start.year != week_end.year or week_start.year != today.year
    return (
        format_date_label(week_start, spans_years=spans_years),
        format_date_label(week_end, spans_years=spans_years),
    )


def report_url(sport: SportKey, week: str | None = None) -> str:
    """Builds a Weekly Report URL. Gym is the default sport, so its URLs don't name it."""
    params = [("tab", "report")]
    if sport == "cycling":
        params.append(("sport", sport))
    if week is not None:
        params.append(("week", week))
    return f"/stats?{urlencode(params)}"


def build_report_nav_urls(sport: SportKey, parsed: ParsedWeekQuery) -> ReportNavUrls:
    """Builds sport-switching and week-stepping URLs for the shown report."""
    week = parsed.week_start.isoformat()
    return ReportNavUrls(
        gym_url=report_url("gym", week),
        cycling_url=report_url("cycling", week),
        previous_week_url=report_url(sport, parsed.prev_week),
        next_week_url=report_url(sport, parsed.next_week) if parsed.next_week else None,
        current_week_url=report_url(sport),
    )
