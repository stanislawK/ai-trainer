"""OpenRouter's model settings for a template's call (ADR-0026), split from the gateway."""

from typing import cast

from pydantic_ai.models.openrouter import (
    OpenRouterModelSettings,
    OpenRouterProviderConfig,
    OpenRouterReasoning,
)

from ai_trainer.domain.llm_calls import ProviderPreferences, ReasoningEffort


def model_settings_for(
    provider: ProviderPreferences | None,
    reasoning_effort: ReasoningEffort | None,
    session_id: str | None,
) -> OpenRouterModelSettings:
    model_settings = OpenRouterModelSettings(openrouter_cache_instructions=True)
    if provider is not None:
        model_settings["openrouter_provider"] = provider_config(provider)
    if session_id is not None:
        # A top-level body field Pydantic AI has no setting for (ADR-0026 Consequences).
        model_settings["extra_body"] = {"session_id": session_id}
    if reasoning_effort is not None:
        model_settings["openrouter_reasoning"] = reasoning_at(reasoning_effort)
    return model_settings


def reasoning_at(effort: ReasoningEffort) -> OpenRouterReasoning:
    """OpenRouter's `reasoning` block at `effort` (ADR-0026 step 3). Pydantic AI 2.55 types
    `effort` without `max`, which glm-5.3-flash takes, and passes the value through as given."""
    return cast(OpenRouterReasoning, {"effort": effort})


def provider_config(preferences: ProviderPreferences) -> OpenRouterProviderConfig:
    """OpenRouter's `provider` block from a template's preferences, only the fields set, with
    fallbacks kept (ADR-0026 step 4). Pydantic AI 2.55 types the block without
    `preferred_max_latency` and passes it through as given."""
    return cast(
        OpenRouterProviderConfig,
        {**preferences.model_dump(exclude_none=True), "allow_fallbacks": True},
    )
