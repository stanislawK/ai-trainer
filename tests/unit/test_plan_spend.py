"""The limits around a plan's model call (ADR-0043 *Decision* 3, PRD 0019 B59, #1077)."""

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import httpx2
import pytest
from pydantic import BaseModel, PostgresDsn, SecretStr
from pydantic_ai import models

from ai_trainer.application.budgeted_gateways import BudgetedLlmGateway
from ai_trainer.application.daily_limit import DailyLimit
from ai_trainer.application.model_budget import ModelCallBudget
from ai_trainer.application.plan_spend import PlanSpendGuard
from ai_trainer.application.ports.llm_gateway import LlmGatewayResult
from ai_trainer.domain.llm_calls import LlmCall, LlmCallOutcome, NewLlmCall
from ai_trainer.domain.plans import (
    PlanCreditExhaustedError,
    PlanDailyCapReachedError,
    PlanSpendError,
    PlanTemporaryError,
)
from ai_trainer.llm.gateway import OpenRouterGateway
from ai_trainer.settings import Settings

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


def _failed(outcome: LlmCallOutcome, *, credit_exhausted: bool = False) -> LlmGatewayResult[str]:
    return LlmGatewayResult(
        output=None, friendly_error=None, outcome=outcome, credit_exhausted=credit_exhausted
    )


class _Generator:
    """The model call: the gateway's result, a title unless told otherwise, or a raised `error`."""

    def __init__(
        self, result: LlmGatewayResult[str] | None = None, *, error: BaseException | None = None
    ) -> None:
        self.result = result or LlmGatewayResult(
            output="First 8 weeks", friendly_error=None, outcome=LlmCallOutcome.SUCCESS
        )
        self.error = error
        self.calls = 0

    async def __call__(self) -> LlmGatewayResult[str]:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.result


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


class _Plan(BaseModel):
    title: str


class _Calls:
    def __init__(self) -> None:
        self.outcomes: list[LlmCallOutcome] = []

    async def record(self, call: NewLlmCall) -> LlmCall:
        self.outcomes.append(call.outcome)
        return LlmCall(id=uuid4(), created_at=datetime(2027, 1, 5, tzinfo=UTC), **call.model_dump())

    async def list_for_user(self, user_id: UUID) -> list[LlmCall]:
        raise NotImplementedError


async def _run_through_the_gateway(
    monkeypatch: pytest.MonkeyPatch, setup: _Setup, status: int, *, in_flight: int = 1
) -> tuple[PlanSpendError, list[LlmCallOutcome]]:
    """What the guard raises over the app's own gateway stack, with OpenRouter answering
    `status`, and the `llm_calls` rows it left."""
    # The request reaches only the mock transport below, never OpenRouter (ADR-0013).
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)
    calls = _Calls()

    def answer(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(status, json={"error": {"code": status, "message": "refused"}})

    settings = Settings(
        _env_file=None,
        database_url=PostgresDsn("postgresql+psycopg://u:p@localhost:5432/db"),
        openrouter_api_key=SecretStr("test-key"),
        eval_judge_model="test/judge-model",
    )
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(answer)) as client:
        gateway = BudgetedLlmGateway(
            OpenRouterGateway(settings, calls, http_client=client),
            ModelCallBudget(setup.clock, per_hour=5, in_flight=in_flight),
        )

        async def generate() -> LlmGatewayResult[_Plan]:
            return await gateway.run(
                user_id=_ADA,
                template_id="plan.generate",
                template_version=1,
                model_id="test/model",
                output_type=_Plan,
                instructions="Write a plan.",
            )

        with pytest.raises(PlanSpendError) as raised:
            await setup.guard.run(_ADA, _ZONE, generate)
    return raised.value, calls.outcomes


async def test_http_402_raises_provider_credit_exhausted(monkeypatch: pytest.MonkeyPatch) -> None:
    error, rows = await _run_through_the_gateway(monkeypatch, _Setup(), 402)

    assert isinstance(error, PlanCreditExhaustedError)
    assert error.code == "provider_credit_exhausted"
    assert rows == [LlmCallOutcome.ERROR]


async def test_another_http_error_raises_temporary_error(monkeypatch: pytest.MonkeyPatch) -> None:
    error, rows = await _run_through_the_gateway(monkeypatch, _Setup(), 400)

    assert isinstance(error, PlanTemporaryError)
    assert rows == [LlmCallOutcome.ERROR]


@pytest.mark.parametrize("outcome", [LlmCallOutcome.TIMEOUT, LlmCallOutcome.ERROR])
async def test_other_failure_raises_temporary_error(outcome: LlmCallOutcome) -> None:
    setup = _Setup(limit=1)

    with pytest.raises(PlanTemporaryError) as raised:
        await setup.run(_Generator(_failed(outcome)))

    assert raised.value.code == "temporary_error"
    # The call was sent, so it was one of the athlete's.
    with pytest.raises(PlanDailyCapReachedError):
        await setup.run(_Generator())


async def test_a_raised_failure_raises_temporary_error() -> None:
    error = ValueError("bad output")

    with pytest.raises(PlanTemporaryError) as raised:
        await _Setup().run(_Generator(error=error))

    assert raised.value.__cause__ is error


async def test_a_call_the_model_budget_refused_is_not_one_of_the_athletes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    setup = _Setup(limit=1)

    error, rows = await _run_through_the_gateway(monkeypatch, setup, 200, in_flight=0)

    assert isinstance(error, PlanTemporaryError)
    assert rows == []
    assert await setup.run(_Generator()) == "First 8 weeks"


async def test_a_cancelled_call_stays_cancelled() -> None:
    with pytest.raises(asyncio.CancelledError):
        await _Setup().run(_Generator(error=asyncio.CancelledError()))
