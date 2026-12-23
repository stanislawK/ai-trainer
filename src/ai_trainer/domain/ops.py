"""Domain types and bounds for content-free ops summaries (ADR-0038, #803)."""

from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict

OPS_DEFAULT_WINDOW_HOURS = 24
OPS_MAX_WINDOW_DAYS = 31
OPS_MAX_LLM_CALL_GROUPS = 200
OPS_MAX_FEEDBACK_KINDS = 50


class InvalidOpsWindowError(ValueError):
    """Raised when an ops summary time window is invalid or exceeds 31 days."""


class OpsVersion(BaseModel):
    model_config = ConfigDict(frozen=True)

    app_version: str
    schema_head: str | None


class OpsLlmCallGroup(BaseModel):
    model_config = ConfigDict(frozen=True)

    template_id: str
    model: str
    outcome: str
    count: int
    total_cost: Decimal
    null_cost_count: int
    avg_latency_ms: float
    max_latency_ms: int


class OpsLlmCallsSummary(BaseModel):
    model_config = ConfigDict(frozen=True)

    window_start: datetime
    window_end: datetime
    groups: tuple[OpsLlmCallGroup, ...]
    truncated: bool


class OpsFeedbackKindCount(BaseModel):
    model_config = ConfigDict(frozen=True)

    kind: str
    count: int


class OpsFeedbackSummary(BaseModel):
    model_config = ConfigDict(frozen=True)

    window_start: datetime
    window_end: datetime
    counts: tuple[OpsFeedbackKindCount, ...]
    truncated: bool
