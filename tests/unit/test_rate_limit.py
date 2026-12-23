"""In-process request and model-call limits (ADR-0029)."""

import asyncio
import logging
from collections.abc import AsyncGenerator, Sequence
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel, PostgresDsn, SecretStr
from starlette.types import Message, Receive, Scope, Send

from ai_trainer.application.budgeted_gateways import BudgetedDecisionGateway, BudgetedLlmGateway
from ai_trainer.application.model_budget import ModelCallBudget
from ai_trainer.application.ports.decision_gateway import DecisionResult
from ai_trainer.application.ports.llm_gateway import (
    ImageInput,
    LlmGatewayResult,
    LlmStreamEvent,
    StreamEnd,
    ToolLoop,
)
from ai_trainer.application.sliding_window import SlidingWindow
from ai_trainer.domain.chat import ChatRole
from ai_trainer.domain.llm_calls import LlmCallOutcome, ProviderPreferences, ReasoningEffort
from ai_trainer.main import create_app
from ai_trainer.settings import Settings
from ai_trainer.web.auth import SESSION_COOKIE_NAME
from ai_trainer.web.rate_limit import RateLimitMiddleware, _client_address
from ai_trainer.web.templating import build_templates
from tests.chat_support import FROZEN_NOW, ScriptedConversation, include_chat, sign_in_as

_USER = uuid4()
_NOW = datetime(2026, 10, 25, 12, 0, tzinfo=UTC)
_HOUR = Settings.model_fields["llm_calls_per_user_per_hour"].default
_AUTH = Settings.model_fields["auth_requests_per_minute"].default
_SESSION = Settings.model_fields["session_requests_per_minute"].default
_TOKEN = Settings.model_fields["token_requests_per_minute"].default
_TOKEN_A = "atk_" + "A" * 43
_TOKEN_B = "atk_" + "B" * 43
_API = "/api/admin/knowledge/sources"
_OPS_API = "/api/admin/ops/version"
_FIELD_API = "/api/admin/field/chats"
_WAIT = "You've sent a lot in the last hour."


class FakeClock:
    def __init__(self, now: datetime = _NOW) -> None:
        self._now = now

    def now(self) -> datetime:
        return self._now

    def advance(self, by: timedelta) -> None:
        self._now += by


class RecordingGateway:
    """Stands in for both gateways. `release` holds a call that has already counted."""

    def __init__(self) -> None:
        self.runs = 0
        self.streams = 0
        self.stream_calls: list[dict[str, object]] = []
        self.decisions = 0
        self.started = asyncio.Event()
        self.release: asyncio.Event | None = None

    async def run[OutputT: BaseModel](
        self,
        *,
        user_id: UUID,
        template_id: str,
        template_version: int,
        model_id: str,
        output_type: type[OutputT] | tuple[type[OutputT], ...],
        instructions: str,
        prompt: str = "",
        temperature: float | None = None,
        output_retries: int | None = None,
        provider: ProviderPreferences | None = None,
        reasoning_effort: ReasoningEffort | None = None,
        session_id: str | None = None,
        timeout_seconds: float | None = None,
        images: Sequence[ImageInput] = (),
    ) -> LlmGatewayResult[OutputT]:
        self.runs += 1
        self.started.set()
        if self.release is not None:
            await self.release.wait()
        return LlmGatewayResult(output=None, friendly_error=None, outcome=LlmCallOutcome.SUCCESS)

    async def stream(
        self,
        *,
        user_id: UUID,
        template_id: str,
        template_version: int,
        model_id: str,
        instructions: str,
        prompt: str,
        tool_loop: ToolLoop | None = None,
        provider: ProviderPreferences | None = None,
        reasoning_effort: ReasoningEffort | None = None,
        session_id: str | None = None,
        timeout_seconds: float | None = None,
        images: Sequence[ImageInput] = (),
    ) -> AsyncGenerator[LlmStreamEvent]:
        self.streams += 1
        self.stream_calls.append(
            {
                "tool_loop": tool_loop,
                "provider": provider,
                "reasoning_effort": reasoning_effort,
                "session_id": session_id,
                "timeout_seconds": timeout_seconds,
            }
        )
        yield StreamEnd(
            result=LlmGatewayResult(
                output="ok", friendly_error=None, outcome=LlmCallOutcome.SUCCESS
            )
        )

    async def decide[OutputT: BaseModel](
        self,
        *,
        user_id: UUID,
        decision_id: str,
        decision_version: int,
        output_type: type[OutputT],
        state: str,
    ) -> DecisionResult[OutputT]:
        self.decisions += 1
        return DecisionResult(output=None, outcome=LlmCallOutcome.SUCCESS)


def _budget(clock: FakeClock, *, per_hour: int, in_flight: int) -> ModelCallBudget:
    return ModelCallBudget(clock, per_hour=per_hour, in_flight=in_flight)


async def _tool_stream(gateway: BudgetedLlmGateway, user_id: UUID) -> list[LlmStreamEvent]:
    return [
        event
        async for event in gateway.stream(
            user_id=user_id,
            template_id="gym.answer",
            template_version=1,
            model_id="m",
            instructions="i",
            prompt="p",
            tool_loop=ToolLoop(max_requests=6),
            reasoning_effort="low",
            session_id="key",
            timeout_seconds=9.0,
        )
    ]


async def test_a_tool_stream_counts_once_and_reaches_the_gateway_whole() -> None:
    gateway = RecordingGateway()
    user_id = uuid4()
    text = _text(gateway, _budget(FakeClock(), per_hour=1, in_flight=1))

    await _tool_stream(text, user_id)

    assert gateway.stream_calls == [
        {
            "tool_loop": ToolLoop(max_requests=6),
            "provider": None,
            "reasoning_effort": "low",
            "session_id": "key",
            "timeout_seconds": 9.0,
        }
    ]


async def test_a_refused_tool_stream_sends_nothing_and_writes_no_row() -> None:
    gateway = RecordingGateway()
    user_id = uuid4()
    text = _text(gateway, _budget(FakeClock(), per_hour=1, in_flight=1))
    await _tool_stream(text, user_id)

    (refused,) = await _tool_stream(text, user_id)

    assert gateway.streams == 1
    assert isinstance(refused, StreamEnd)
    assert refused.result.outcome is LlmCallOutcome.RATE_LIMITED


def _text(gateway: RecordingGateway, budget: ModelCallBudget) -> BudgetedLlmGateway:
    return BudgetedLlmGateway(gateway, budget)


async def _run(gateway: BudgetedLlmGateway) -> LlmGatewayResult[BaseModel]:
    return await gateway.run(
        user_id=_USER,
        template_id="router",
        template_version=1,
        model_id="test/model",
        output_type=BaseModel,
        instructions="",
        prompt="hello",
    )


def _final(body: str) -> str:
    events = [block for block in body.replace("\r\n", "\n").split("\n\n") if block.strip()]
    return "\n".join(
        line.removeprefix("data: ") for line in events[-1].split("\n") if line.startswith("data:")
    )


def test_the_defaults_leave_room_for_onboarding_and_a_first_hour_of_logs() -> None:
    assert _HOUR == 300
    assert _AUTH == 10
    assert _SESSION == 120
    assert Settings.model_fields["llm_calls_in_flight_per_user"].default == 8


async def test_the_301st_model_call_in_an_hour_is_not_sent() -> None:
    gateway = RecordingGateway()
    wrapped = _text(gateway, _budget(FakeClock(), per_hour=_HOUR, in_flight=_HOUR))

    for _ in range(_HOUR):
        allowed = await _run(wrapped)
        assert allowed.outcome is LlmCallOutcome.SUCCESS
    refused = await _run(wrapped)

    assert refused.outcome is LlmCallOutcome.RATE_LIMITED
    assert refused.friendly_error is None
    assert gateway.runs == _HOUR


async def test_a_cancelled_call_frees_its_in_flight_slot_and_still_counts_for_the_hour() -> None:
    gateway = RecordingGateway()
    gateway.release = asyncio.Event()
    wrapped = _text(gateway, _budget(FakeClock(), per_hour=2, in_flight=1))
    started = asyncio.create_task(_run(wrapped))
    await gateway.started.wait()

    started.cancel()
    with pytest.raises(asyncio.CancelledError):
        await started

    gateway.release.set()
    gateway.started.clear()
    gateway.release = None
    second = await _run(wrapped)
    refused = await _run(wrapped)

    assert second.outcome is LlmCallOutcome.SUCCESS
    assert refused.outcome is LlmCallOutcome.RATE_LIMITED
    assert gateway.runs == 2


async def test_an_in_flight_refusal_does_not_count_and_one_release_frees_one_slot() -> None:
    gateway = RecordingGateway()
    gateway.release = asyncio.Event()
    wrapped = _text(gateway, _budget(FakeClock(), per_hour=10, in_flight=2))
    first = asyncio.create_task(_run(wrapped))
    await gateway.started.wait()
    gateway.started.clear()
    second = asyncio.create_task(_run(wrapped))
    await gateway.started.wait()

    refused = await _run(wrapped)
    assert refused.outcome is LlmCallOutcome.RATE_LIMITED
    assert gateway.runs == 2

    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    gateway.started.clear()
    third = asyncio.create_task(_run(wrapped))
    await gateway.started.wait()
    still_full = await _run(wrapped)

    gateway.release.set()
    await second
    await third
    assert still_full.outcome is LlmCallOutcome.RATE_LIMITED
    assert gateway.runs == 3


async def test_a_call_is_allowed_again_once_its_hour_has_passed() -> None:
    clock = FakeClock()
    gateway = RecordingGateway()
    wrapped = _text(gateway, _budget(clock, per_hour=1, in_flight=1))

    assert (await _run(wrapped)).outcome is LlmCallOutcome.SUCCESS
    assert (await _run(wrapped)).outcome is LlmCallOutcome.RATE_LIMITED
    clock.advance(timedelta(hours=1))
    assert (await _run(wrapped)).outcome is LlmCallOutcome.SUCCESS
    assert gateway.runs == 2


async def test_a_refused_stream_and_a_decision_share_the_text_budget() -> None:
    clock = FakeClock()
    gateway = RecordingGateway()
    budget = _budget(clock, per_hour=1, in_flight=2)
    text = _text(gateway, budget)
    decisions = BudgetedDecisionGateway(gateway, budget)

    assert (await _run(text)).outcome is LlmCallOutcome.SUCCESS
    refused = await decisions.decide(
        user_id=_USER,
        decision_id="safety_screen",
        decision_version=1,
        output_type=BaseModel,
        state="hello",
    )
    events = [
        event
        async for event in text.stream(
            user_id=_USER,
            template_id="chitchat",
            template_version=1,
            model_id="test/model",
            instructions="",
            prompt="hello",
        )
    ]

    assert refused.outcome is LlmCallOutcome.RATE_LIMITED
    assert gateway.decisions == 0
    assert gateway.streams == 0
    assert len(events) == 1
    assert isinstance(events[0], StreamEnd)
    assert events[0].result.outcome is LlmCallOutcome.RATE_LIMITED


async def test_an_allowed_stream_and_decision_reach_the_gateway() -> None:
    gateway = RecordingGateway()
    budget = _budget(FakeClock(), per_hour=2, in_flight=2)
    text = _text(gateway, budget)
    decisions = BudgetedDecisionGateway(gateway, budget)

    events = [
        event
        async for event in text.stream(
            user_id=_USER,
            template_id="chitchat",
            template_version=1,
            model_id="test/model",
            instructions="",
            prompt="hello",
        )
    ]
    decided = await decisions.decide(
        user_id=_USER,
        decision_id="router_fast",
        decision_version=1,
        output_type=BaseModel,
        state="hello",
    )

    assert gateway.streams == 1
    assert gateway.decisions == 1
    assert isinstance(events[0], StreamEnd)
    assert events[0].result.outcome is LlmCallOutcome.SUCCESS
    assert decided.outcome is LlmCallOutcome.SUCCESS


def test_idle_keys_are_swept_so_random_cookies_do_not_grow_memory() -> None:
    clock = FakeClock()
    window = SlidingWindow(clock, window=timedelta(minutes=1))
    for n in range(100):
        assert window.allow(f"session:{n}", limit=1) is None
    clock.advance(timedelta(seconds=30))
    assert window.allow("session:recent", limit=1) is None

    clock.advance(timedelta(seconds=31))
    assert window.allow("session:new", limit=1) is None

    assert len(window) == 2
    assert window.allow("session:recent", limit=1) is not None


def test_a_kept_key_drops_its_old_events_and_the_wait_is_rounded_up() -> None:
    clock = FakeClock()
    window = SlidingWindow(clock, window=timedelta(minutes=1))
    assert window.allow("auth:a", limit=2) is None
    clock.advance(timedelta(seconds=40))
    assert window.allow("auth:a", limit=2) is None

    clock.advance(timedelta(seconds=0.5))
    assert window.allow("auth:a", limit=2) == 20
    clock.advance(timedelta(seconds=20))
    assert window.allow("auth:a", limit=2) is None
    assert window.allow("auth:a", limit=2) == 40


def test_wait_if_full_does_not_record_and_record_fills_the_window() -> None:
    clock = FakeClock()
    window = SlidingWindow(clock, window=timedelta(minutes=1))

    assert [window.wait_if_full("fail:a", limit=2) for _ in range(5)] == [None] * 5
    window.record("fail:a")
    assert window.wait_if_full("fail:a", limit=2) is None
    window.record("fail:a")
    assert window.wait_if_full("fail:a", limit=2) == 60
    clock.advance(timedelta(seconds=61))
    assert window.wait_if_full("fail:a", limit=2) is None


def test_token_failures_setting_defaults_to_10_and_must_be_at_least_1() -> None:
    field = Settings.model_fields["token_failures_per_address_per_minute"]
    assert field.default == 10
    with pytest.raises(ValueError, match="token_failures_per_address_per_minute"):
        Settings(
            _env_file=None,
            database_url=PostgresDsn("postgresql+psycopg://u:p@localhost:5432/d"),
            openrouter_api_key=SecretStr("sk-or-v1-test"),
            eval_judge_model="test/judge-model",
            token_failures_per_address_per_minute=0,
        )


class StatusApp:
    """Answers the knowledge API with the status the test names and counts what reached it."""

    def __init__(self) -> None:
        self.reached = 0

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        self.reached += 1
        status = int(scope["query_string"].decode() or "200")
        await send({"type": "http.response.start", "status": status, "headers": []})
        await send({"type": "http.response.body", "body": b"{}"})


def _failures_app(
    clock: FakeClock, inner: StatusApp, *, failures: int = 10, metrics: object | None = None
) -> TestClient:
    kwargs = {} if metrics is None else {"metrics": metrics}
    return TestClient(
        RateLimitMiddleware(
            inner,
            clock=clock,
            templates=build_templates(),
            auth_per_minute=_AUTH,
            session_per_minute=_SESSION,
            token_per_minute=_TOKEN,
            token_failures_per_address_per_minute=failures,
            **kwargs,  # type: ignore[arg-type]  # a recording metrics fake or none
        )
    )


def _fail(client: TestClient, *, address: str = "203.0.113.5", token: str = _TOKEN_A) -> int:
    headers = {**_bearer(token), "CF-Connecting-IP": address}
    return client.get(f"{_API}?401", headers=headers).status_code


def test_the_11th_failed_token_request_from_one_address_answers_429_and_frees_after_a_minute() -> (
    None
):
    clock = FakeClock()
    inner = StatusApp()
    client = _failures_app(clock, inner)

    statuses = [_fail(client, token=f"atk_bad{n}") for n in range(10)]

    assert statuses == [401] * 10
    assert _fail(client, token="atk_bad11") == 429
    refused = client.get(_API, headers={**_bearer("atk_x"), "CF-Connecting-IP": "203.0.113.5"})
    assert refused.status_code == 429
    assert refused.json() == {"detail": "Too many requests."}
    assert int(refused.headers["Retry-After"]) >= 1
    clock.advance(timedelta(seconds=61))
    assert _fail(client) == 401


def test_another_address_is_not_slowed_by_the_first_ones_failures() -> None:
    client = _failures_app(FakeClock(), StatusApp())

    assert [_fail(client) for _ in range(11)] == [401] * 10 + [429]
    assert _fail(client, address="203.0.113.6") == 401


def test_a_full_address_is_refused_before_the_token_is_read() -> None:
    inner = StatusApp()
    client = _failures_app(FakeClock(), inner, failures=2)
    headers = {"CF-Connecting-IP": "203.0.113.5"}

    assert [_fail(client) for _ in range(2)] == [401, 401]
    reached = inner.reached
    valid = client.get(_API, headers={**_bearer(_TOKEN_B), **headers})
    no_bearer = client.get(_API, headers=headers)

    assert valid.status_code == 429
    assert no_bearer.status_code == 429
    assert inner.reached == reached


@pytest.mark.parametrize("status", [200, 400, 403, 429], ids=["200", "400", "403", "429"])
def test_successes_400_403_and_429_never_fill_the_failure_window(status: int) -> None:
    client = _failures_app(FakeClock(), StatusApp(), failures=2)
    headers = {**_bearer(_TOKEN_A), "CF-Connecting-IP": "203.0.113.5"}

    assert [client.get(f"{_API}?{status}", headers=headers).status_code for _ in range(5)] == [
        status
    ] * 5


def test_the_per_token_limit_still_holds_beside_the_failure_limit() -> None:
    client = _failures_app(FakeClock(), StatusApp())
    headers = _bearer(_TOKEN_A)

    assert [client.get(_API, headers=headers).status_code for _ in range(_TOKEN)] == [200] * _TOKEN
    assert client.get(_API, headers=headers).status_code == 429


def test_a_failure_refusal_logs_nothing_and_labels_only_the_kind(
    caplog: pytest.LogCaptureFixture,
) -> None:
    metrics = RecordingRefusals()
    client = _failures_app(FakeClock(), StatusApp(), failures=1, metrics=metrics)

    with caplog.at_level(logging.DEBUG):
        assert _fail(client, address="203.0.113.77", token="atk_secretguess") == 401
        assert _fail(client, address="203.0.113.77", token="atk_secretguess") == 429

    assert metrics.refusals == ["token_failures"]
    assert "203.0.113.77" not in caplog.text
    assert "atk_secretguess" not in caplog.text


class RecordingRefusals:
    def __init__(self) -> None:
        self.refusals: list[str] = []

    def request(self, *, method: str, route: str, status: int, seconds: float) -> None:
        pass

    def model_call(self, call: object) -> None:
        pass

    def refusal(self, kind: str) -> None:
        self.refusals.append(kind)

    def log_turn(self, seconds: float) -> None:
        pass


def _http_app(
    clock: FakeClock, *, auth: int = _AUTH, session: int = _SESSION, token: int = _TOKEN
) -> FastAPI:
    app = FastAPI()

    @app.api_route("/{full_path:path}", methods=["GET", "POST"])
    async def anything(full_path: str) -> dict[str, str]:
        return {"path": full_path}

    app.add_middleware(
        RateLimitMiddleware,
        clock=clock,
        templates=build_templates(),
        auth_per_minute=auth,
        session_per_minute=session,
        token_per_minute=token,
        token_failures_per_address_per_minute=10,
    )
    return app


def _hit(client: TestClient, path: str, *, headers: dict[str, str] | None = None) -> int:
    return client.get(path, headers=headers).status_code


def test_the_11th_sign_in_from_one_address_is_refused_and_another_address_is_not() -> None:
    app = _http_app(FakeClock())
    first = TestClient(app)
    second = TestClient(app)
    headers = {"CF-Connecting-IP": "203.0.113.5"}
    other = {"CF-Connecting-IP": "203.0.113.6"}

    assert [_hit(first, "/auth/login", headers=headers) for _ in range(_AUTH)] == [200] * _AUTH
    limited = first.get("/auth/callback", headers=headers)
    assert limited.status_code == 429
    assert int(limited.headers["Retry-After"]) >= 1
    assert "Slow down a moment" in limited.text
    assert "<html" in limited.text
    partial = first.get("/sign-in", headers={**headers, "HX-Request": "true"})
    assert partial.status_code == 429
    assert "Slow down a moment" in partial.text
    assert "<html" not in partial.text
    assert _hit(second, "/auth/login", headers=other) == 200


def test_a_missing_or_unusable_address_header_uses_the_peer() -> None:
    app = _http_app(FakeClock(), auth=1)
    one = TestClient(app, client=("203.0.113.8", 1234))
    two = TestClient(app, client=("203.0.113.9", 1234))
    bogus = {"CF-Connecting-IP": "not an address\r\n203.0.113.1"}

    assert one.get("/auth/login", headers=bogus).status_code == 200
    assert one.get("/auth/login").status_code == 429
    assert two.get("/auth/login", headers=bogus).status_code == 200
    assert _client_address({"type": "http", "headers": []}) == "unknown"


def test_health_and_static_are_not_limited_and_a_session_is() -> None:
    app = _http_app(FakeClock(), auth=1, session=2)
    client = TestClient(app)
    for path in ("/health", "/health/", "/static/app.css"):
        assert _hit(client, path) == 200
        assert _hit(client, path) == 200
    assert [client.get("/messages").status_code for _ in range(5)] == [200] * 5

    client.cookies.set(SESSION_COOKIE_NAME, "session-a")
    assert client.get("/messages").status_code == 200
    assert client.get("/messages").status_code == 200
    limited = client.post("/messages")
    assert limited.status_code == 429
    assert "Retry-After" in limited.headers

    other = TestClient(app)
    other.cookies.set(SESSION_COOKIE_NAME, "session-b")
    assert other.get("/messages").status_code == 200


def test_the_app_refuses_the_sign_in_page_past_its_configured_cap() -> None:
    app = create_app(
        Settings(
            _env_file=None,
            database_url=PostgresDsn(
                "postgresql+psycopg://ai_trainer:secret@localhost:5432/ai_trainer"
            ),
            openrouter_api_key=SecretStr("sk-or-v1-test"),
            eval_judge_model="test/judge-model",
            auth_requests_per_minute=2,
        )
    )
    client = TestClient(app)

    assert client.get("/sign-in").status_code == 200
    assert client.get("/sign-in").status_code == 200
    limited = client.get("/sign-in")
    health = client.get("/health")

    assert limited.status_code == 429
    assert "Slow down a moment" in limited.text
    assert health.status_code != 429


async def test_a_rate_limited_reply_tells_the_athlete_to_wait() -> None:
    app = FastAPI()
    chat = include_chat(
        app,
        build_templates(),
        conversation=ScriptedConversation(route_outcomes=[LlmCallOutcome.RATE_LIMITED]),
    )
    user = sign_in_as(app)
    client = TestClient(app)
    asked = await chat.add(
        user.id, await chat.conversation_of(user.id), ChatRole.USER, "hi", FROZEN_NOW
    )

    final = _final(client.get(f"/messages/{asked.id}/reply").text)

    assert _WAIT in final
    assert "The reply didn't come through." not in final
    assert f'hx-get="/messages/{asked.id}/retry"' in final


async def test_a_non_http_connection_is_not_limited() -> None:
    called: list[str] = []

    async def inner(scope: Scope, receive: Receive, send: Send) -> None:
        called.append(scope["type"])

    async def receive() -> Message:
        return {"type": "lifespan.startup"}

    async def send(message: Message) -> None:
        return None

    middleware = RateLimitMiddleware(
        inner,
        clock=FakeClock(),
        templates=build_templates(),
        auth_per_minute=1,
        session_per_minute=1,
        token_per_minute=1,
        token_failures_per_address_per_minute=1,
    )
    await middleware({"type": "lifespan"}, receive, send)

    assert called == ["lifespan"]


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_the_121st_token_request_in_a_minute_answers_429() -> None:
    """ADR-0036 and the ADR-0029 amendment: 120 per token per rolling minute, as JSON."""
    assert _TOKEN == 120
    clock = FakeClock()
    client = TestClient(_http_app(clock))

    statuses = [_hit(client, _API, headers=_bearer(_TOKEN_A)) for _ in range(_TOKEN)]
    limited = client.get(_API, headers=_bearer(_TOKEN_A))

    assert statuses == [200] * _TOKEN
    assert limited.status_code == 429
    assert limited.json() == {"detail": "Too many requests."}
    assert int(limited.headers["Retry-After"]) >= 1
    assert _TOKEN_A not in limited.text
    assert _hit(client, _API, headers=_bearer(_TOKEN_B)) == 200
    clock.advance(timedelta(seconds=61))
    assert _hit(client, _API, headers=_bearer(_TOKEN_A)) == 200


def test_a_token_is_counted_whatever_the_scheme_spelling_and_route_under_the_prefix() -> None:
    client = TestClient(_http_app(FakeClock(), token=2))

    assert _hit(client, _API, headers={"Authorization": f"bearer {_TOKEN_A}"}) == 200
    assert _hit(client, "/api/admin/knowledge/other", headers=_bearer(_TOKEN_A)) == 200
    assert _hit(client, "/api/admin/knowledge", headers=_bearer(_TOKEN_A)) == 429


def test_the_token_routes_are_never_counted_by_the_session_cookie() -> None:
    """A cookie doesn't key the prefix; a request with no bearer is refused by the route."""
    client = TestClient(_http_app(FakeClock(), session=1, token=1))
    client.cookies.set(SESSION_COOKIE_NAME, "session-a")

    assert [_hit(client, _API) for _ in range(3)] == [200] * 3
    assert [_hit(client, _API, headers={"Authorization": "Basic eA=="}) for _ in range(2)] == [
        200,
        200,
    ]
    assert _hit(client, _API, headers=_bearer(_TOKEN_A)) == 200
    assert _hit(client, "/messages") == 200
    assert _hit(client, "/messages") == 429


def test_a_look_alike_path_is_counted_by_the_session_as_before() -> None:
    client = TestClient(_http_app(FakeClock(), session=1, token=5))
    client.cookies.set(SESSION_COOKIE_NAME, "session-a")

    assert _hit(client, "/api/admin/knowledgex", headers=_bearer(_TOKEN_A)) == 200
    assert _hit(client, "/api/admin/knowledgex", headers=_bearer(_TOKEN_A)) == 429


def test_the_window_reads_the_bearer_as_the_route_does() -> None:
    """Extra spaces after the scheme are the same credential to `HTTPBearer`, so to the window."""
    client = TestClient(_http_app(FakeClock(), token=1))

    assert _hit(client, _API, headers=_bearer(_TOKEN_A)) == 200
    assert _hit(client, _API, headers={"Authorization": f"Bearer   {_TOKEN_A}"}) == 429


def test_an_oversized_bearer_is_keyed_by_its_first_200_characters() -> None:
    client = TestClient(_http_app(FakeClock(), token=1))
    head = "x" * 200

    assert _hit(client, _API, headers=_bearer(head + "a" * 8000)) == 200
    assert _hit(client, _API, headers=_bearer(head + "b")) == 429


@pytest.mark.parametrize("path", [_OPS_API, _FIELD_API], ids=["ops", "field"])
def test_read_api_rate_limited_by_token(path: str) -> None:
    """ADR-0038 and ADR-0029: the ops and field routes share per-token and failing-auth
    limits."""
    clock = FakeClock()
    inner = StatusApp()
    client = _failures_app(clock, inner, failures=2)

    statuses = [client.get(path, headers=_bearer(_TOKEN_A)).status_code for _ in range(_TOKEN)]
    limited = client.get(path, headers=_bearer(_TOKEN_A))

    assert statuses == [200] * _TOKEN
    assert limited.status_code == 429
    assert limited.json() == {"detail": "Too many requests."}
    assert int(limited.headers["Retry-After"]) >= 1
    assert client.get(path, headers=_bearer(_TOKEN_B)).status_code == 200
    assert (
        client.get(
            f"{path}?401", headers={**_bearer("atk_bad1"), "CF-Connecting-IP": "1.2.3.4"}
        ).status_code
        == 401
    )
    assert (
        client.get(
            f"{path}?401", headers={**_bearer("atk_bad2"), "CF-Connecting-IP": "1.2.3.4"}
        ).status_code
        == 401
    )
    assert (
        client.get(
            f"{path}?401", headers={**_bearer("atk_bad3"), "CF-Connecting-IP": "1.2.3.4"}
        ).status_code
        == 429
    )
