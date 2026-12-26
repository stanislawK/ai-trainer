"""What an eval command spends (#986, ADR-0034): every model it calls, the judge and Jev
included, is wrapped in a `MeteredModel` that shares one `SpendMeter`. The embedding calls of
`exercise_shortlist`'s live cases reach it through a `MeteredClient`.

The meter counts each request, output retries included, and adds the cost the provider
reported, never a figure priced in code (ADR-0018 invariant 6). A call with no reported cost is
unpriced, never $0. Once the cost reaches `--max-usd`, or a provider answers 402, it refuses new
requests; those already in flight finish, so the total can pass the limit by them.
"""

import argparse
from collections.abc import Mapping
from contextvars import ContextVar
from decimal import Decimal, InvalidOperation
from pathlib import Path

import httpx2
from httpx2 import USE_CLIENT_DEFAULT
from httpx2._client import UseClientDefault
from httpx2._types import AuthTypes
from pydantic import BaseModel, ValidationError
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models import Model, ModelRequestParameters
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.settings import ModelSettings
from pydantic_evals.reporting import EvaluationReport

from ai_trainer.llm.call_accounting import sum_cost
from ai_trainer.llm.evals.inputs import EvalCaseInputs

# In the message of every refused call, so a case it cut off reads as not run, however the
# runner words the failure.
NOT_RUN_MARKER = "not run: spend stopped"
_PAYMENT_REQUIRED = 402

# The costs read from the raw responses of the request in progress (Jev, see `jev_http_client`).
_raw_costs: ContextVar[list[Decimal] | None] = ContextVar("eval_raw_costs", default=None)


class SpendStoppedError(RuntimeError):
    """The run reached `--max-usd` or a 402: a new call is refused, or the run is cut short."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"{NOT_RUN_MARKER} ({reason})")


class ModelSpend(BaseModel):
    calls: int = 0
    unpriced: int = 0
    # `None` when no call was priced.
    cost: Decimal | None = None


class SpendRecord(BaseModel):
    """A command's, or one smoke set's, spend, as written to its report."""

    max_usd: Decimal
    cost: Decimal | None
    calls: int
    unpriced: int
    stopped: str | None
    models: dict[str, ModelSpend]

    def since(self, earlier: SpendRecord) -> SpendRecord:
        """What was spent after `earlier` was taken, from the same meter."""
        models: dict[str, ModelSpend] = {}
        for name, now in self.models.items():
            before = earlier.models.get(name, ModelSpend())
            if now.calls == before.calls:
                continue
            calls, unpriced = now.calls - before.calls, now.unpriced - before.unpriced
            cost = (now.cost or Decimal(0)) - (before.cost or Decimal(0))
            models[name] = ModelSpend(
                calls=calls, unpriced=unpriced, cost=cost if calls > unpriced else None
            )
        return _record(self.max_usd, models, self.stopped)


def _record(max_usd: Decimal, models: Mapping[str, ModelSpend], stopped: str | None) -> SpendRecord:
    costs = [model.cost for model in models.values() if model.cost is not None]
    return SpendRecord(
        max_usd=max_usd,
        cost=sum(costs, Decimal(0)) if costs else None,
        calls=sum(model.calls for model in models.values()),
        unpriced=sum(model.unpriced for model in models.values()),
        stopped=stopped,
        models={name: model.model_copy() for name, model in models.items()},
    )


class SpendMeter:
    """One command's calls and reported cost. It lives in one process on one event loop."""

    def __init__(self, max_usd: Decimal) -> None:
        self.max_usd = max_usd
        self.stopped: str | None = None
        self._models: dict[str, ModelSpend] = {}

    def record(self) -> SpendRecord:
        return _record(self.max_usd, self._models, self.stopped)

    def check(self) -> None:
        """Raises once the run has stopped."""
        if self.stopped is not None:
            raise SpendStoppedError(self.stopped)

    def start(self, model: str) -> None:
        """Counts a request about to be sent, or refuses it once the run has stopped."""
        self.check()
        self._models.setdefault(model, ModelSpend()).calls += 1

    def finish(self, model: str, cost: Decimal | None) -> None:
        spend = self._models[model]
        if cost is None:
            spend.unpriced += 1
            return
        spend.cost = (spend.cost or Decimal(0)) + cost
        total = self.record().cost
        if self.stopped is None and total is not None and total >= self.max_usd:
            self.stopped = f"reported cost ${total:f} reached --max-usd ${self.max_usd:f}"

    def fail(self, model: str, status: int | None = None) -> None:
        """A failed or cancelled request may still have been billed, so it is unpriced."""
        self._models[model].unpriced += 1
        if status == _PAYMENT_REQUIRED:
            self.stopped = self.stopped or f"a 402 from {model} (no credits left)"


class MeteredModel(WrapperModel):
    """Any model an eval calls, with each request on the meter."""

    def __init__(self, wrapped: Model, meter: SpendMeter) -> None:
        super().__init__(wrapped)
        self._meter = meter

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        name = self.wrapped.model_name
        self._meter.start(name)
        raw: list[Decimal] = []
        token = _raw_costs.set(raw)
        try:
            response = await super().request(messages, model_settings, model_request_parameters)
        except ModelHTTPError as error:
            self._meter.fail(name, error.status_code)
            if error.status_code == _PAYMENT_REQUIRED:
                self._meter.check()  # raises, so the case reads as not run, not as failed
            raise
        except BaseException:
            self._meter.fail(name)
            raise
        finally:
            _raw_costs.reset(token)
        cost = sum_cost([response])
        if cost is None and raw:
            cost = sum(raw, Decimal(0))
        self._meter.finish(name, cost)
        return response


def note_cost(cost: Decimal) -> None:
    """Adds `cost` to the metered request in progress."""
    if (costs := _raw_costs.get()) is not None:
        costs.append(cost)


class _RawUsage(BaseModel):
    cost: Decimal | None = None


class _RawBody(BaseModel):
    usage: _RawUsage | None = None


async def _body_cost(response: httpx2.Response) -> Decimal | None:
    try:
        body = _RawBody.model_validate_json(await response.aread())
    except ValidationError:
        return None  # Not a priced body (an error page, say): the call stays unpriced.
    return None if body.usage is None else body.usage.cost


async def _read_cost(response: httpx2.Response) -> None:
    if (cost := await _body_cost(response)) is not None:
        note_cost(cost)


def jev_http_client(*, transport: httpx2.AsyncBaseTransport | None = None) -> httpx2.AsyncClient:
    """The HTTP client for the evals' Jev: the TypeSafe SDK drops OpenRouter's `usage.cost`, so
    it is read from the raw body. The app's own gateway keeps the SDK's client."""
    return httpx2.AsyncClient(
        transport=transport,
        timeout=httpx2.Timeout(600, connect=5),
        event_hooks={"response": [_read_cost]},
    )


class MeteredClient(httpx2.AsyncClient):
    """An HTTP client whose every request is on the meter, as a call to `model`. It is for a call
    the app makes through its own adapter, which hides a refusal or a 402 from its caller: check
    `unpaid` and the meter afterwards. Metering here, not in a transport, keeps the proxies the
    environment sets."""

    def __init__(
        self,
        model: str,
        meter: SpendMeter,
        *,
        timeout: float,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        super().__init__(timeout=timeout, transport=transport)
        self._model = model
        self._meter = meter
        self.unpaid = False

    async def send(
        self,
        request: httpx2.Request,
        *,
        stream: bool = False,
        auth: AuthTypes | UseClientDefault | None = USE_CLIENT_DEFAULT,
        follow_redirects: bool | UseClientDefault = USE_CLIENT_DEFAULT,
    ) -> httpx2.Response:
        self._meter.start(self._model)
        try:
            response = await super().send(
                request, stream=stream, auth=auth, follow_redirects=follow_redirects
            )
            cost = await _body_cost(response)
        except BaseException:
            self._meter.fail(self._model)
            raise
        if response.status_code == _PAYMENT_REQUIRED:
            self.unpaid = True
            self._meter.fail(self._model, response.status_code)
        else:
            self._meter.finish(self._model, cost)
        return response


def positive_usd(value: str) -> Decimal:
    """`--max-usd`'s argparse type."""
    try:
        amount = Decimal(value)
    except InvalidOperation:
        raise argparse.ArgumentTypeError(f"not an amount in USD: {value!r}") from None
    if not amount.is_finite() or amount <= 0:
        raise argparse.ArgumentTypeError(f"must be a positive amount in USD, got {value}")
    return amount


def _amount(cost: Decimal | None, unpriced: int) -> str:
    """A cost as shown: unpriced calls are named, never counted as $0."""
    if cost is None:
        return "unpriced" if unpriced else "no calls"
    return f"${cost:f}" + (f" + {unpriced} unpriced call(s)" if unpriced else "")


def print_spend(record: SpendRecord) -> None:
    print(
        f"spend: {_amount(record.cost, record.unpriced)} over {record.calls} calls, "
        f"limit ${record.max_usd:f}"
    )
    for name, model in record.models.items():
        print(f"  {name}: {model.calls} calls, {_amount(model.cost, model.unpriced)}")
    if record.stopped is not None:
        print(f"STOPPED: {record.stopped}; calls already in flight may pass the limit")


class _Reported(BaseModel):
    spend: SpendRecord | None = None


def last_recorded(report_path: Path) -> str:
    """The cost of the run that last wrote `report_path`, or `unknown`."""
    try:
        spend = _Reported.model_validate_json(report_path.read_text()).spend
    except OSError, ValidationError:
        return "unknown"
    if spend is None:
        return "unknown"
    early = " (stopped early)" if spend.stopped is not None else ""
    return _amount(spend.cost, spend.unpriced) + early


def check_stopped[OutputT](
    meter: SpendMeter | None, report: EvaluationReport[EvalCaseInputs, OutputT, object]
) -> None:
    """Ends a stopped run after its report is written and before any baseline: says which cases
    finished and raises. A check that swallows the refusal (`JevCheck`) can't hide the stop."""
    if meter is None or meter.stopped is None:
        return
    for case in report.cases:
        # `JevCheck` reports its refusal as a label's reason.
        said = [f.error_message for f in case.evaluator_failures]
        said += [label.reason or "" for label in case.labels.values()]
        cut = any(NOT_RUN_MARKER in message for message in said)
        print(f"{'NOT RUN' if cut else 'FINISHED'} {case.name}")
    for failure in report.failures:
        label = "NOT RUN" if NOT_RUN_MARKER in failure.error_message else "FAILED"
        print(f"{label} {failure.name}")
    raise SpendStoppedError(meter.stopped)
