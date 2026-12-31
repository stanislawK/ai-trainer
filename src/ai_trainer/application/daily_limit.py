"""A limit per athlete per local day, counted in the process like ADR-0029's windows."""

from datetime import date, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from ai_trainer.application.ports.clock import ClockPort


class DailyLimit:
    """A restart clears it, and nothing is written to the database. The day is the athlete's own,
    from the `Clock` in their timezone. A count from a day that has ended everywhere is dropped on
    the next call, so memory holds about one day's athletes."""

    def __init__(self, *, limit: int, clock: ClockPort) -> None:
        self._limit = limit
        self._clock = clock
        self._counts: dict[UUID, tuple[date, int]] = {}

    def _today(self, timezone: str) -> date:
        now = self._clock.now()
        # No time zone's today is earlier than yesterday in UTC, so an older count is over.
        oldest = now.date() - timedelta(days=1)
        self._counts = {key: value for key, value in self._counts.items() if value[0] >= oldest}
        return now.astimezone(ZoneInfo(timezone)).date()

    def _used(self, user_id: UUID, today: date) -> int:
        day, used = self._counts.get(user_id, (today, 0))
        return used if day == today else 0

    def remaining(self, user_id: UUID, timezone: str) -> int:
        today = self._today(timezone)
        return max(self._limit - self._used(user_id, today), 0)

    def try_take(self, user_id: UUID, timezone: str) -> bool:
        """Counts one, or says the day has none left. It does not await, so no other request runs
        between its check and its count."""
        today = self._today(timezone)
        used = self._used(user_id, today)
        if used >= self._limit:
            return False
        self._counts[user_id] = (today, used + 1)
        return True

    def give_back(self, user_id: UUID, timezone: str) -> None:
        """Uncounts one taken today, for a request that was never sent."""
        today = self._today(timezone)
        self._counts[user_id] = (today, max(self._used(user_id, today) - 1, 0))

    def tracked(self) -> int:
        """How many athletes have a count held: what the sweep keeps small."""
        return len(self._counts)
