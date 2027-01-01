"""The text of a run that may call tools before it answers (ADR-0010, ticket #421), streamed from
the model requests in turn; text written before the run's first tool result is held and dropped
when its request calls a tool (#666). `run_stream` would take the first text as the final
output, so a tool call after "Let me check." would never run (Pydantic AI, `docs/agent.md`);
`iter` runs it all."""

import logging
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from pydantic_ai import (
    Agent,
    AgentRun,
    PartDeltaEvent,
    PartStartEvent,
    TextPart,
    TextPartDelta,
    ToolCallPart,
)
from pydantic_ai.messages import AgentStreamEvent, ModelMessage, ModelResponse
from pydantic_ai.toolsets import AbstractToolset

from ai_trainer.domain.knowledge_search import CitedSource

logger = logging.getLogger(__name__)

# Between the text of two model requests, so "Let me check." and the answer don't run together.
REQUEST_BREAK = "\n\n"


def offered[DepsT](
    toolset: AbstractToolset[DepsT], names: frozenset[str] | None
) -> AbstractToolset[DepsT]:
    """The toolset with only the tools `names` holds, so a specialist is never shown, and can't
    call, a tool that isn't its own (ADR-0008 amendment 2027-01-01). `None` offers them all."""
    if names is None:
        return toolset
    return toolset.filtered(lambda _, tool: tool.name in names)


def _text_of(event: AgentStreamEvent) -> str | None:
    """The text one stream event adds to the reply; a tool call or thinking adds none."""
    if isinstance(event, PartStartEvent) and isinstance(event.part, TextPart):
        return event.part.content
    if isinstance(event, PartDeltaEvent) and isinstance(event.delta, TextPartDelta):
        return event.delta.content_delta
    return None


def _is_tool_call(event: AgentStreamEvent) -> bool:
    return isinstance(event, PartStartEvent) and isinstance(event.part, ToolCallPart)


async def stream_run_text(run: AgentRun[Any, str], put: Callable[[str], Awaitable[None]]) -> bool:
    """Hands `put` the text the run's model requests make, in order, with a break between
    requests and no leading blank text. Text written before the run's first tool result is held
    until its request ends: dropped when that request called a tool ("Let me check." before any
    history is read, B40), sent whole when it didn't. After the first result it streams in
    pieces. Whether the last request said anything."""
    said = request_said = results_seen = False
    async for node in run:
        if not Agent.is_model_request_node(node):
            continue
        request_said = called_tool = False
        held: list[str] = []
        async with node.stream(run.ctx) as events:
            async for event in events:
                called_tool = called_tool or _is_tool_call(event)
                text = _text_of(event)
                if not text or (not text.strip() and not request_said):
                    continue
                if not results_seen:
                    held.append(text)
                elif said and not request_said:
                    await put(REQUEST_BREAK + text)
                else:
                    await put(text)
                request_said = True
        if not results_seen and not called_tool and held:
            await put("".join(held))
        request_said = request_said and (results_seen or not called_tool)
        results_seen = results_seen or called_tool
        said = said or request_said
    return request_said


def _said_in(response: ModelResponse) -> str:
    """A finished request's text as `stream_run_text` sends it, which skips blank pieces before
    the first words. A finished part has merged its pieces, so its leading whitespace goes."""
    return "".join(part.content for part in response.parts if isinstance(part, TextPart)).lstrip()


def shown_text(messages: Sequence[ModelMessage]) -> str:
    """The text the athlete was shown for a finished run, by `stream_run_text`'s rule: a
    request before the run's first tool result that called a tool shows nothing, and the
    requests that spoke are joined with a break. The smoke grader reads a run with it, so it
    grades what the app showed (#702)."""
    shown: list[str] = []
    results_seen = False
    for message in messages:
        if not isinstance(message, ModelResponse):
            continue
        called_tool = any(isinstance(part, ToolCallPart) for part in message.parts)
        said = _said_in(message)
        if said and (results_seen or not called_tool):
            shown.append(said)
        results_seen = results_seen or called_tool
    return REQUEST_BREAK.join(shown)


# Reads which knowledge passages a finished tool loop's reply cited (`mcp/citations.py`, ADR-0036
# #428 amendment). `main.py` hands it over with the toolset, since `llm` doesn't import `mcp`.
type CitationReader = Callable[[Sequence[ModelMessage]], tuple[CitedSource, ...]]


def read_citations(
    reader: CitationReader, messages: Sequence[ModelMessage]
) -> tuple[CitedSource, ...]:
    """The sources sit beside an answer the athlete already read, so a reader that breaks costs
    the sources, never the answer (#428 review)."""
    try:
        return reader(messages)
    except Exception:
        # No exception text or trace: either could quote a passage or the reply (ADR-0030).
        logger.warning("citations could not be read; the reply is kept without sources")
        return ()
