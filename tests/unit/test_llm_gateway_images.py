import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import BaseModel
from pydantic_ai import Agent, ModelMessage, ModelResponse, TextPart, models
from pydantic_ai.messages import BinaryContent, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.instrumented import InstrumentationSettings

from ai_trainer.application.budgeted_gateways import BudgetedLlmGateway
from ai_trainer.application.model_budget import ModelCallBudget
from ai_trainer.application.ports.llm_gateway import ImageInput, StreamEnd, TextChunk
from ai_trainer.domain.llm_calls import LlmCallOutcome
from ai_trainer.llm.debug_log import LlmDebugLog
from ai_trainer.llm.gateway import OpenRouterGateway
from ai_trainer.llm.image_inputs import user_prompt
from ai_trainer.llm.prompts.registry import PromptRegistry
from ai_trainer.llm.prompts.template import ImagesNotAllowedError, PromptTemplate
from ai_trainer.main import _build_tracer_provider, create_app
from tests.chat_support import FixedClock
from tests.unit.test_llm_gateway import FakeLlmCallsRepository, Greeting, _settings
from tests.unit.test_main import UNREACHABLE_ENDPOINT
from tests.unit.test_main import _settings as _main_settings

JPEG = b"\xff\xd8\xff\xe0 fake jpeg bytes \x00\x01\x02" * 3
IMAGE = ImageInput(data=JPEG, media_type="image/jpeg")


@pytest.fixture(autouse=True)
def _allow_fake_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)


def _registry(tmp_path: Path) -> PromptRegistry:
    registry = PromptRegistry(root=tmp_path)
    for template_id, takes in (("machine.read", True), ("plain.read", False)):
        registry.register(
            PromptTemplate(
                id=template_id,
                version=1,
                locale="en",
                deps_type=BaseModel,
                output_type=Greeting,
                model_settings_key="router_model",
                takes_images=takes,
            )
        )
    return registry


def _gateway(tmp_path: Path, **kwargs: Any) -> tuple[OpenRouterGateway, FakeLlmCallsRepository]:
    repo = FakeLlmCallsRepository()
    return OpenRouterGateway(_settings(), repo, registry=_registry(tmp_path), **kwargs), repo


class _Seen:
    def __init__(self) -> None:
        self.prompts: list[Any] = []

    def respond(self, messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        for message in messages:
            for part in getattr(message, "parts", []):
                if isinstance(part, UserPromptPart):
                    self.prompts.append(part.content)
        return ModelResponse(parts=[TextPart('{"text": "ok"}')])

    async def stream(self, messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[str]:
        self.respond(messages, info)
        yield "ok"


async def _run(gateway: OpenRouterGateway, template_id: str, **kwargs: Any) -> Any:
    return await gateway.run(
        user_id=uuid4(),
        template_id=template_id,
        template_version=1,
        model_id="z-ai/glm-5.3-flash",
        output_type=Greeting,
        instructions="Read the machine.",
        prompt="what machine is this",
        **kwargs,
    )


def test_image_input_repr_hides_bytes() -> None:
    assert "fake jpeg" not in repr(IMAGE)
    assert "image/jpeg" in repr(IMAGE)


async def test_run_sends_image_binary_content_beside_prompt(tmp_path: Path) -> None:
    gateway, _ = _gateway(tmp_path)
    seen = _Seen()
    with gateway.agent.override(model=FunctionModel(seen.respond)):
        result = await _run(gateway, "machine.read", images=[IMAGE])

    assert result.outcome is LlmCallOutcome.SUCCESS
    [content] = seen.prompts
    assert content[0] == "what machine is this"
    assert content[1] == BinaryContent(data=JPEG, media_type="image/jpeg")


async def test_stream_sends_image_binary_content_beside_prompt(tmp_path: Path) -> None:
    gateway, _ = _gateway(tmp_path)
    seen = _Seen()
    with gateway.agent.override(model=FunctionModel(stream_function=seen.stream)):
        events = [
            event
            async for event in gateway.stream(
                user_id=uuid4(),
                template_id="machine.read",
                template_version=1,
                model_id="z-ai/glm-5.3-flash",
                instructions="Read it.",
                prompt="what machine is this",
                images=[IMAGE],
            )
        ]

    assert isinstance(events[0], TextChunk)
    assert isinstance(events[-1], StreamEnd)
    [content] = seen.prompts
    assert content[1] == BinaryContent(data=JPEG, media_type="image/jpeg")


async def test_no_images_leaves_prompt_a_plain_string(tmp_path: Path) -> None:
    gateway, _ = _gateway(tmp_path)
    seen = _Seen()
    with gateway.agent.override(model=FunctionModel(seen.respond)):
        await _run(gateway, "plain.read")

    assert seen.prompts == ["what machine is this"]


async def test_image_to_template_without_declaration_raises_before_request(
    tmp_path: Path,
) -> None:
    gateway, repo = _gateway(tmp_path)
    seen = _Seen()
    with gateway.agent.override(model=FunctionModel(seen.respond)):
        with pytest.raises(ImagesNotAllowedError):
            await _run(gateway, "plain.read", images=[IMAGE])
        with pytest.raises(ImagesNotAllowedError):
            [
                event
                async for event in gateway.stream(
                    user_id=uuid4(),
                    template_id="plain.read",
                    template_version=1,
                    model_id="z-ai/glm-5.3-flash",
                    instructions="x",
                    prompt="y",
                    images=[IMAGE],
                )
            ]

    assert seen.prompts == []
    assert repo.recorded == []


async def test_image_to_an_unregistered_template_raises_before_request(tmp_path: Path) -> None:
    gateway, repo = _gateway(tmp_path)
    with pytest.raises(ImagesNotAllowedError):
        await _run(gateway, "never.registered", images=[IMAGE])
    assert repo.recorded == []


async def test_image_without_a_registry_raises_before_request() -> None:
    repo = FakeLlmCallsRepository()
    gateway = OpenRouterGateway(_settings(), repo)
    with pytest.raises(ImagesNotAllowedError):
        await _run(gateway, "machine.read", images=[IMAGE])
    assert repo.recorded == []


async def test_debug_log_records_image_media_type_and_size_only(tmp_path: Path) -> None:
    import base64

    directory = tmp_path / "log"
    log = LlmDebugLog(directory, FixedClock())
    gateway, _ = _gateway(tmp_path, debug_log=log)
    seen = _Seen()
    with gateway.agent.override(model=FunctionModel(seen.respond)):
        await _run(gateway, "machine.read", images=[IMAGE])
    await log.drained()

    [path] = directory.glob("*.jsonl")
    text = path.read_text()
    assert "image/jpeg" in text
    assert f"{len(JPEG)} bytes" in text
    assert base64.b64encode(JPEG).decode() not in text
    assert json.loads(text.splitlines()[0])["messages"]


async def test_budgeted_gateway_passes_images_through(tmp_path: Path) -> None:
    gateway, _ = _gateway(tmp_path)
    budget = ModelCallBudget(FixedClock(), per_hour=10, in_flight=2)
    wrapped = BudgetedLlmGateway(gateway, budget)
    seen = _Seen()
    with gateway.agent.override(model=FunctionModel(seen.respond, stream_function=seen.stream)):
        await wrapped.run(
            user_id=uuid4(),
            template_id="machine.read",
            template_version=1,
            model_id="z-ai/glm-5.3-flash",
            output_type=Greeting,
            instructions="x",
            prompt="p",
            images=[IMAGE],
        )
        events = [
            e
            async for e in wrapped.stream(
                user_id=uuid4(),
                template_id="machine.read",
                template_version=1,
                model_id="z-ai/glm-5.3-flash",
                instructions="x",
                prompt="p",
                images=[IMAGE],
            )
        ]

    assert len(seen.prompts) == 2
    assert events


async def test_image_traces_keep_include_content_false(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The setting is the one the app itself passes to `Agent.instrument_all`, not one the test
    # picks, so flipping production to `include_content=True` fails here (ADR-0037 invariant 1).
    app_settings: list[InstrumentationSettings] = []
    monkeypatch.setattr(Agent, "instrument_all", staticmethod(app_settings.append))
    create_app(_main_settings(otel_enabled=True, otel_exporter_otlp_endpoint=UNREACHABLE_ENDPOINT))
    monkeypatch.undo()
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)
    [production] = app_settings
    assert production.include_content is False

    exporter = InMemorySpanExporter()
    provider = _build_tracer_provider(
        _main_settings(otel_enabled=True, otel_exporter_otlp_endpoint=UNREACHABLE_ENDPOINT),
        span_exporter=exporter,
    )
    assert provider is not None
    settings = InstrumentationSettings(
        tracer_provider=provider, include_content=production.include_content
    )
    gateway, _ = _gateway(tmp_path)
    seen = _Seen()
    Agent.instrument_all(settings)
    try:
        with gateway.agent.override(model=FunctionModel(seen.respond)):
            await _run(gateway, "machine.read", images=[IMAGE])
        provider.force_flush(timeout_millis=2000)
    finally:
        Agent.instrument_all(False)

    import base64

    spans = exporter.get_finished_spans()
    assert spans
    for span in spans:
        serialized = repr(dict(span.attributes or {}))
        assert base64.b64encode(JPEG).decode() not in serialized
        assert "fake jpeg" not in serialized
        assert "what machine is this" not in serialized


async def test_user_prompt_omits_empty_text_part_when_images_present(tmp_path: Path) -> None:
    assert user_prompt("", ()) == ""
    assert user_prompt("", [IMAGE]) == [BinaryContent(data=JPEG, media_type="image/jpeg")]

    gateway, _ = _gateway(tmp_path)
    budgeted = BudgetedLlmGateway(gateway, ModelCallBudget(FixedClock(), per_hour=10, in_flight=2))
    seen = _Seen()
    with gateway.agent.override(model=FunctionModel(seen.respond)):
        result = await budgeted.run(
            user_id=uuid4(),
            template_id="machine.read",
            template_version=1,
            model_id="z-ai/glm-5.3-flash",
            output_type=Greeting,
            instructions="Read the machine.",
            images=[IMAGE],
        )

    assert result.outcome is LlmCallOutcome.SUCCESS
    assert seen.prompts == [[BinaryContent(data=JPEG, media_type="image/jpeg")]]
