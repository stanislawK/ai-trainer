"""Training plan settings (ADR-0043), kept apart from `settings.py` so both stay within the
module size rule (ADR-0003). Nothing here reads the environment."""

from decimal import Decimal

from pydantic import BaseModel, Field


class PlanSettings(BaseModel):
    """What plan generation and adjustment may spend (ADR-0043 *Decision* 3, #1077)."""

    # Every athlete's plan calls per UTC day, checked before each call.
    plan_generation_daily_cap_usd: Decimal = Field(default=Decimal("0.50"), ge=0)
    # Requests per athlete per local day, counted in the process: a restart clears it.
    plan_generation_daily_user_limit: int = Field(default=10, ge=1)
