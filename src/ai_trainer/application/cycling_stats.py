"""Cycling statistics query service (PRD-0015 F12, #943)."""

from datetime import date, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ai_trainer.application.ports.clock import ClockPort
from ai_trainer.application.ports.cycling_history import RideSessionRangeReaderPort
from ai_trainer.domain.stats import CyclingStats, aggregate_cycling_stats

DEFAULT_STATS_RANGE_DAYS = 30


def _zone(name: str) -> ZoneInfo:
    """The athlete's zone, UTC when the stored name is unknown (ADR-0014)."""
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError, ValueError:
        return ZoneInfo("UTC")


class CyclingStatsService:
    """Computes cycling statistics for an athlete over an inclusive date range."""

    def __init__(self, reader: RideSessionRangeReaderPort, clock: ClockPort) -> None:
        self._reader = reader
        self._clock = clock

    async def query(
        self,
        user_id: UUID,
        *,
        start_date: date | None = None,
        end_date: date | None = None,
        timezone: str = "UTC",
    ) -> CyclingStats:
        """Returns cycling totals and daily/weekly buckets for `user_id`.

        When `end_date` is omitted, it defaults to today in `timezone` via `ClockPort`.
        When `start_date` is omitted, it defaults to 29 days before `end_date` (30 days total).
        Raises `ValueError` when the resolved `start_date` is after `end_date`.
        """
        resolved_end = (
            end_date
            if end_date is not None
            else self._clock.now().astimezone(_zone(timezone)).date()
        )
        resolved_start = (
            start_date
            if start_date is not None
            else resolved_end - timedelta(days=DEFAULT_STATS_RANGE_DAYS - 1)
        )
        if resolved_start > resolved_end:
            raise ValueError(
                f"start_date ({resolved_start}) must not be after end_date ({resolved_end})"
            )
        sessions = await self._reader.list_sessions_in_range(
            user_id, start_date=resolved_start, end_date=resolved_end
        )
        return aggregate_cycling_stats(sessions, start_date=resolved_start, end_date=resolved_end)
