"""Unit tests for content-free ops summaries (ADR-0038, #803)."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from ai_trainer.application.ops import OpsSummaries
from ai_trainer.domain.ops import (
    OPS_MAX_FEEDBACK_KINDS,
    OPS_MAX_LLM_CALL_GROUPS,
    InvalidOpsWindowError,
    OpsFeedbackKindCount,
    OpsLlmCallGroup,
)

NOW = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)


class FakeClock:
    def __init__(self, now: datetime = NOW) -> None:
        self._now = now

    def now(self) -> datetime:
        return self._now


class FakeOpsRepository:
    def __init__(
        self,
        *,
        head: str | None = "head_rev",
        llm_rows: list[OpsLlmCallGroup] | None = None,
        feedback_rows: list[OpsFeedbackKindCount] | None = None,
    ) -> None:
        self.head = head
        self.llm_rows = llm_rows or []
        self.feedback_rows = feedback_rows or []
        self.last_window: tuple[datetime, datetime, int] | None = None

    async def schema_head(self) -> str | None:
        return self.head

    async def llm_calls_summary(
        self, *, start: datetime, end: datetime, limit: int
    ) -> list[OpsLlmCallGroup]:
        self.last_window = (start, end, limit)
        return self.llm_rows[:limit]

    async def feedback_counts(
        self, *, start: datetime, end: datetime, limit: int
    ) -> list[OpsFeedbackKindCount]:
        self.last_window = (start, end, limit)
        return self.feedback_rows[:limit]


async def test_default_window_is_24_hours() -> None:
    repo = FakeOpsRepository()
    service = OpsSummaries(ops=repo, clock=FakeClock(), app_version="1.2.3")

    llm_summary = await service.llm_calls()
    assert llm_summary.window_end == NOW
    assert llm_summary.window_start == NOW - timedelta(hours=24)
    assert llm_summary.truncated is False
    assert repo.last_window == (
        NOW - timedelta(hours=24),
        NOW,
        OPS_MAX_LLM_CALL_GROUPS + 1,
    )

    feedback_summary = await service.feedback()
    assert feedback_summary.window_end == NOW
    assert feedback_summary.window_start == NOW - timedelta(hours=24)
    assert feedback_summary.truncated is False
    assert repo.last_window == (
        NOW - timedelta(hours=24),
        NOW,
        OPS_MAX_FEEDBACK_KINDS + 1,
    )

    version = await service.version()
    assert version.app_version == "1.2.3"
    assert version.schema_head == "head_rev"


async def test_window_over_31_days_rejected() -> None:
    repo = FakeOpsRepository()
    service = OpsSummaries(ops=repo, clock=FakeClock(), app_version="dev")
    since = NOW - timedelta(days=31, seconds=1)

    with pytest.raises(InvalidOpsWindowError, match="31"):
        await service.llm_calls(since=since, until=NOW)

    with pytest.raises(InvalidOpsWindowError, match="31"):
        await service.feedback(since=since, until=NOW)

    # Exactly 31 days is allowed.
    ok = await service.llm_calls(since=NOW - timedelta(days=31), until=NOW)
    assert ok.window_end - ok.window_start == timedelta(days=31)


async def test_reversed_window_rejected() -> None:
    service = OpsSummaries(ops=FakeOpsRepository(), clock=FakeClock(), app_version="dev")

    with pytest.raises(InvalidOpsWindowError, match="before"):
        await service.llm_calls(since=NOW, until=NOW - timedelta(seconds=1))


async def test_naive_datetime_rejected() -> None:
    service = OpsSummaries(ops=FakeOpsRepository(), clock=FakeClock(), app_version="dev")
    naive = datetime(2026, 12, 23, 12, 0)

    with pytest.raises(InvalidOpsWindowError, match="timezone"):
        await service.llm_calls(since=naive, until=NOW)

    with pytest.raises(InvalidOpsWindowError, match="timezone"):
        await service.feedback(since=NOW - timedelta(hours=1), until=naive)


async def test_llm_calls_capped_and_marked_truncated() -> None:
    rows = [
        OpsLlmCallGroup(
            template_id=f"tpl.{i:03d}",
            model="test/model",
            outcome="success",
            count=1000 - i,
            total_cost=Decimal("0.01"),
            null_cost_count=0,
            avg_latency_ms=10.0,
            max_latency_ms=20,
        )
        for i in range(OPS_MAX_LLM_CALL_GROUPS + 5)
    ]
    service = OpsSummaries(
        ops=FakeOpsRepository(llm_rows=rows), clock=FakeClock(), app_version="dev"
    )

    summary = await service.llm_calls()

    assert len(summary.groups) == OPS_MAX_LLM_CALL_GROUPS
    assert summary.truncated is True
    assert summary.groups[0].template_id == "tpl.000"


async def test_feedback_capped_and_marked_truncated() -> None:
    rows = [
        OpsFeedbackKindCount(kind=f"kind_{i:02d}", count=i + 1)
        for i in range(OPS_MAX_FEEDBACK_KINDS + 2)
    ]
    service = OpsSummaries(
        ops=FakeOpsRepository(feedback_rows=rows), clock=FakeClock(), app_version="dev"
    )

    summary = await service.feedback()

    assert len(summary.counts) == OPS_MAX_FEEDBACK_KINDS
    assert summary.truncated is True
