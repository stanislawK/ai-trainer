"""Training plan settings (ADR-0043), kept apart from `settings.py` so both stay within the
module size rule (ADR-0003). Nothing here reads the environment."""

from decimal import Decimal
from typing import Annotated

from pydantic import BaseModel, Field, ValidationInfo, field_validator

from ai_trainer.domain.llm_calls import ProviderPreferences, ReasoningEffort
from ai_trainer.settings_values import ProviderPreferencesSetting

# `plan.generate` (#1079) runs on `<sport>.answer`'s model, but sorted by throughput: a plan is a
# few thousand tokens that nobody reads as they arrive, and sorted by latency 2 of 5 smoke plans
# ran past 120 s (2026-12-31).
DEFAULT_PLAN_GENERATE_MODEL = "z-ai/glm-5.3-flash"
DEFAULT_PLAN_GENERATE_PROVIDER = ProviderPreferences(quantizations=["fp8"], sort="throughput")
DEFAULT_PLAN_GENERATE_REASONING_EFFORT: ReasoningEffort = "low"


class PlanSettings(BaseModel):
    """What plan generation and adjustment may spend (ADR-0043 *Decision* 3, #1077), and how
    `plan.generate` is called (ADR-0026). A blank call setting keeps the default."""

    # Every athlete's plan calls per UTC day, checked before each call.
    plan_generation_daily_cap_usd: Decimal = Field(default=Decimal("0.50"), ge=0)
    # Requests per athlete per local day, counted in the process: a restart clears it.
    plan_generation_daily_user_limit: int = Field(default=10, ge=1)
    plan_generate_model: str = DEFAULT_PLAN_GENERATE_MODEL
    plan_generate_provider_preferences: ProviderPreferencesSetting = DEFAULT_PLAN_GENERATE_PROVIDER
    plan_generate_reasoning_effort: ReasoningEffort | None = DEFAULT_PLAN_GENERATE_REASONING_EFFORT
    # A whole plan, and once more when the first has problems: far longer than a chat reply.
    plan_generate_timeout_seconds: Annotated[float, Field(gt=0)] = 120.0

    # How sure Jev must be that a question is about the athlete's own plan for `plan.answer` to
    # take it (ADR-0008 amendment 2027-01-01). Conservative: below it, the question is answered as
    # any other.
    question_plan_threshold: float = Field(default=0.7, ge=0, le=1)
    # After a plan answer, a question that names no sport stays with the plan ("and Friday?")
    # unless Jev is below this, as on "how was my week?". On 2027-01-01 (jev-1.13 and 1.16)
    # questions about past training read 0.10 at most and follow-ups 0.28 at least.
    question_plan_floor: float = Field(default=0.2, ge=0, le=1)

    @field_validator(
        "plan_generate_model",
        "plan_generate_provider_preferences",
        "plan_generate_reasoning_effort",
        "plan_generate_timeout_seconds",
        mode="before",
    )
    @classmethod
    def _blank_keeps_the_default(cls, value: object, info: ValidationInfo) -> object:
        if isinstance(value, str) and not value.strip() and info.field_name is not None:
            return cls.model_fields[info.field_name].default
        return value
