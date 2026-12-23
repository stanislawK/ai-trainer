from collections.abc import Callable, Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.orm import AdminApiReadOrm
from ai_trainer.domain.admin_api_reads import AdminApiRead, AdminApiReadOutcome, NewAdminApiRead


def _to_domain(row: AdminApiReadOrm) -> AdminApiRead:
    return AdminApiRead(
        id=row.id,
        token_id=row.token_id,
        user_id=row.user_id,
        route=row.route,
        parameters=dict(row.parameters),
        row_count=row.row_count,
        outcome=AdminApiReadOutcome(row.outcome),
        created_at=row.created_at,
    )


class SqlAlchemyAdminApiReadsRepository:
    """Implements `AdminApiReadsRepositoryPort` (ADR-0038, #801)."""

    def __init__(self, session_factory: Callable[[], AsyncSession]) -> None:
        self._session_factory = session_factory

    async def record(self, read: NewAdminApiRead) -> None:
        row = AdminApiReadOrm(
            id=read.id,
            token_id=read.token_id,
            user_id=read.user_id,
            route=read.route,
            parameters=dict(read.parameters),
            row_count=read.row_count,
            outcome=read.outcome.value,
            created_at=read.created_at,
        )
        async with self._session_factory() as session:
            session.add(row)
            await session.commit()

    async def list_for_user(self, user_id: UUID) -> Sequence[AdminApiRead]:
        async with self._session_factory() as session:
            rows = await session.scalars(
                select(AdminApiReadOrm)
                .where(AdminApiReadOrm.user_id == user_id)
                .order_by(AdminApiReadOrm.created_at.desc(), AdminApiReadOrm.id)
            )
            return [_to_domain(row) for row in rows]

    async def list_recent_for_user(
        self, user_id: UUID, *, limit_per_token: int
    ) -> Sequence[AdminApiRead]:
        if limit_per_token <= 0:
            return []
        ranked = (
            select(
                AdminApiReadOrm.id.label("read_id"),
                func.row_number()
                .over(
                    partition_by=AdminApiReadOrm.token_id,
                    order_by=(AdminApiReadOrm.created_at.desc(), AdminApiReadOrm.id.asc()),
                )
                .label("rn"),
            )
            .where(AdminApiReadOrm.user_id == user_id)
            .subquery()
        )
        async with self._session_factory() as session:
            rows = await session.scalars(
                select(AdminApiReadOrm)
                .join(ranked, AdminApiReadOrm.id == ranked.c.read_id)
                .where(ranked.c.rn <= limit_per_token)
                .order_by(AdminApiReadOrm.created_at.desc(), AdminApiReadOrm.id.asc())
            )
            return [_to_domain(row) for row in rows]

    async def purge_before(self, cutoff: datetime) -> int:
        async with self._session_factory() as session:
            deleted = await session.scalars(
                delete(AdminApiReadOrm)
                .where(AdminApiReadOrm.created_at < cutoff)
                .returning(AdminApiReadOrm.id)
            )
            count = len(deleted.all())
            await session.commit()
            return count
