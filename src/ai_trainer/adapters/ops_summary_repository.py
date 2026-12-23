"""SQLAlchemy repository for aggregate, content-free ops summaries (ADR-0038, #803)."""

from collections.abc import Callable
from datetime import datetime
from decimal import Decimal

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.orm import FeedbackEventOrm, LlmCallOrm
from ai_trainer.domain.ops import OpsFeedbackKindCount, OpsLlmCallGroup


class SqlAlchemyOpsSummaryRepository:
    """Implements `OpsSummaryRepositoryPort`. Selects aggregates only; never selects user IDs."""

    def __init__(self, session_factory: Callable[[], AsyncSession]) -> None:
        self._session_factory = session_factory

    async def schema_head(self) -> str | None:
        async with self._session_factory() as session:
            row = (
                await session.execute(text("SELECT version_num FROM alembic_version LIMIT 1"))
            ).scalar_one_or_none()
            return str(row) if row is not None else None

    async def llm_calls_summary(
        self, *, start: datetime, end: datetime, limit: int
    ) -> list[OpsLlmCallGroup]:
        call_count = func.count().label("call_count")
        total_cost = func.coalesce(func.sum(LlmCallOrm.cost), Decimal(0)).label("total_cost")
        null_cost_count = func.count().filter(LlmCallOrm.cost.is_(None)).label("null_cost_count")
        avg_latency = func.avg(LlmCallOrm.latency_ms).label("avg_latency_ms")
        max_latency = func.max(LlmCallOrm.latency_ms).label("max_latency_ms")
        statement = (
            select(
                LlmCallOrm.template_id,
                LlmCallOrm.model,
                LlmCallOrm.outcome,
                call_count,
                total_cost,
                null_cost_count,
                avg_latency,
                max_latency,
            )
            .where(LlmCallOrm.created_at >= start, LlmCallOrm.created_at <= end)
            .group_by(LlmCallOrm.template_id, LlmCallOrm.model, LlmCallOrm.outcome)
            .order_by(
                call_count.desc(), LlmCallOrm.template_id, LlmCallOrm.model, LlmCallOrm.outcome
            )
            .limit(limit)
        )
        async with self._session_factory() as session:
            rows = (await session.execute(statement)).all()
        return [
            OpsLlmCallGroup(
                template_id=row.template_id,
                model=row.model,
                outcome=row.outcome,
                count=int(row.call_count),
                total_cost=Decimal(row.total_cost),
                null_cost_count=int(row.null_cost_count),
                avg_latency_ms=float(row.avg_latency_ms),
                max_latency_ms=int(row.max_latency_ms),
            )
            for row in rows
        ]

    async def feedback_counts(
        self, *, start: datetime, end: datetime, limit: int
    ) -> list[OpsFeedbackKindCount]:
        kind_count = func.count().label("kind_count")
        statement = (
            select(FeedbackEventOrm.kind, kind_count)
            .where(FeedbackEventOrm.created_at >= start, FeedbackEventOrm.created_at <= end)
            .group_by(FeedbackEventOrm.kind)
            .order_by(FeedbackEventOrm.kind)
            .limit(limit)
        )
        async with self._session_factory() as session:
            rows = (await session.execute(statement)).all()
        return [OpsFeedbackKindCount(kind=row.kind, count=int(row.kind_count)) for row in rows]
