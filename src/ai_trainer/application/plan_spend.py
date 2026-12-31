"""The limits around a plan's model call (ADR-0043 *Decision* 3, #1077)."""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from uuid import UUID

from ai_trainer.application.daily_limit import DailyLimit
from ai_trainer.application.ports.clock import ClockPort
from ai_trainer.application.ports.llm_gateway import LlmGatewayResult
from ai_trainer.application.ports.plans import PlanDaySpendPort
from ai_trainer.domain.llm_calls import LlmCallOutcome
from ai_trainer.domain.plans import (
    PlanCreditExhaustedError,
    PlanDailyCapReachedError,
    PlanTemporaryError,
)


class PlanSpendGuard:
    """Refuses a call once the athlete's day or the app's budget is used up, and turns a failed
    one into ADR-0043's failure classes. It writes nothing, so plans and drafts stay as they
    were. Calls already in flight may take the day over the cap by their own cost."""

    def __init__(
        self,
        *,
        spend: PlanDaySpendPort,
        clock: ClockPort,
        daily_cap_usd: Decimal,
        athlete_limit: DailyLimit,
    ) -> None:
        self._spend = spend
        self._clock = clock
        self._daily_cap_usd = daily_cap_usd
        self._athlete_limit = athlete_limit

    async def run[T](
        self, user_id: UUID, timezone: str, call: Callable[[], Awaitable[LlmGatewayResult[T]]]
    ) -> T:
        """The output of `call`, which asks the model gateway once, or a `PlanSpendError`.
        `timezone` gives the athlete's local day; the cap's day is UTC."""
        if self._athlete_limit.remaining(user_id, timezone) == 0:
            raise PlanDailyCapReachedError("athlete")
        start = datetime.combine(self._clock.now().astimezone(UTC), time.min, tzinfo=UTC)
        spent = await self._spend.spent_between(start, start + timedelta(days=1))
        if spent >= self._daily_cap_usd:
            raise PlanDailyCapReachedError("app")
        # Other requests ran while the spend was read, so the limit is checked again here.
        if not self._athlete_limit.try_take(user_id, timezone):
            raise PlanDailyCapReachedError("athlete")
        try:
            result = await call()
        except Exception as error:
            raise PlanTemporaryError from error
        if result.output is not None:
            return result.output
        if result.outcome is LlmCallOutcome.RATE_LIMITED:
            # ADR-0029's budget refused it, so nothing was sent.
            self._athlete_limit.give_back(user_id, timezone)
        if result.credit_exhausted:
            raise PlanCreditExhaustedError
        raise PlanTemporaryError
