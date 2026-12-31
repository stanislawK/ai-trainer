"""The limits around a plan's model call (ADR-0043 *Decision* 3, PRD 0019 B59, #1077)."""

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from pydantic_ai.exceptions import ModelHTTPError

from ai_trainer.application.daily_limit import DailyLimit
from ai_trainer.application.plan_spend import PlanSpendGuard
from ai_trainer.domain.plans import (
    PlanCreditExhaustedError,
    PlanDailyCapReachedError,
    PlanTemporaryError,
)
from ai_trainer.llm.provider_errors import is_credit_exhausted

_ZONE = "Europe/Warsaw"
_ADA, _BOB = uuid4(), uuid4()


class _Clock:
    def __init__(self, now: datetime) -> None:
        self.current = now

    def now(self) -> datetime:
        return self.current


class _Spend:
    def __init__(self, spent: str = "0") -> None:
        self.spent = Decimal(spent)
        self.asked: list[tuple[datetime, datetime]] = []

    async def spent_between(self, start: datetime, end: datetime) -> Decimal:
        self.asked.append((start, end))
        # As the database read does, it lets another request run.
        await asyncio.sleep(0)
        return self.spent


class _Generator:
    """The model call, which returns a title or fails with `error`."""

    def __init__(self, error: BaseException | None = None) -> None:
        self.error = error
        self.calls = 0

    async def __call__(self) -> str:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return "First 8 weeks"


class _Setup:
    def __init__(self, *, spent: str = "0", limit: int = 10) -> None:
        # 23:30 on 5 January in Warsaw.
        self.clock = _Clock(datetime(2027, 1, 5, 22, 30, tzinfo=UTC))
        self.spend = _Spend(spent)
        self.guard = PlanSpendGuard(
            spend=self.spend,
            clock=self.clock,
            daily_cap_usd=Decimal("0.50"),
            athlete_limit=DailyLimit(limit=limit, clock=self.clock),
            is_credit_exhausted=is_credit_exhausted,
        )

    async def run(self, call: _Generator, user_id: UUID = _ADA) -> str:
        return await self.guard.run(user_id, _ZONE, call)


async def test_a_call_under_the_cap_returns_its_result() -> None:
    setup = _Setup(spent="0.49")

    assert await setup.run(_Generator()) == "First 8 weeks"

    day = datetime(2027, 1, 5, tzinfo=UTC)
    assert setup.spend.asked == [(day, day + timedelta(days=1))]


@pytest.mark.parametrize("spent", ["0.50", "0.51"])
async def test_day_at_cap_raises_daily_cap_reached_without_calling(spent: str) -> None:
    setup = _Setup(spent=spent, limit=1)
    call = _Generator()

    with pytest.raises(PlanDailyCapReachedError) as raised:
        await setup.run(call)

    assert (raised.value.code, raised.value.scope) == ("daily_cap_reached", "app")
    assert call.calls == 0
    # A refused request isn't one of the athlete's.
    setup.spend.spent = Decimal(0)
    assert await setup.run(call) == "First 8 weeks"


async def test_an_athletes_limit_is_their_own_and_ends_at_local_midnight() -> None:
    setup = _Setup(limit=2)
    call = _Generator()
    await setup.run(call)
    await setup.run(call)

    with pytest.raises(PlanDailyCapReachedError) as raised:
        await setup.run(call)

    assert (raised.value.code, raised.value.scope) == ("daily_cap_reached", "athlete")
    assert call.calls == 2
    await setup.run(call, _BOB)
    # Midnight in Warsaw, 23:00 UTC of the same UTC day.
    setup.clock.current += timedelta(minutes=30)
    await setup.run(call)
    assert call.calls == 4


async def test_two_requests_at_once_share_the_last_one_left() -> None:
    setup = _Setup(limit=1)
    call = _Generator()

    results = await asyncio.gather(setup.run(call), setup.run(call), return_exceptions=True)

    assert call.calls == 1
    assert [type(r) for r in results if not isinstance(r, str)] == [PlanDailyCapReachedError]


async def test_http_402_raises_provider_credit_exhausted() -> None:
    error = ModelHTTPError(status_code=402, model_name="m")

    with pytest.raises(PlanCreditExhaustedError) as raised:
        await _Setup().run(_Generator(error))

    assert raised.value.code == "provider_credit_exhausted"
    assert raised.value.__cause__ is error


@pytest.mark.parametrize(
    "error",
    [ModelHTTPError(status_code=503, model_name="m"), TimeoutError(), ValueError("bad output")],
    ids=["http-503", "timeout", "bad-output"],
)
async def test_other_failure_raises_temporary_error(error: Exception) -> None:
    with pytest.raises(PlanTemporaryError) as raised:
        await _Setup().run(_Generator(error))

    assert raised.value.code == "temporary_error"
    assert raised.value.__cause__ is error


async def test_a_cancelled_call_stays_cancelled() -> None:
    with pytest.raises(asyncio.CancelledError):
        await _Setup().run(_Generator(asyncio.CancelledError()))
