"""Weekly cycling report query service (PRD-0015 B6, F5, #945)."""

from datetime import date, timedelta
from uuid import UUID

from ai_trainer.application.gym_report import resolve_report_week
from ai_trainer.application.ports.clock import ClockPort
from ai_trainer.application.ports.cycling_history import RideSessionRangeReaderPort
from ai_trainer.application.ports.gym_report import CyclingReportReaderPort
from ai_trainer.domain.cycling_report import WeeklyCyclingReport, build_weekly_cycling_report


class CyclingReportService:
    """Builds weekly cycling reports with schedule comparison, prior-week delta, and goals."""

    def __init__(
        self,
        session_reader: RideSessionRangeReaderPort,
        report_reader: CyclingReportReaderPort,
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
    ) -> WeeklyCyclingReport:
        """Returns the weekly cycling report for `user_id`."""
        today_local, target_start = resolve_report_week(
            self._clock, week_start=week_start, timezone=timezone
        )
        sessions = await self._session_reader.list_sessions_in_range(
            user_id,
            start_date=target_start - timedelta(days=7),
            end_date=target_start + timedelta(days=6),
        )
        schedule = await self._report_reader.get_cycling_schedule(user_id)
        goals = await self._report_reader.list_cycling_goals(user_id)
        return build_weekly_cycling_report(
            sessions,
            week_start=target_start,
            today_local=today_local,
            schedule=schedule,
            goals=goals,
        )
