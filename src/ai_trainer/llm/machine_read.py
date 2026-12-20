"""`gym.machine_read` (B48, ADR-0037): reads a machine photo into `MachineReading`."""

from dataclasses import dataclass
from uuid import UUID

from ai_trainer.application.ports.llm_gateway import ImageInput, LlmGatewayPort
from ai_trainer.domain.llm_calls import LlmCallOutcome, ProviderPreferences, ReasoningEffort
from ai_trainer.domain.sports.gym.machines import (
    MachineReadDeps,
    MachineReadFailed,
    MachineReading,
)
from ai_trainer.llm.prompts.registry import PromptRegistry
from ai_trainer.llm.prompts.template import PromptTemplate

MACHINE_READ_TEMPLATE_ID = "gym.machine_read"
MACHINE_READ_VERSION = 1


def machine_read_template() -> PromptTemplate[MachineReadDeps, MachineReading]:
    """Declares `gym.machine_read` v1: takes images, omits persona, samples at 0 with 2 retries."""
    return PromptTemplate(
        id=MACHINE_READ_TEMPLATE_ID,
        version=MACHINE_READ_VERSION,
        locale="en",
        deps_type=MachineReadDeps,
        output_type=MachineReading,
        model_settings_key="machine_read_model",
        provider_settings_key="machine_read_provider_preferences",
        reasoning_effort_settings_key="machine_read_reasoning_effort",
        timeout_settings_key="machine_read_call_timeout_seconds",
        temperature=0,
        output_retries=2,
        persona=False,
        takes_images=True,
    )


@dataclass(frozen=True, slots=True)
class MachineReadCall:
    """The template's call settings from `Settings` (ADR-0026)."""

    model: str
    provider: ProviderPreferences | None
    reasoning_effort: ReasoningEffort | None
    timeout_seconds: float


class LlmMachineReader:
    """Implements `MachineReaderPort` (ADR-0037): sends the photo once via `LlmGatewayPort`
    with no Python prompt literal (ADR-0008)."""

    def __init__(
        self, *, registry: PromptRegistry, gateway: LlmGatewayPort, call: MachineReadCall
    ) -> None:
        self._registry = registry
        self._gateway = gateway
        self._call = call

    async def read(self, *, user_id: UUID, image: ImageInput) -> MachineReading | MachineReadFailed:
        template = self._registry.get(MACHINE_READ_TEMPLATE_ID, MACHINE_READ_VERSION)
        result = await self._gateway.run(
            user_id=user_id,
            template_id=template.id,
            template_version=template.version,
            model_id=self._call.model,
            output_type=MachineReading,
            instructions=self._registry.render_instructions(
                template.id, template.version, MachineReadDeps()
            ),
            temperature=template.temperature,
            output_retries=template.output_retries,
            provider=self._call.provider,
            reasoning_effort=self._call.reasoning_effort,
            timeout_seconds=self._call.timeout_seconds,
            images=[image],
        )
        if result.output is not None:
            return result.output
        match result.outcome:
            case LlmCallOutcome.TIMEOUT:
                return MachineReadFailed(reason="timeout")
            case LlmCallOutcome.RATE_LIMITED:
                return MachineReadFailed(reason="rate_limited")
            case _:
                return MachineReadFailed(reason="error")
