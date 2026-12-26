"""Weekly gym report query service (PRD-0014 B6, F5, #743)."""

from datetime import date, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ai_trainer.application.ports.clock import ClockPort
from ai_trainer.application.ports.gym_history import GymSessionRangeReaderPort
from ai_trainer.application.ports.gym_report import GymReportReaderPort
from ai_trainer.domain.report import WeeklyGymReport, build_weekly_gym_report


def _zone(name: str) -> ZoneInfo:
    """The athlete's zone, UTC when the stored name is unknown (ADR-0014)."""
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError, ValueError:
        return ZoneInfo("UTC")


def _monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def resolve_report_week(
    clock: ClockPort, *, week_start: date | None, timezone: str
) -> tuple[date, date]:
    """The athlete's local today and the Monday of the reported week, this week by default.

    Raises `ValueError` when `week_start` falls in a future week.
    """
    today_local = clock.now().astimezone(_zone(timezone)).date()
    current_week_start = _monday(today_local)
    target_start = _monday(week_start) if week_start is not None else current_week_start
    if target_start > current_week_start:
        raise ValueError(
            f"week_start ({target_start}) must not be in the future "
            f"relative to current week ({current_week_start})"
        )
    return today_local, target_start


class GymReportService:
    """Builds weekly gym reports with schedule comparison, prior-week delta, and goals."""

    def __init__(
        self,
        session_reader: GymSessionRangeReaderPort,
        report_reader: GymReportReaderPort,
        clock: ClockPort,
    ) -> None:
        self._session_reader = session_reader
        self._report_reader = report_reader
        self._clock = clock

    async def get_weekly_report(
        self,
        user_id: UUID,
        *,
        week_start: date | None = None,
        timezone: str = "UTC",
    ) -> WeeklyGymReport:
        """Returns the weekly gym report for `user_id`."""
        today_local, target_start = resolve_report_week(
            self._clock, week_start=week_start, timezone=timezone
        )
        prior_start = target_start - timedelta(days=7)
        target_end = target_start + timedelta(days=6)
        sessions = await self._session_reader.list_sessions_in_range(
            user_id, start_date=prior_start, end_date=target_end
        )
        schedule = await self._report_reader.get_gym_schedule(user_id)
        goals = await self._report_reader.list_gym_and_general_goals(user_id)
        return build_weekly_gym_report(
            sessions,
            week_start=target_start,
            today_local=today_local,
            schedule=schedule,
            goals=goals,
        )
