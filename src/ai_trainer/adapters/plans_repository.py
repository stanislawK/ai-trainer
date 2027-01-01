"""Plans and their drafts on PostgreSQL (ADR-0043). A change locks the athlete's `users` row
first, then the draft, then the plan, so two of them wait for each other, as they do for an
account deletion."""

from collections.abc import Callable
from datetime import datetime
from uuid import UUID

from sqlalchemy import case, select
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.orm import (
    PlanDraftOrm,
    PlanPhaseOrm,
    PlanSessionOrm,
    TrainingPlanOrm,
    UserOrm,
)
from ai_trainer.domain.plans import (
    ActivePlanExistsError,
    NewPlanDraft,
    PlanAction,
    PlanBase,
    PlanDraft,
    PlanDraftNotFoundError,
    PlanDraftResolvedError,
    PlanNotFoundError,
    PlanProposal,
    PlanVersion,
    TrainingPlan,
    check_base,
    next_status,
)


def _draft(row: PlanDraftOrm) -> PlanDraft:
    base = None
    if row.base_plan_id is not None:
        base = {"plan_id": row.base_plan_id, "version": row.base_plan_version}
    return PlanDraft.model_validate(
        {
            "id": row.id,
            "sport_id": row.sport_id,
            "kind": row.kind,
            "base": base,
            "proposal": row.payload_json,
            "diff_summary": row.diff_summary_json,
            "status": row.status,
            "created_at": row.created_at,
        }
    )


def _version_fields(row: TrainingPlanOrm) -> dict[str, object]:
    return {
        "id": row.id,
        "sport_id": row.sport_id,
        "status": row.status,
        "version": row.version,
        "parent_plan_id": row.parent_plan_id,
        "title": row.title,
        "goal_text": row.goal_text,
        "goal_target_date": row.goal_target_date,
        "weeks_count": row.weeks_count,
        "start_date": row.start_date,
        "assumptions": row.assumptions_json,
        "why_summary": row.why_summary,
        "evidence_notes": row.evidence_notes,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


def _phase_fields(row: PlanPhaseOrm) -> dict[str, object]:
    return {
        "id": row.id,
        "name": row.name,
        "start_week": row.start_week,
        "end_week": row.end_week,
        "focus_summary": row.focus_summary,
    }


def _session_fields(row: PlanSessionOrm) -> dict[str, object]:
    return {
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


async def _whole_plan(db: AsyncSession, row: TrainingPlanOrm) -> TrainingPlan:
    phases = await db.scalars(
        select(PlanPhaseOrm)
        .where(PlanPhaseOrm.plan_id == row.id, PlanPhaseOrm.user_id == row.user_id)
        .order_by(PlanPhaseOrm.position)
    )
    sessions = await db.scalars(
        select(PlanSessionOrm)
        .where(PlanSessionOrm.plan_id == row.id, PlanSessionOrm.user_id == row.user_id)
        .order_by(PlanSessionOrm.scheduled_date, PlanSessionOrm.id)
    )
    return TrainingPlan.model_validate(
        {
            **_version_fields(row),
            "phases": [_phase_fields(phase) for phase in phases],
            "sessions": [_session_fields(session) for session in sessions],
        }
    )


async def _lock_athlete(db: AsyncSession, user_id: UUID) -> None:
    await db.execute(
        select(UserOrm.id).where(UserOrm.id == user_id).with_for_update(key_share=True)
    )


async def _locked_pending(db: AsyncSession, user_id: UUID, draft_id: UUID) -> PlanDraftOrm:
    await _lock_athlete(db, user_id)
    row = await db.scalar(
        select(PlanDraftOrm)
        .where(PlanDraftOrm.id == draft_id, PlanDraftOrm.user_id == user_id)
        .with_for_update()
    )
    if row is None:
        raise PlanDraftNotFoundError
    if row.status != "pending":
        raise PlanDraftResolvedError
    return row


async def _locked_plan(db: AsyncSession, user_id: UUID, plan_id: UUID) -> TrainingPlanOrm:
    """The caller holds the athlete's lock."""
    row = await db.scalar(
        select(TrainingPlanOrm)
        .where(TrainingPlanOrm.id == plan_id, TrainingPlanOrm.user_id == user_id)
        .with_for_update()
    )
    if row is None:
        raise PlanNotFoundError
    return row


async def _refuse_second_active(db: AsyncSession, user_id: UUID, sport_id: str) -> None:
    """The caller holds the athlete's lock, so no other request activates one meanwhile."""
    if await _active_row(db, user_id, sport_id) is not None:
        raise ActivePlanExistsError


async def _active_row(db: AsyncSession, user_id: UUID, sport_id: str) -> TrainingPlanOrm | None:
    row: TrainingPlanOrm | None = await db.scalar(
        select(TrainingPlanOrm).where(
            TrainingPlanOrm.user_id == user_id,
            TrainingPlanOrm.sport_id == sport_id,
            TrainingPlanOrm.status == "active",
        )
    )
    return row


async def _retire_base(
    db: AsyncSession, user_id: UUID, base: PlanBase, when: datetime
) -> TrainingPlanOrm:
    """Archives the plan a draft changes, once it is still the one the draft was made from."""
    row = await _locked_plan(db, user_id, base.plan_id)
    current = PlanVersion.model_validate(_version_fields(row))
    check_base(base, status=current.status, version=current.version)
    row.status, row.updated_at = "archived", when
    # Before the new row: only one plan in the sport may be active.
    await db.flush()
    return row


async def _insert_plan(
    db: AsyncSession,
    user_id: UUID,
    draft: PlanDraft,
    *,
    previous: TrainingPlanOrm | None,
    when: datetime,
) -> TrainingPlanOrm:
    """The proposal as the active plan. With `previous`, it is that plan's next version."""
    proposal: PlanProposal = draft.proposal
    plan = TrainingPlanOrm(
        user_id=user_id,
        sport_id=draft.sport_id,
        status="active",
        version=1 if previous is None else previous.version + 1,
        parent_plan_id=None if previous is None else previous.id,
        title=proposal.title,
        goal_text=proposal.goal_text,
        goal_target_date=proposal.goal_target_date,
        weeks_count=proposal.weeks_count,
        start_date=proposal.start_date,
        assumptions_json=list(proposal.assumptions),
        why_summary=proposal.why_summary,
        evidence_notes=proposal.evidence_notes,
        created_at=when,
        updated_at=when,
    )
    db.add(plan)
    await db.flush()
    phases = [
        PlanPhaseOrm(user_id=user_id, plan_id=plan.id, position=position, **phase.model_dump())
        for position, phase in enumerate(proposal.phases, start=1)
    ]
    db.add_all(phases)
    await db.flush()
    db.add_all(
        PlanSessionOrm(
            user_id=user_id,
            plan_id=plan.id,
            phase_id=phases[proposal.phase_index(session.week_number)].id,
            week_number=session.week_number,
            scheduled_date=session.scheduled_date,
            sport_id=draft.sport_id,
            title=session.title,
            duration_min=session.duration_min,
            effort_label=session.effort_label,
            why_line=session.why_line,
            workout_json=session.workout,
            citations_json=list(session.citations),
            status="planned",
        )
        for session in proposal.sessions
    )
    await db.flush()
    return plan


class SqlAlchemyPlansRepository:
    """Implements `PlansRepositoryPort`."""

    def __init__(self, session_factory: Callable[[], AsyncSession]) -> None:
        self._session_factory = session_factory

    async def save_draft(self, user_id: UUID, draft: NewPlanDraft, *, when: datetime) -> PlanDraft:
        async with self._session_factory() as db:
            if draft.base is not None:
                base = await db.scalar(
                    select(TrainingPlanOrm.id).where(
                        TrainingPlanOrm.id == draft.base.plan_id,
                        TrainingPlanOrm.user_id == user_id,
                        TrainingPlanOrm.sport_id == draft.sport_id,
                    )
                )
                if base is None:
                    raise PlanNotFoundError
            row = PlanDraftOrm(
                user_id=user_id,
                sport_id=draft.sport_id,
                kind=draft.kind,
                base_plan_id=None if draft.base is None else draft.base.plan_id,
                base_plan_version=None if draft.base is None else draft.base.version,
                payload_json=draft.proposal.model_dump(mode="json"),
                diff_summary_json=list(draft.diff_summary),
                status="pending",
                created_at=when,
            )
            db.add(row)
            await db.flush()
            saved = _draft(row)
            await db.commit()
            return saved

    async def get_draft(self, user_id: UUID, draft_id: UUID) -> PlanDraft:
        async with self._session_factory() as db:
            row = await db.scalar(
                select(PlanDraftOrm).where(
                    PlanDraftOrm.id == draft_id, PlanDraftOrm.user_id == user_id
                )
            )
            if row is None:
                raise PlanDraftNotFoundError
            return _draft(row)

    async def discard_draft(self, user_id: UUID, draft_id: UUID) -> PlanDraft:
        async with self._session_factory() as db:
            row = await _locked_pending(db, user_id, draft_id)
            row.status = "discarded"
            discarded = _draft(row)
            await db.commit()
            return discarded

    async def confirm_draft(self, user_id: UUID, draft_id: UUID, *, when: datetime) -> TrainingPlan:
        async with self._session_factory() as db:
            row = await _locked_pending(db, user_id, draft_id)
            draft = _draft(row)
            previous = None
            if draft.base is None:
                await _refuse_second_active(db, user_id, draft.sport_id)
            else:
                base = await _retire_base(db, user_id, draft.base, when)
                # A replacement starts a history of its own at version 1.
                previous = base if draft.kind == "adjust" else None
            plan = await _insert_plan(db, user_id, draft, previous=previous, when=when)
            row.status = "confirmed"
            confirmed = await _whole_plan(db, plan)
            await db.commit()
            return confirmed

    async def active_plan(self, user_id: UUID, sport_id: str) -> TrainingPlan | None:
        async with self._session_factory() as db:
            row = await _active_row(db, user_id, sport_id)
            return None if row is None else await _whole_plan(db, row)

    async def current_plans(self, user_id: UUID) -> list[TrainingPlan]:
        async with self._session_factory() as db:
            rows = await db.scalars(
                select(TrainingPlanOrm)
                .where(
                    TrainingPlanOrm.user_id == user_id,
                    TrainingPlanOrm.status.in_(("active", "paused")),
                )
                .order_by(
                    case((TrainingPlanOrm.status == "active", 0), else_=1),
                    TrainingPlanOrm.updated_at.desc(),
                )
            )
            return [await _whole_plan(db, row) for row in rows]

    async def history(self, user_id: UUID, plan_id: UUID) -> list[PlanVersion]:
        line = (
            select(TrainingPlanOrm.id, TrainingPlanOrm.parent_plan_id)
            .where(TrainingPlanOrm.id == plan_id, TrainingPlanOrm.user_id == user_id)
            .cte("line", recursive=True)
        )
        line = line.union(
            select(TrainingPlanOrm.id, TrainingPlanOrm.parent_plan_id).where(
                TrainingPlanOrm.id == line.c.parent_plan_id, TrainingPlanOrm.user_id == user_id
            )
        )
        async with self._session_factory() as db:
            rows = await db.scalars(
                select(TrainingPlanOrm)
                .join(line, line.c.id == TrainingPlanOrm.id)
                .where(TrainingPlanOrm.user_id == user_id)
                .order_by(TrainingPlanOrm.version.desc())
            )
            versions = [PlanVersion.model_validate(_version_fields(row)) for row in rows]
        if not versions:
            raise PlanNotFoundError
        return versions

    async def change_status(
        self, user_id: UUID, plan_id: UUID, action: PlanAction, *, when: datetime
    ) -> TrainingPlan:
        async with self._session_factory() as db:
            await _lock_athlete(db, user_id)
            row = await _locked_plan(db, user_id, plan_id)
            current = PlanVersion.model_validate(_version_fields(row))
            after = next_status(action, current.status)
            if after == "active":
                await _refuse_second_active(db, user_id, current.sport_id)
            row.status, row.updated_at = after, when
            await db.flush()
            changed = await _whole_plan(db, row)
            await db.commit()
            return changed
