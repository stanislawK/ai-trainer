from collections.abc import Callable, Collection
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import case, func, literal, select
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.orm import LlmCallOrm
from ai_trainer.domain.llm_calls import LlmCall, LlmCallOutcome, NewLlmCall


def _to_domain(row: LlmCallOrm) -> LlmCall:
    return LlmCall(
        id=row.id,
        user_id=row.user_id,
        template_id=row.template_id,
        template_version=row.template_version,
        model=row.model,
        input_tokens=row.input_tokens,
        output_tokens=row.output_tokens,
        cost=row.cost,
        latency_ms=row.latency_ms,
        outcome=LlmCallOutcome(row.outcome),
        created_at=row.created_at,
    )


class SqlAlchemyLlmCallsRepository:
    """Implements `LlmCallsRepositoryPort` (ADR-0004: repositories live in adapters/)."""

    def __init__(self, session_factory: Callable[[], AsyncSession]) -> None:
        self._session_factory = session_factory

    async def record(self, call: NewLlmCall) -> LlmCall:
        async with self._session_factory() as session:
            row = LlmCallOrm(
                user_id=call.user_id,
                template_id=call.template_id,
                template_version=call.template_version,
                model=call.model,
                input_tokens=call.input_tokens,
                output_tokens=call.output_tokens,
                cost=call.cost,
                latency_ms=call.latency_ms,
                outcome=call.outcome.value,
            )
            session.add(row)
            await session.commit()
            await session.refresh(row)
            return _to_domain(row)

    async def list_for_user(self, user_id: UUID) -> list[LlmCall]:
        async with self._session_factory() as session:
            rows = await session.scalars(select(LlmCallOrm).where(LlmCallOrm.user_id == user_id))
            return [_to_domain(row) for row in rows]


class SqlAlchemyPictureDaySpend:
    """Implements `PictureDaySpendPort` (ADR-0031 *Picture on the card*, #643): one sum over
    every athlete's rows, so it reads no user data. The template IDs come from the composition
    root, which knows the writers."""

    def __init__(
        self,
        session_factory: Callable[[], AsyncSession],
        *,
        picture_template: str,
        other_templates: Collection[str],
    ) -> None:
        self._session_factory = session_factory
        self._picture_template = picture_template
        self._templates = (picture_template, *other_templates)

    async def spent_between(
        self, start: datetime, end: datetime, *, picture_price: Decimal
    ) -> Decimal:
        # A picture with no cost counts at its price, for the cap only; it is never written.
        unknown = case(
            (LlmCallOrm.template_id == self._picture_template, literal(picture_price)),
            else_=literal(Decimal(0)),
        )
        statement = select(
            func.coalesce(func.sum(func.coalesce(LlmCallOrm.cost, unknown)), Decimal(0))
        ).where(
            LlmCallOrm.template_id.in_(self._templates),
            LlmCallOrm.created_at >= start,
            LlmCallOrm.created_at < end,
        )
        async with self._session_factory() as session:
            return Decimal((await session.execute(statement)).scalar_one())


class SqlAlchemyPlanDaySpend:
    """Implements `PlanDaySpendPort` (ADR-0043 *Decision* 3): one sum over every athlete's rows,
    so it reads no user data. The composition root names the plan templates."""

    def __init__(
        self, session_factory: Callable[[], AsyncSession], *, templates: Collection[str]
    ) -> None:
        self._session_factory = session_factory
        self._templates = tuple(templates)

    async def spent_between(self, start: datetime, end: datetime) -> Decimal:
        statement = select(func.coalesce(func.sum(LlmCallOrm.cost), Decimal(0))).where(
            LlmCallOrm.template_id.in_(self._templates),
            LlmCallOrm.created_at >= start,
            LlmCallOrm.created_at < end,
        )
        async with self._session_factory() as session:
            return Decimal((await session.execute(statement)).scalar_one())
