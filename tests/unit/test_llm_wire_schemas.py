"""The output schemas as OpenRouter receives them (#1073). Pydantic AI claims `strict: true` only
for a schema that qualifies; these pin that, so a library upgrade that changes it is noticed."""

import json
from pathlib import Path
from typing import Any

import httpx2
import pytest
from pydantic_ai import Agent, models
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.models.openrouter import OpenRouterModel
from pydantic_ai.providers.openrouter import OpenRouterProvider

from ai_trainer.domain.sports.registry import default_sport_registry
from ai_trainer.llm import prompts
from ai_trainer.llm.conversation import build_prompt_registry
from ai_trainer.llm.prompts.registry import output_types
from ai_trainer.llm.router import ACTIVE_ROUTER_VERSION, ROUTER_TEMPLATE_ID


async def _sent_output_tools(
    monkeypatch: pytest.MonkeyPatch, template_id: str, version: int
) -> list[dict[str, Any]]:
    """The output tools of the one request a template's run sends, answered with a 400."""
    # The guard is lifted for a transport that never reaches the network (ADR-0013).
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)
    sent: list[httpx2.Request] = []

    def refuse(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        return httpx2.Response(400, json={"error": {"message": "refused", "code": 400}})

    registry = build_prompt_registry(Path(prompts.__file__).parent, default_sport_registry())
    provider = OpenRouterProvider(
        api_key="test-key",
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(refuse)),
    )
    agent = Agent(
        OpenRouterModel("test/model", provider=provider),
        output_type=output_types(registry.get(template_id, version).output_type),
    )
    with pytest.raises(ModelHTTPError):
        await agent.run("hello")

    [request] = sent
    return [tool["function"] for tool in json.loads(request.content)["tools"]]


async def test_the_active_router_schema_is_sent_strict(monkeypatch: pytest.MonkeyPatch) -> None:
    [tool] = await _sent_output_tools(monkeypatch, ROUTER_TEMPLATE_ID, ACTIVE_ROUTER_VERSION)

    assert tool["strict"] is True
    assert tool["parameters"]["additionalProperties"] is False
    intent = tool["parameters"]["$defs"]["Intent"]
    assert intent["additionalProperties"] is False
    assert intent["required"] == ["kind", "sport", "span", "confidence"]


async def test_an_extraction_schema_is_not_claimed_strict(monkeypatch: pytest.MonkeyPatch) -> None:
    """Its optional fields break the strict rules, so claiming `strict` would be false."""
    tools = await _sent_output_tools(monkeypatch, "climbing.extract", 7)

    assert [tool["name"] for tool in tools] == [
        "final_result_ClimbingExtraction",
        "final_result_ClimbingQuestion",
    ]
    assert all("strict" not in tool for tool in tools)
