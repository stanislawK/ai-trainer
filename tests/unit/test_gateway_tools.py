"""A streamed reply that calls tools first (ADR-0010, ticket #421): it runs to the end however the
model orders its text and tool calls, streams as it goes, sends the session's user through the
real hook, and leaves one `llm_calls` row however it ends."""

import asyncio
import json
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from contextlib import aclosing
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import httpx2
import pytest
from fastmcp import FastMCP
from fastmcp.server.context import Context
from pydantic_ai import Agent, models
from pydantic_ai.messages import ModelMessage, ModelRequest, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, DeltaToolCalls, FunctionModel

from ai_trainer.application.ports.llm_gateway import (
    LlmStreamEvent,
    StreamEnd,
    TextChunk,
    ToolLoop,
)
from ai_trainer.domain.knowledge import EvidenceTier, SourceLanguage, SourceType
from ai_trainer.domain.knowledge_document import PageLocator
from ai_trainer.domain.knowledge_search import CitedSource, KnowledgeHit
from ai_trainer.domain.llm_calls import LlmCallOutcome, ProviderPreferences
from ai_trainer.llm.gateway import OpenRouterGateway
from ai_trainer.llm.tool_loop import shown_text, stream_run_text
from ai_trainer.mcp.citations import cited_sources
from ai_trainer.mcp.identity import current_user_id
from ai_trainer.mcp.server import CITE_SOURCES_TOOL, SEARCH_KNOWLEDGE_TOOL
from ai_trainer.mcp.toolset import build_toolset
from tests.mcp_support import knowledge_server
from tests.unit.test_llm_gateway import FakeLlmCallsRepository, _settings

_USER = uuid4()
_LOOP = ToolLoop(max_requests=4)

type _Stream = AsyncIterator[str | DeltaToolCalls]


def _server(seen: list[UUID]) -> FastMCP:
    server = FastMCP("test", mask_error_details=True)

    @server.tool
    async def lookup(ctx: Context) -> str:
        """Says what the athlete lifted."""
        seen.append(current_user_id(ctx))
        return "45 kg"

    @server.tool
    async def broken(ctx: Context) -> str:
        """Always fails."""
        raise RuntimeError(f"connection lost for {current_user_id(ctx)}")

    return server


def _gateway(
    repository: FakeLlmCallsRepository, seen: list[UUID] | None = None
) -> OpenRouterGateway:
    return OpenRouterGateway(
        _settings(), repository, toolset=build_toolset(_server(seen if seen is not None else []))
    )


def _tool_call(name: str, call_id: str = "1") -> DeltaToolCalls:
    return {0: DeltaToolCall(name=name, json_args="{}", tool_call_id=call_id)}


def _returned(messages: list[ModelMessage]) -> list[object]:
    return [
        part.content
        for message in messages
        if isinstance(message, ModelRequest)
        for part in message.parts
        if isinstance(part, ToolReturnPart)
    ]


def _stream(gateway: OpenRouterGateway, **kwargs: Any) -> AsyncGenerator[LlmStreamEvent]:
    kwargs.setdefault("tool_loop", _LOOP)
    return gateway.stream(
        user_id=_USER,
        template_id="gym.answer",
        template_version=1,
        model_id="z-ai/glm-5.3-flash",
        instructions="Answer.",
        prompt="How is my bench going?",
        **kwargs,
    )


async def _collect(stream: AsyncGenerator[LlmStreamEvent]) -> tuple[list[str], StreamEnd]:
    chunks: list[str] = []
    end: StreamEnd | None = None
    async with aclosing(stream):
        async for event in stream:
            if isinstance(event, TextChunk):
                chunks.append(event.text)
            else:
                end = event
    assert end is not None
    return chunks, end


async def _tool_then_answer(messages: list[ModelMessage], info: AgentInfo) -> _Stream:
    if _returned(messages):
        yield "Your bench "
        yield "is 45 kg."
    else:
        yield _tool_call("lookup")


async def test_tool_stream_yields_text_as_it_comes() -> None:
    gateway = _gateway(FakeLlmCallsRepository())

    with gateway.tool_agent.override(model=FunctionModel(stream_function=_tool_then_answer)):
        chunks, end = await _collect(_stream(gateway))

    assert chunks == ["Your bench ", "is 45 kg."]
    assert end.result.output == "Your bench is 45 kg."
    assert end.result.outcome is LlmCallOutcome.SUCCESS


@pytest.mark.parametrize(
    ("tools", "offered"),
    [(None, {"lookup", "broken"}), (frozenset({"lookup"}), {"lookup"})],
)
async def test_the_model_is_offered_only_the_loops_tools(
    tools: frozenset[str] | None, offered: set[str]
) -> None:
    seen: list[set[str]] = []

    async def answers(messages: list[ModelMessage], info: AgentInfo) -> _Stream:
        seen.append({tool.name for tool in info.function_tools})
        yield "Hello."

    gateway = _gateway(FakeLlmCallsRepository())

    with gateway.tool_agent.override(model=FunctionModel(stream_function=answers)):
        await _collect(_stream(gateway, tool_loop=ToolLoop(max_requests=4, tools=tools)))

    assert seen == [offered]


async def test_text_before_a_tool_call_does_not_end_the_run() -> None:
    """`run_stream` would take "Let me check." as the final output and never run the tool."""
    seen: list[UUID] = []

    async def speaks_first(messages: list[ModelMessage], info: AgentInfo) -> _Stream:
        if _returned(messages):
            yield "It is 45 kg."
        else:
            yield "Let me check."
            yield _tool_call("lookup")

    gateway = _gateway(FakeLlmCallsRepository(), seen)

    with gateway.tool_agent.override(model=FunctionModel(stream_function=speaks_first)):
        chunks, end = await _collect(_stream(gateway))

    assert seen == [_USER]
    assert chunks == ["It is 45 kg."]
    assert end.result.output == "It is 45 kg."


async def test_text_before_the_first_tool_result_is_dropped() -> None:
    """B40: no "Let me check." before the history is read; what is saved is what was sent."""

    async def speaks_first(messages: list[ModelMessage], info: AgentInfo) -> _Stream:
        if _returned(messages):
            yield "It is 45 kg."
        else:
            yield "Let me check."
            yield _tool_call("lookup")

    repository = FakeLlmCallsRepository()
    gateway = _gateway(repository)

    with gateway.tool_agent.override(model=FunctionModel(stream_function=speaks_first)):
        chunks, end = await _collect(_stream(gateway))

    assert "".join(chunks) == "It is 45 kg."
    assert end.result.output == "".join(chunks)


async def test_a_run_with_no_tool_call_sends_its_text_once_at_request_end() -> None:
    async def answers_at_once(messages: list[ModelMessage], info: AgentInfo) -> _Stream:
        yield "Your bench "
        yield "is 45 kg."

    gateway = _gateway(FakeLlmCallsRepository())

    with gateway.tool_agent.override(model=FunctionModel(stream_function=answers_at_once)):
        chunks, end = await _collect(_stream(gateway))

    assert chunks == ["Your bench is 45 kg."]
    assert end.result.output == "Your bench is 45 kg."


async def test_text_after_the_first_tool_result_streams_in_pieces() -> None:
    gateway = _gateway(FakeLlmCallsRepository())

    with gateway.tool_agent.override(model=FunctionModel(stream_function=_tool_then_answer)):
        chunks, _ = await _collect(_stream(gateway))

    assert chunks == ["Your bench ", "is 45 kg."]


async def test_text_of_a_later_request_is_set_apart_from_the_one_before() -> None:
    async def checks_twice(messages: list[ModelMessage], info: AgentInfo) -> _Stream:
        returned = len(_returned(messages))
        if returned == 0:
            yield _tool_call("lookup", "1")
        elif returned == 1:
            yield "Checking more."
            yield _tool_call("lookup", "2")
        else:
            yield "It is 45 kg."

    gateway = _gateway(FakeLlmCallsRepository())

    with gateway.tool_agent.override(model=FunctionModel(stream_function=checks_twice)):
        chunks, end = await _collect(_stream(gateway))

    assert "".join(chunks) == "Checking more.\n\nIt is 45 kg."
    assert end.result.output == "".join(chunks)


async def test_a_run_that_hits_the_request_cap_before_a_tool_result_sends_nothing() -> None:
    repository = FakeLlmCallsRepository()
    gateway = _gateway(repository)

    async def checks_forever(messages: list[ModelMessage], info: AgentInfo) -> _Stream:
        yield "Let me check."
        yield _tool_call("lookup")

    with gateway.tool_agent.override(model=FunctionModel(stream_function=checks_forever)):
        chunks, end = await _collect(_stream(gateway, tool_loop=ToolLoop(max_requests=1)))

    assert chunks == []
    assert end.result.output is None
    assert end.result.outcome is LlmCallOutcome.ERROR
    assert [row.outcome for row in repository.recorded] == [LlmCallOutcome.ERROR]


async def _opens_then_checks(messages: list[ModelMessage], info: AgentInfo) -> _Stream:
    if _returned(messages):
        yield "It is 45 kg."
    else:
        yield "Let me check."
        yield _tool_call("lookup")


async def _answers_at_once(messages: list[ModelMessage], info: AgentInfo) -> _Stream:
    yield "\n"
    yield "Your bench "
    yield "is 45 kg."


async def _checks_twice(messages: list[ModelMessage], info: AgentInfo) -> _Stream:
    returned = len(_returned(messages))
    if returned == 0:
        yield _tool_call("lookup", "1")
    elif returned == 1:
        yield "Checking more."
        yield _tool_call("lookup", "2")
    else:
        yield "It is 45 kg."


async def _opens_with_blank_then_checks(messages: list[ModelMessage], info: AgentInfo) -> _Stream:
    if _returned(messages):
        yield "  "
        yield "It is 45 kg."
    else:
        yield "80 kg, let me check."
        yield _tool_call("lookup")
        yield "And more."


@pytest.mark.parametrize(
    "script",
    [_opens_then_checks, _answers_at_once, _checks_twice, _opens_with_blank_then_checks],
    ids=["opening-with-a-tool-call", "no-tool-call", "a-later-request", "blank-text-first"],
)
async def test_shown_text_matches_what_the_stream_sends(
    script: Callable[[list[ModelMessage], AgentInfo], _Stream],
) -> None:
    """The smoke grader reads a finished run with `shown_text`, the app streams it with
    `stream_run_text`: one rule, so the grader grades what the athlete sees (#702)."""
    agent: Agent[None, str] = Agent(FunctionModel(stream_function=script))

    @agent.tool_plain
    def lookup() -> str:
        """Says what the athlete lifted."""
        return "45 kg"

    sent: list[str] = []

    async def put(text: str) -> None:
        sent.append(text)

    async with agent.iter("How is my bench going?") as run:
        await stream_run_text(run, put)
    assert run.result is not None

    assert shown_text(run.result.all_messages()) == "".join(sent)
    assert "".join(sent)


async def test_the_tool_reads_the_user_the_gateway_was_given() -> None:
    seen: list[UUID] = []
    gateway = _gateway(FakeLlmCallsRepository(), seen)

    with gateway.tool_agent.override(model=FunctionModel(stream_function=_tool_then_answer)):
        await _collect(_stream(gateway))

    assert seen == [_USER]


async def test_one_row_sums_every_request_in_the_loop() -> None:
    async def answers_at_once(messages: list[ModelMessage], info: AgentInfo) -> _Stream:
        yield "Your bench "
        yield "is 45 kg."

    direct = FakeLlmCallsRepository()
    looped = FakeLlmCallsRepository()
    direct_gateway = _gateway(direct)
    looped_gateway = _gateway(looped)

    with direct_gateway.tool_agent.override(model=FunctionModel(stream_function=answers_at_once)):
        await _collect(_stream(direct_gateway))
    with looped_gateway.tool_agent.override(model=FunctionModel(stream_function=_tool_then_answer)):
        await _collect(_stream(looped_gateway))

    (row,) = looped.recorded
    assert row.outcome is LlmCallOutcome.SUCCESS
    assert row.template_id == "gym.answer"
    assert row.user_id == _USER
    assert row.input_tokens > direct.recorded[0].input_tokens


def _sse(*events: dict[str, object]) -> httpx2.Response:
    lines = "".join(f"data: {json.dumps(event)}\n\n" for event in events)
    return httpx2.Response(
        200,
        headers={"content-type": "text/event-stream"},
        content=f"{lines}data: [DONE]\n\n".encode(),
    )


def _chunk(delta: dict[str, object], finish: str | None, cost: float) -> dict[str, object]:
    return {
        "id": "gen-1",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "z-ai/glm-5.3-flash",
        "provider": "Wafer",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15, "cost": cost},
    }


async def test_one_row_sums_the_cost_openrouter_reports_for_each_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The request reaches only the mock transport, never OpenRouter (ADR-0013).
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)
    requests: list[bytes] = []

    def respond(request: httpx2.Request) -> httpx2.Response:
        requests.append(request.content)
        if len(requests) == 1:
            call = {
                "index": 0,
                "id": "call-1",
                "type": "function",
                "function": {"name": "lookup", "arguments": "{}"},
            }
            return _sse(
                _chunk({"role": "assistant", "tool_calls": [call]}, "tool_calls", cost=0.001)
            )
        return _sse(_chunk({"role": "assistant", "content": "It is 45 kg."}, "stop", cost=0.002))

    repository = FakeLlmCallsRepository()
    gateway = OpenRouterGateway(
        _settings(),
        repository,
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(respond)),
        toolset=build_toolset(_server([])),
    )

    _, end = await _collect(_stream(gateway))

    assert end.result.output == "It is 45 kg."
    assert len(requests) == 2
    (row,) = repository.recorded
    assert row.cost == Decimal("0.003")
    assert row.input_tokens == 20
    assert row.output_tokens == 10


async def test_one_row_on_error_when_the_model_fails() -> None:
    repository = FakeLlmCallsRepository()
    gateway = _gateway(repository)

    async def fails(messages: list[ModelMessage], info: AgentInfo) -> _Stream:
        nothing: tuple[str, ...] = ()
        for chunk in nothing:
            yield chunk
        raise RuntimeError("upstream is down")

    with gateway.tool_agent.override(model=FunctionModel(stream_function=fails)):
        chunks, end = await _collect(_stream(gateway))

    assert chunks == []
    assert end.result.output is None
    assert end.result.outcome is LlmCallOutcome.ERROR
    assert [row.outcome for row in repository.recorded] == [LlmCallOutcome.ERROR]


async def test_one_row_on_timeout_when_the_model_stalls() -> None:
    repository = FakeLlmCallsRepository()
    gateway = _gateway(repository)

    async def stalls(messages: list[ModelMessage], info: AgentInfo) -> _Stream:
        await asyncio.sleep(10)
        yield "too late"

    with gateway.tool_agent.override(model=FunctionModel(stream_function=stalls)):
        _, end = await _collect(_stream(gateway, timeout_seconds=0.01))

    assert end.result.outcome is LlmCallOutcome.TIMEOUT
    assert [row.outcome for row in repository.recorded] == [LlmCallOutcome.TIMEOUT]


async def test_a_tool_that_keeps_failing_ends_as_an_error_and_leaks_nothing() -> None:
    repository = FakeLlmCallsRepository()
    gateway = _gateway(repository)
    told: list[str] = []

    async def keeps_calling(messages: list[ModelMessage], info: AgentInfo) -> _Stream:
        told.append(str(messages[-1]))
        yield _tool_call("broken", str(len(messages)))

    with gateway.tool_agent.override(model=FunctionModel(stream_function=keeps_calling)):
        _, end = await _collect(_stream(gateway))

    assert end.result.outcome is LlmCallOutcome.ERROR
    assert end.result.output is None
    assert [row.outcome for row in repository.recorded] == [LlmCallOutcome.ERROR]
    assert not any(str(_USER) in text or "connection lost" in text for text in told)


async def test_the_request_cap_ends_the_loop_as_an_error_with_one_row() -> None:
    repository = FakeLlmCallsRepository()
    gateway = _gateway(repository)
    requests: list[int] = []

    async def loops(messages: list[ModelMessage], info: AgentInfo) -> _Stream:
        requests.append(len(messages))
        yield _tool_call("lookup", str(len(messages)))

    with gateway.tool_agent.override(model=FunctionModel(stream_function=loops)):
        _, end = await _collect(_stream(gateway))

    assert len(requests) == _LOOP.max_requests
    assert end.result.outcome is LlmCallOutcome.ERROR
    (row,) = repository.recorded
    assert row.outcome is LlmCallOutcome.ERROR
    # What the requests before the cap used is still accounted for.
    assert row.input_tokens > 0


async def test_a_loop_that_ends_with_no_text_is_an_error() -> None:
    repository = FakeLlmCallsRepository()
    gateway = _gateway(repository)

    async def says_nothing(messages: list[ModelMessage], info: AgentInfo) -> _Stream:
        if _returned(messages):
            yield "   "
        else:
            yield _tool_call("lookup")

    with gateway.tool_agent.override(model=FunctionModel(stream_function=says_nothing)):
        _, end = await _collect(_stream(gateway))

    assert end.result.output is None
    assert end.result.outcome is LlmCallOutcome.ERROR


async def test_a_preamble_with_no_answer_after_the_tools_is_an_error() -> None:
    """ "Let me check." is not the answer: the last request must say something."""
    repository = FakeLlmCallsRepository()
    gateway = _gateway(repository)

    async def checks_then_says_nothing(messages: list[ModelMessage], info: AgentInfo) -> _Stream:
        if _returned(messages):
            yield "  "
        else:
            yield "Let me check your history."
            yield _tool_call("lookup")

    with gateway.tool_agent.override(model=FunctionModel(stream_function=checks_then_says_nothing)):
        _, end = await _collect(_stream(gateway))

    assert end.result.output is None
    assert end.result.outcome is LlmCallOutcome.ERROR
    assert [row.outcome for row in repository.recorded] == [LlmCallOutcome.ERROR]


async def test_a_consumer_stopping_early_leaves_one_cancelled_row() -> None:
    repository = FakeLlmCallsRepository()
    gateway = _gateway(repository)

    with gateway.tool_agent.override(model=FunctionModel(stream_function=_tool_then_answer)):
        async with aclosing(_stream(gateway)) as stream:
            async for _ in stream:
                break

    assert [row.outcome for row in repository.recorded] == [LlmCallOutcome.CANCELLED]


async def test_a_gateway_with_no_toolset_fails_a_tool_stream_as_an_error() -> None:
    repository = FakeLlmCallsRepository()
    gateway = OpenRouterGateway(_settings(), repository)

    with gateway.tool_agent.override(model=FunctionModel(stream_function=_tool_then_answer)):
        _, end = await _collect(_stream(gateway))

    assert end.result.outcome is LlmCallOutcome.ERROR
    assert [row.outcome for row in repository.recorded] == [LlmCallOutcome.ERROR]


async def test_a_tool_stream_sends_its_routing_and_effort_in_the_request_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)
    bodies: list[bytes] = []

    def respond(request: httpx2.Request) -> httpx2.Response:
        bodies.append(request.content)
        return httpx2.Response(500)

    gateway = OpenRouterGateway(
        _settings(),
        FakeLlmCallsRepository(),
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(respond)),
        toolset=build_toolset(_server([])),
    )

    await _collect(
        _stream(
            gateway,
            provider=ProviderPreferences(sort="latency"),
            reasoning_effort="low",
            session_id="conversation-key",
        )
    )

    assert bodies
    body = json.loads(bodies[0])
    assert body["provider"]["sort"] == "latency"
    assert body["reasoning"] == {"effort": "low"}
    assert body["session_id"] == "conversation-key"
    assert "lookup" in {tool["function"]["name"] for tool in body["tools"]}


# Cited answers (ADR-0036 #428 amendment): the gateway reads which passages the reply cited from
# the finished loop, through the reader `main.py` gives it, and hands them out on `StreamEnd`.

_PASSAGE = KnowledgeHit(
    chunk_id=uuid4(),
    text="Plan a lighter week every fourth to sixth week.",
    heading_path=("Deload",),
    language=SourceLanguage.EN,
    source_id=uuid4(),
    title="Periodization",
    author="Tudor Bompa",
    evidence_tier=EvidenceTier.COACHING_BOOK,
    source_type=SourceType.BOOK,
    source_url=None,
    attribution=None,
    locator=PageLocator(page=12),
    exercise_id=None,
)


def _cited_gateway(repository: FakeLlmCallsRepository, *, reader: bool = True) -> OpenRouterGateway:
    return OpenRouterGateway(
        _settings(),
        repository,
        toolset=build_toolset(knowledge_server([_PASSAGE])),
        citations=cited_sources if reader else None,
    )


def _call(name: str, args: object, call_id: str) -> DeltaToolCalls:
    return {0: DeltaToolCall(name=name, json_args=json.dumps(args), tool_call_id=call_id)}


async def _search_cite_answer(messages: list[ModelMessage], info: AgentInfo) -> _Stream:
    returned = _returned(messages)
    if not returned:
        yield _call(SEARCH_KNOWLEDGE_TOOL, {"query": "deload"}, "s")
    elif len(returned) == 1:
        yield _call(CITE_SOURCES_TOOL, {"chunk_ids": [str(_PASSAGE.chunk_id)]}, "c")
    else:
        yield "A lighter week every 4-6 weeks."


async def test_tool_loop_stream_end_carries_cited_sources() -> None:
    gateway = _cited_gateway(FakeLlmCallsRepository())

    with gateway.tool_agent.override(model=FunctionModel(stream_function=_search_cite_answer)):
        _, end = await _collect(_stream(gateway))

    assert end.result.outcome is LlmCallOutcome.SUCCESS
    assert end.sources == (CitedSource.of(_PASSAGE),)


async def test_a_gateway_with_no_citation_reader_cites_nothing() -> None:
    gateway = _cited_gateway(FakeLlmCallsRepository(), reader=False)

    with gateway.tool_agent.override(model=FunctionModel(stream_function=_search_cite_answer)):
        _, end = await _collect(_stream(gateway))

    assert end.result.output == "A lighter week every 4-6 weeks."
    assert end.sources == ()


async def test_a_citation_reader_that_breaks_keeps_the_answer(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Sources are shown beside an answer the athlete already read: a reader that raises costs
    the sources, never the answer (#428 review)."""

    def broken(messages: object) -> tuple[CitedSource, ...]:
        raise AssertionError("an unexpected message shape")

    gateway = OpenRouterGateway(
        _settings(),
        FakeLlmCallsRepository(),
        toolset=build_toolset(knowledge_server([_PASSAGE])),
        citations=broken,
    )

    with gateway.tool_agent.override(model=FunctionModel(stream_function=_search_cite_answer)):
        _, end = await _collect(_stream(gateway))

    assert end.result.outcome is LlmCallOutcome.SUCCESS
    assert end.result.output == "A lighter week every 4-6 weeks."
    assert end.sources == ()
    assert "citations could not be read" in caplog.text


async def test_a_failed_loop_cites_nothing() -> None:
    async def cites_then_breaks(messages: list[ModelMessage], info: AgentInfo) -> _Stream:
        if len(_returned(messages)) < 2:
            async for item in _search_cite_answer(messages, info):
                yield item
            return
        raise RuntimeError("upstream went away")

    gateway = _cited_gateway(FakeLlmCallsRepository())

    with gateway.tool_agent.override(model=FunctionModel(stream_function=cites_then_breaks)):
        _, end = await _collect(_stream(gateway))

    assert end.result.outcome is LlmCallOutcome.ERROR
    assert end.sources == ()
