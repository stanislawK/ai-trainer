"""Use case for content-free ops summaries (ADR-0038, #803)."""

from datetime import UTC, datetime, timedelta

from ai_trainer.application.ports.clock import ClockPort
from ai_trainer.application.ports.ops import OpsSummaryRepositoryPort
from ai_trainer.domain.ops import (
    OPS_DEFAULT_WINDOW_HOURS,
    OPS_MAX_FEEDBACK_KINDS,
    OPS_MAX_LLM_CALL_GROUPS,
    OPS_MAX_WINDOW_DAYS,
    InvalidOpsWindowError,
    OpsFeedbackSummary,
    OpsLlmCallsSummary,
    OpsVersion,
)


def _to_utc(value: datetime, *, name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise InvalidOpsWindowError(f"`{name}` must include a timezone offset.")
    return value.astimezone(UTC)


class OpsSummaries:
    """Builds aggregate, content-free diagnostics bounded by window and row caps."""

    def __init__(
        self,
        *,
        ops: OpsSummaryRepositoryPort,
        clock: ClockPort,
        app_version: str,
    ) -> None:
        self._ops = ops
        self._clock = clock
        self._app_version = app_version

    def _resolve_window(
        self, *, since: datetime | None, until: datetime | None
    ) -> tuple[datetime, datetime]:
        end = self._clock.now() if until is None else _to_utc(until, name="until")
        start = (
            end - timedelta(hours=OPS_DEFAULT_WINDOW_HOURS)
            if since is None
            else _to_utc(since, name="since")
        )
        if start > end:
            raise InvalidOpsWindowError("Window start must be before or equal to window end.")
        if end - start > timedelta(days=OPS_MAX_WINDOW_DAYS):
            raise InvalidOpsWindowError(f"Window must not exceed {OPS_MAX_WINDOW_DAYS} days.")
        return start, end

    async def version(self) -> OpsVersion:
        return OpsVersion(
            app_version=self._app_version,
            schema_head=await self._ops.schema_head(),
        )

    async def llm_calls(
        self, *, since: datetime | None = None, until: datetime | None = None
    ) -> OpsLlmCallsSummary:
        start, end = self._resolve_window(since=since, until=until)
        rows = await self._ops.llm_calls_summary(
            start=start, end=end, limit=OPS_MAX_LLM_CALL_GROUPS + 1
        )
        truncated = len(rows) > OPS_MAX_LLM_CALL_GROUPS
        return OpsLlmCallsSummary(
            window_start=start,
            window_end=end,
            groups=tuple(rows[:OPS_MAX_LLM_CALL_GROUPS]),
            truncated=truncated,
        )

    async def feedback(
        self, *, since: datetime | None = None, until: datetime | None = None
    ) -> OpsFeedbackSummary:
        start, end = self._resolve_window(since=since, until=until)
        rows = await self._ops.feedback_counts(
            start=start, end=end, limit=OPS_MAX_FEEDBACK_KINDS + 1
        )
        truncated = len(rows) > OPS_MAX_FEEDBACK_KINDS
        return OpsFeedbackSummary(
            window_start=start,
            window_end=end,
            counts=tuple(rows[:OPS_MAX_FEEDBACK_KINDS]),
            truncated=truncated,
        )
