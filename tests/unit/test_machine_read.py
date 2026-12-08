"""`gym.machine_read` (PRD-0014 B48, ADR-0037): reads a gym machine photo into `MachineReading`,
sending the image only as `BinaryContent`, with no prompt text in Python (ADR-0008), no persona
(ADR-0026), and no field for people, settings or loads (ADR-0037 invariant 4)."""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from pydantic import BaseModel, PostgresDsn, SecretStr, ValidationError
from pydantic_ai import ModelMessage, ModelRequest, ModelResponse, ToolCallPart, models
from pydantic_ai.messages import BinaryContent, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from ai_trainer.application.ports.llm_gateway import ImageInput, LlmGatewayResult
from ai_trainer.application.ports.machine_reader import MachineReaderPort
from ai_trainer.domain.llm_calls import LlmCallOutcome, ProviderPreferences
from ai_trainer.domain.sports.gym.machines import (
    MachineDescription,
    MachineReadDeps,
    MachineReadFailed,
    MachineReading,
)
from ai_trainer.domain.sports.gym.payload import MAX_MACHINE_DESCRIPTION
from ai_trainer.domain.sports.registry import default_sport_registry
from ai_trainer.llm.conversation import build_prompt_registry
from ai_trainer.llm.gateway import OpenRouterGateway
from ai_trainer.llm.machine_read import (
    MACHINE_READ_TEMPLATE_ID,
    MACHINE_READ_VERSION,
    LlmMachineReader,
    MachineReadCall,
    machine_read_template,
)
from ai_trainer.llm.prompts.registry import PromptRegistry
from ai_trainer.settings import Settings
from scripts.check_prompt_literals import find_violations
from tests.unit.test_llm_gateway import FakeLlmCallsRepository

_ROOT = Path(__file__).parents[2]
_PROMPTS_ROOT = _ROOT / "src" / "ai_trainer" / "llm" / "prompts"
_JPEG = b"\xff\xd8\xff\xe0 fake machine photo \x00\x01"
_IMAGE = ImageInput(data=_JPEG, media_type="image/jpeg")
_CALL = MachineReadCall(
    model="z-ai/glm-5.3-flash",
    provider=ProviderPreferences(only=["wafer/us", "parasail/fp8"], sort="latency"),
    reasoning_effort="low",
    timeout_seconds=10.0,
)


def _registry() -> PromptRegistry:
    return build_prompt_registry(_PROMPTS_ROOT, default_sport_registry())


def _settings() -> Settings:
    return Settings(
        _env_file=None,
        database_url=PostgresDsn("postgresql+psycopg://u:p@localhost:5432/db"),
        openrouter_api_key=SecretStr("test-key"),
        eval_judge_model="test/judge-model",
    )


@dataclass
class _RecordingGateway:
    result: LlmGatewayResult[Any]
    calls: list[dict[str, Any]] = field(default_factory=list)

    async def run[OutputT: BaseModel](self, **kwargs: Any) -> LlmGatewayResult[OutputT]:
        self.calls.append(kwargs)
        return self.result

    def stream(self, **kwargs: Any) -> Any:  # pragma: no cover -- never streams
        raise AssertionError("machine reader never streams")


def _reader(gateway: Any) -> LlmMachineReader:
    return LlmMachineReader(registry=_registry(), gateway=gateway, call=_CALL)


async def test_plate_less_leg_press_returns_kind_with_no_brand_or_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC 2: A plate-less leg press returns a kind and no brand or model."""
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)
    seen_prompts: list[Any] = []

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        request = messages[0]
        assert isinstance(request, ModelRequest)
        for part in request.parts:
            if isinstance(part, UserPromptPart):
                seen_prompts.append(part.content)
        [tool] = [t.name for t in info.output_tools]
        return ModelResponse(
            parts=[
                ToolCallPart(
                    tool,
                    {
                        "is_machine": True,
                        "kind": "  leg press ",
                        "brand": "  ",
                        "model": "",
                        "description": " White angled leg press with a black footplate. ",
                        "likely_exercises": [" Leg Press ", "", "Single-Leg Press"],
                    },
                )
            ]
        )

    calls = FakeLlmCallsRepository()
    gateway = OpenRouterGateway(_settings(), calls, registry=_registry())
    athlete = uuid4()

    with gateway.agent.override(model=FunctionModel(respond)):
        reading = await _reader(gateway).read(user_id=athlete, image=_IMAGE)

    assert isinstance(reading, MachineReading)
    assert reading.is_machine is True
    assert reading.kind == "leg press"
    assert reading.brand is None
    assert reading.model is None
    assert reading.description == "White angled leg press with a black footplate."
    assert reading.likely_exercises == ["Leg Press", "Single-Leg Press"]
    assert reading.to_description() == MachineDescription(
        kind="leg press",
        brand=None,
        model=None,
        description="White angled leg press with a black footplate.",
    )
    assert seen_prompts == [[BinaryContent(data=_JPEG, media_type="image/jpeg")]]
    [row] = calls.recorded
    assert (row.user_id, row.template_id, row.template_version, row.model) == (
        athlete,
        MACHINE_READ_TEMPLATE_ID,
        MACHINE_READ_VERSION,
        "z-ai/glm-5.3-flash",
    )


async def test_bench_with_no_machine_returns_is_machine_false(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC 3: Edge: a bench with no machine returns `is_machine` false."""
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        [tool] = [t.name for t in info.output_tools]
        return ModelResponse(
            parts=[
                ToolCallPart(
                    tool,
                    {
                        "is_machine": False,
                        "kind": "weight bench",
                        "brand": "Matrix",
                        "model": "Bench",
                        "description": "Adjustable black bench.",
                        "likely_exercises": ["Bench Press"],
                    },
                )
            ]
        )

    gateway = OpenRouterGateway(_settings(), FakeLlmCallsRepository(), registry=_registry())

    with gateway.agent.override(model=FunctionModel(respond)):
        reading = await _reader(gateway).read(user_id=uuid4(), image=_IMAGE)

    assert reading == MachineReading(
        is_machine=False,
        kind=None,
        brand=None,
        model=None,
        description=None,
        likely_exercises=[],
    )
    assert reading.to_description() is None


def test_prompt_text_lives_only_in_template_file() -> None:
    """AC 4: The prompt text lives only in the template file."""
    assert find_violations(Path("src")) == []
    body = (_PROMPTS_ROOT / MACHINE_READ_TEMPLATE_ID / "v1.en.md").read_text().lower()
    assert "machine" in body
    assert "placard" in body
    assert "model" in body
    assert "300" in body
    assert "people" in body or "person" in body
    assert "load" in body


def test_machine_read_template_declares_images_no_persona_and_zero_temp() -> None:
    """AC 4 & ADR-0037: template takes images, omits persona, samples at 0 with 2 retries."""
    template = machine_read_template()
    registry = _registry()

    assert registry.versions(MACHINE_READ_TEMPLATE_ID) == [MACHINE_READ_VERSION]
    assert registry.get(MACHINE_READ_TEMPLATE_ID, MACHINE_READ_VERSION) == template
    assert template.id == MACHINE_READ_TEMPLATE_ID
    assert template.version == MACHINE_READ_VERSION
    assert template.takes_images is True
    assert template.persona is False
    assert template.temperature == 0
    assert template.output_retries == 2
    assert template.deps_type is MachineReadDeps
    assert template.output_type is MachineReading

    settings = _settings()
    assert getattr(settings, template.model_settings_key) == "z-ai/glm-5.3-flash"
    assert getattr(settings, template.provider_settings_key or "") == ProviderPreferences(
        only=["wafer/us", "parasail/fp8"], sort="latency"
    )
    assert getattr(settings, template.reasoning_effort_settings_key or "") == "low"

    rendered = registry.render_instructions(
        MACHINE_READ_TEMPLATE_ID, MACHINE_READ_VERSION, MachineReadDeps()
    )
    assert "training companion" not in rendered
    assert "read a gym machine photo" in rendered.lower()


def test_machine_reading_schema_forbids_people_settings_and_loads() -> None:
    """AC 4 & ADR-0037 invariant 4: strict schema, no extra fields, kind required when machine."""
    assert set(MachineReading.model_fields) == {
        "is_machine",
        "kind",
        "brand",
        "model",
        "description",
        "likely_exercises",
    }
    schema = MachineReading.model_json_schema()
    assert schema["additionalProperties"] is False
    assert schema["properties"]["likely_exercises"]["maxItems"] == 3
    assert any(
        variant.get("maxLength") == MAX_MACHINE_DESCRIPTION
        for variant in schema["properties"]["description"]["anyOf"]
    )

    padded = MachineReading(
        is_machine=True, kind="leg press", description=f"  {'x' * MAX_MACHINE_DESCRIPTION}  "
    )
    assert padded.description == "x" * MAX_MACHINE_DESCRIPTION

    with pytest.raises(ValidationError):
        MachineReading(
            is_machine=True, kind="leg press", description="x" * (MAX_MACHINE_DESCRIPTION + 1)
        )

    with pytest.raises(ValidationError):
        MachineReading.model_validate({"is_machine": True, "kind": 123})

    for extra_key in ("people", "faces", "settings", "loads", "weight_kg", "pin_position"):
        with pytest.raises(ValidationError):
            MachineReading.model_validate(
                {"is_machine": True, "kind": "leg press", extra_key: "unexpected"}
            )

    with pytest.raises(ValidationError):
        MachineReading(is_machine=True, kind="   ")

    with pytest.raises(ValidationError):
        MachineReading(is_machine=True, kind="leg press", likely_exercises=["a", "b", "c", "d"])

    with pytest.raises(ValidationError):
        MachineReading.model_validate(
            {"is_machine": True, "kind": "leg press", "likely_exercises": "Lat Pulldown"}
        )

    with pytest.raises(ValidationError):
        MachineReading.model_validate(
            {"is_machine": True, "kind": "leg press", "likely_exercises": [123]}
        )

    with pytest.raises(ValidationError):
        MachineReadDeps.model_validate({"user_id": "secret"})


async def test_reader_forwards_image_and_settings_and_maps_outcomes() -> None:
    expected = MachineReading(
        is_machine=True, kind="lat pulldown", likely_exercises=["Lat Pulldown"]
    )
    gateway = _RecordingGateway(
        LlmGatewayResult(output=expected, friendly_error=None, outcome=LlmCallOutcome.SUCCESS)
    )
    reader: MachineReaderPort = _reader(gateway)
    athlete = uuid4()

    result = await reader.read(user_id=athlete, image=_IMAGE)

    assert result == expected
    [call] = gateway.calls
    assert call["user_id"] == athlete
    assert (call["template_id"], call["template_version"], call["model_id"]) == (
        MACHINE_READ_TEMPLATE_ID,
        MACHINE_READ_VERSION,
        _CALL.model,
    )
    assert call["output_type"] is MachineReading
    assert call["temperature"] == 0
    assert call["output_retries"] == 2
    assert call["provider"] == _CALL.provider
    assert call["reasoning_effort"] == _CALL.reasoning_effort
    assert call["timeout_seconds"] == _CALL.timeout_seconds
    assert call["images"] == [_IMAGE]
    assert "prompt" not in call

    for outcome, reason in (
        (LlmCallOutcome.TIMEOUT, "timeout"),
        (LlmCallOutcome.RATE_LIMITED, "rate_limited"),
        (LlmCallOutcome.ERROR, "error"),
        (LlmCallOutcome.CANCELLED, "error"),
    ):
        failed_gateway = _RecordingGateway(
            LlmGatewayResult(output=None, friendly_error="boom", outcome=outcome)
        )
        failed = await _reader(failed_gateway).read(user_id=athlete, image=_IMAGE)
        assert failed == MachineReadFailed(reason=reason)  # type: ignore[arg-type]
