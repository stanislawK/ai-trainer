"""PostgreSQL adapter for planned workout detail, difficulty feedback, and manual linking
(ADR-0043). Every query is user-scoped; manual linking locks `plan_sessions` then
`training_sessions` in a single transaction."""

from collections.abc import Callable, Sequence
from datetime import date
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.orm import PlanSessionOrm, TrainingPlanOrm, TrainingSessionOrm
from ai_trainer.domain.plans import (
    DifficultyFeedback,
    LinkableSession,
    PlanSession,
    PlanSessionDetail,
    PlanSessionNotFoundError,
)
from ai_trainer.domain.training import SessionNotFoundError


def _plan_session(row: PlanSessionOrm) -> PlanSession:
    return PlanSession.model_validate(
        {
            "id": row.id,
            "phase_id": row.phase_id,
            "sport_id": row.sport_id,
            "week_number": row.week_number,
            "scheduled_date": row.scheduled_date,
            "title": row.title,
            "duration_min": row.duration_min,
            "effort_label": row.effort_label,
            "why_line": row.why_line,
            "workout": row.workout_json,
            "citations": row.citations_json,
            "status": row.status,
            "difficulty_feedback": row.difficulty_feedback,
        }
    )


def _summary_label(row: TrainingSessionOrm) -> str:
    parts: list[str] = []
    if row.duration_min is not None:
        parts.append(f"{row.duration_min} min")
    if row.rpe is not None:
        parts.append(f"RPE {row.rpe}")
    if row.feeling:
        parts.append(row.feeling)
    return " · ".join(parts)


def _linkable_session(row: TrainingSessionOrm) -> LinkableSession:
    return LinkableSession(
        id=row.id,
        sport_id=row.sport_id,
        occurred_on=row.occurred_on,
        duration_min=row.duration_min,
        rpe=row.rpe,
        feeling=row.feeling,
        notes=row.notes,
        summary_label=_summary_label(row),
    )


def _detail(
    plan: TrainingPlanOrm,
    session_row: PlanSessionOrm,
    linked: TrainingSessionOrm | None,
) -> PlanSessionDetail:
    return PlanSessionDetail(
        plan_id=plan.id,
        plan_title=plan.title,
        weeks_count=plan.weeks_count,
        plan_why_summary=plan.why_summary,
        plan_evidence_notes=plan.evidence_notes,
        session=_plan_session(session_row),
        linked_session=None if linked is None else _linkable_session(linked),
    )


class SqlAlchemyPlanLoggingRepository:
    """Implements `PlanLoggingRepositoryPort` on PostgreSQL."""

    def __init__(self, session_factory: Callable[[], AsyncSession]) -> None:
        self._session_factory = session_factory

    async def get_session_detail(self, user_id: UUID, plan_session_id: UUID) -> PlanSessionDetail:
        async with self._session_factory() as db:
            found = (
                await db.execute(
                    select(TrainingPlanOrm, PlanSessionOrm)
                    .join(
                        TrainingPlanOrm,
                        (TrainingPlanOrm.id == PlanSessionOrm.plan_id)
                        & (TrainingPlanOrm.user_id == PlanSessionOrm.user_id),
                    )
                    .where(
                        PlanSessionOrm.id == plan_session_id,
                        PlanSessionOrm.user_id == user_id,
                    )
                )
            ).one_or_none()
            if found is None:
                raise PlanSessionNotFoundError(plan_session_id)
            plan_row, session_row = found
            linked = await db.scalar(
                select(TrainingSessionOrm)
                .where(
                    TrainingSessionOrm.user_id == user_id,
                    TrainingSessionOrm.plan_session_id == plan_session_id,
                )
                .order_by(
                    TrainingSessionOrm.occurred_on.desc(),
                    TrainingSessionOrm.created_at.desc(),
                )
                .limit(1)
            )
            return _detail(plan_row, session_row, linked)

    async def set_difficulty_feedback(
        self,
        user_id: UUID,
        plan_session_id: UUID,
        difficulty: DifficultyFeedback | None,
    ) -> PlanSession:
        async with self._session_factory() as db:
            row = await db.scalar(
                select(PlanSessionOrm)
                .where(
                    PlanSessionOrm.id == plan_session_id,
                    PlanSessionOrm.user_id == user_id,
                )
                .with_for_update()
            )
            if row is None:
                raise PlanSessionNotFoundError(plan_session_id)
            row.difficulty_feedback = difficulty
            await db.flush()
            updated = _plan_session(row)
            await db.commit()
            return updated

    async def list_linkable_sessions(
        self,
        user_id: UUID,
        *,
        sport_id: str,
        since: date,
        limit: int = 10,
    ) -> Sequence[LinkableSession]:
        async with self._session_factory() as db:
            rows = await db.scalars(
                select(TrainingSessionOrm)
                .where(
                    TrainingSessionOrm.user_id == user_id,
                    TrainingSessionOrm.sport_id == sport_id,
                    TrainingSessionOrm.plan_session_id.is_(None),
                    TrainingSessionOrm.occurred_on >= since,
                )
                .order_by(
                    TrainingSessionOrm.occurred_on.desc(),
                    TrainingSessionOrm.created_at.desc(),
                )
                .limit(limit)
            )
            return [_linkable_session(row) for row in rows.all()]

    async def link_session(
        self,
        user_id: UUID,
        plan_session_id: UUID,
        training_session_id: UUID,
    ) -> PlanSessionDetail:
        """Locks `plan_sessions` then `training_sessions` in one transaction, verifies same-user
        and same-sport, links the saved session, and marks the planned session completed."""
        async with self._session_factory() as db:
            plan_session = await db.scalar(
                select(PlanSessionOrm)
                .where(
                    PlanSessionOrm.id == plan_session_id,
                    PlanSessionOrm.user_id == user_id,
                )
                .with_for_update()
            )
            if plan_session is None:
                raise PlanSessionNotFoundError(plan_session_id)
            training = await db.scalar(
                select(TrainingSessionOrm)
                .where(
                    TrainingSessionOrm.id == training_session_id,
                    TrainingSessionOrm.user_id == user_id,
                )
                .with_for_update()
            )
            if (
                training is None
                or training.sport_id != plan_session.sport_id
                or (
                    training.plan_session_id is not None
                    and training.plan_session_id != plan_session.id
                )
            ):
                raise SessionNotFoundError(training_session_id)
            prior_links = (
                await db.scalars(
                    select(TrainingSessionOrm)
                    .where(
                        TrainingSessionOrm.user_id == user_id,
                        TrainingSessionOrm.plan_session_id == plan_session.id,
                        TrainingSessionOrm.id != training.id,
                    )
                    .with_for_update()
                )
            ).all()
            for prior in prior_links:
                prior.plan_session_id = None
            plan_row = await db.scalar(
                select(TrainingPlanOrm).where(
                    TrainingPlanOrm.id == plan_session.plan_id,
                    TrainingPlanOrm.user_id == user_id,
                )
            )
            assert plan_row is not None  # guaranteed by composite FK on plan_sessions
            training.plan_session_id = plan_session.id
            plan_session.status = "completed"
            await db.flush()
            result = _detail(plan_row, plan_session, training)
            await db.commit()
            return result
