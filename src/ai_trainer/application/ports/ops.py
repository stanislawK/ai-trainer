"""Port for aggregate, content-free ops summary queries (ADR-0038, #803)."""

from datetime import datetime
from typing import Protocol

from ai_trainer.domain.ops import OpsFeedbackKindCount, OpsLlmCallGroup


class OpsSummaryRepositoryPort(Protocol):
    async def schema_head(self) -> str | None:
        """Current Alembic schema revision, or None if `alembic_version` is empty."""
        ...

    async def llm_calls_summary(
        self, *, start: datetime, end: datetime, limit: int
    ) -> list[OpsLlmCallGroup]:
        """Aggregate `llm_calls` in `[start, end]` with no user identifiers."""
        ...

    async def feedback_counts(
        self, *, start: datetime, end: datetime, limit: int
    ) -> list[OpsFeedbackKindCount]:
        """Aggregate `feedback_events` counts by kind in `[start, end]`."""
        ...
