"""`get_active_plan` through FastMCP's in-memory `Client(server)` (ADR-0010, ticket #1087): the
athlete's own active plan with its rest days worked out in code, a hint when there is none, and a
run that survives arguments the schema refuses."""

from datetime import date
from typing import Any
from uuid import UUID

import pytest
from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError
from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel

from ai_trainer.application.active_plan import ActivePlanPage, ActivePlanReader
from ai_trainer.application.training_history import TrainingHistory
from ai_trainer.domain.plans import TrainingPlan
from ai_trainer.domain.sports.registry import SportRegistry, default_sport_registry
from ai_trainer.mcp.identity import USER_ID_META_KEY
from ai_trainer.mcp.results import ToolResult
from ai_trainer.mcp.server import build_mcp_server
from ai_trainer.mcp.toolset import build_toolset
from tests.mcp_support import NoSessions, no_exercise_tools
from tests.plan_support import (
    START,
    FixedPlans,
    explained_plan,
    sports_without_cycling_plans,
    stored_plan,
)

_ALICE = UUID("00000000-0000-4000-8000-000000001087")
_BOB = UUID("00000000-0000-4000-8000-000000001088")
_TOOL = "get_active_plan"
_MONDAY = START.isoformat()


def _server(
    plans: dict[UUID, list[TrainingPlan]] | None = None, sports: SportRegistry | None = None
) -> FastMCP:
    sports = sports or default_sport_registry()
    if plans is None:
        plans = {_ALICE: [stored_plan("gym", explained_plan("Alice's gym base"))]}
    return build_mcp_server(
        TrainingHistory(NoSessions(), sports, NoSessions()),
        *no_exercise_tools(),
        plans=ActivePlanReader(FixedPlans(plans), sports),
    )


async def _call(
    user_id: UUID = _ALICE, server: FastMCP | None = None, **args: Any
) -> ToolResult[ActivePlanPage]:
    async with Client(server or _server()) as client:
        result = await client.call_tool(
            _TOOL, {"day": _MONDAY} | args, meta={USER_ID_META_KEY: str(user_id)}
        )
    return ToolResult[ActivePlanPage].model_validate(result.structured_content)


# AC 2
async def test_a_sport_with_no_active_plan_fails_with_a_hint_to_offer_one() -> None:
    result = await _call(sport="climbing")

    assert (result.success, result.data) == (False, None)
    assert result.recovery_hint is not None
    assert "no active plan" in result.recovery_hint
    assert "offer" in result.recovery_hint.lower()
    assert "climbing plan" in result.recovery_hint
    # The plan they do have is named as a sport only, so the reply can't describe it by mistake.
    assert "gym" in result.recovery_hint
    assert "Alice's gym base" not in result.recovery_hint


async def test_an_athlete_with_no_plan_at_all_is_offered_the_sports_that_have_plans() -> None:
    result = await _call(server=_server({}, sports_without_cycling_plans()))

    assert result.success is False
    assert result.recovery_hint is not None
    assert "climbing plan" in result.recovery_hint
    assert "gym plan" in result.recovery_hint
    assert "cycling" not in result.recovery_hint


async def test_a_sport_that_has_no_plans_yet_is_not_offered_one() -> None:
    result = await _call(sport="cycling", server=_server(sports=sports_without_cycling_plans()))

    assert result.success is False
    assert result.recovery_hint is not None
    assert "can't be made" in result.recovery_hint


async def test_a_cycling_plan_is_offered() -> None:
    result = await _call(sport="cycling")

    assert result.success is False
    assert result.recovery_hint is not None
    assert "cycling plan" in result.recovery_hint
    assert "can't be made" not in result.recovery_hint


async def test_the_week_names_every_day_and_its_rest_days() -> None:
    result = await _call(sport="gym")

    assert result.data is not None
    (plan,) = result.data.plans
    assert (plan.title, plan.day_is, plan.week.number) == ("Alice's gym base", "in_plan", 1)
    thursday = plan.week.days[3]
    assert (thursday.weekday, thursday.date, thursday.rest) == (
        "Thursday",
        date(2027, 1, 7),
        True,
    )


async def test_an_unknown_sport_names_the_known_ones() -> None:
    result = await _call(sport="rowing")

    assert result.success is False
    assert result.recovery_hint is not None
    assert "climbing, gym, cycling" in result.recovery_hint


async def test_one_athletes_plan_is_never_read_for_another() -> None:
    bobs = {_BOB: [stored_plan("gym", explained_plan("Bob's secret plan"))]}

    result = await _call(server=_server(bobs))

    assert result.success is False
    assert "Bob" not in result.model_dump_json()
    assert "sports: gym" not in result.model_dump_json()


async def test_missing_identity_raises_tool_error() -> None:
    async with Client(_server()) as client:
        with pytest.raises(ToolError):
            await client.call_tool(_TOOL, {"day": _MONDAY})


class _Deps:
    user_id = _ALICE


async def test_a_run_through_the_real_hook_reads_the_signed_in_athletes_plan() -> None:
    agent: Agent[Any, str] = Agent(
        TestModel(call_tools=[_TOOL], custom_output_text="Done."),
        toolsets=[build_toolset(_server()).filtered(lambda _, tool: tool.name == _TOOL)],
    )

    result = await agent.run("my plan?", deps=_Deps())

    assert result.output == "Done."
    assert str(_ALICE) not in str(result.all_messages())


async def test_a_call_the_schema_refuses_leaves_the_run_recoverable() -> None:
    def model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        calls = sum(
            isinstance(part, ToolCallPart)
            for message in messages
            if isinstance(message, ModelResponse)
            for part in message.parts
        )
        if calls < 2:
            day = "Thursday" if calls == 0 else _MONDAY
            return ModelResponse(parts=[ToolCallPart(_TOOL, {"day": day})])
        return ModelResponse(parts=[TextPart("Done.")])

    agent: Agent[Any, str] = Agent(FunctionModel(model), toolsets=[build_toolset(_server())])

    result = await agent.run("my plan?", deps=_Deps())

    assert result.output == "Done."
    assert "Alice's gym base" in str(result.all_messages())
