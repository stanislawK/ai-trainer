"""How a Pydantic AI specialist uses the server in process (ADR-0010, `docs/research/mcp.md`
R4, R5): `MCPToolset(server)` with no network hop, and a `process_tool_call` hook that sends
the run's user in the request meta."""

from typing import Any, Protocol
from uuid import UUID

from fastmcp import FastMCP
from pydantic_ai import RunContext
from pydantic_ai.mcp import CallToolFunc, MCPToolset
from pydantic_ai.mcp import ToolResult as McpCallResult
from pydantic_ai.toolsets import AbstractToolset

from ai_trainer.application.ports.llm_gateway import ToolCallObserver
from ai_trainer.mcp.identity import USER_ID_META_KEY, MissingUserError


class UserDeps(Protocol):
    """The deps of a specialist that uses MCP tools: the user from the authenticated
    session, or `None` when the run has none. Deps with a `tool_calls` observer have it told."""

    @property
    def user_id(self) -> UUID | None: ...


async def inject_user(
    ctx: RunContext[UserDeps],
    call_tool: CallToolFunc,
    name: str,
    tool_args: dict[str, Any],
) -> McpCallResult:
    """Sends the call with the deps' user in meta. With no user it raises before the call,
    which stops the run: the model gets no retry to work around a missing identity
    (ADR-0010). A watched run hears each call's name and `success` flag, nothing it carried
    (ADR-0039)."""
    user_id = getattr(ctx.deps, "user_id", None)
    if not isinstance(user_id, UUID):
        raise MissingUserError
    # Optional on the deps: only a chat reply's run is watched, an eval's is not.
    observer: ToolCallObserver | None = getattr(ctx.deps, "tool_calls", None)
    finished = observer.tool_started(name) if observer is not None else None
    result = await call_tool(name, tool_args, metadata={USER_ID_META_KEY: str(user_id)})
    if finished is not None and isinstance(result, dict):
        # Every tool answers with the `mcp/results.py` envelope.
        finished(result.get("success") is True)
    return result


def build_toolset(server: FastMCP) -> AbstractToolset[UserDeps]:
    """Every server tool, `search_knowledge` and `cite_sources` included since #428 (ADR-0036
    #428 amendment). All of them only read."""
    # `tool_error_behavior` stays at its default 'retry', so the model can correct
    # schema-invalid arguments (R3).
    toolset: MCPToolset[UserDeps] = MCPToolset(server, process_tool_call=inject_user)
    return toolset
