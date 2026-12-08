"""User-scoped reads over `athlete_machines` and their logged exercises (ADR-0037). Writes happen
only on draft confirm through the gym `ActivityStore` (`adapters/gym_machines.py`)."""

from collections.abc import Callable, Sequence
from uuid import UUID

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.exercise_repository import visible_to
from ai_trainer.adapters.orm import (
    AthleteMachineOrm,
    ExerciseOrm,
    ExerciseTextOrm,
    GymExerciseEntryOrm,
    TrainingSessionOrm,
)
from ai_trainer.domain.exercises import ExerciseMeasure
from ai_trainer.domain.sports.gym.machines import MachineCandidate, MachineExercise

_CARD_LANG = "en"


def _flat(text_: str | None) -> str | None:
    return " ".join((text_ or "").split()) or None


def _candidate(row: AthleteMachineOrm) -> MachineCandidate:
    return MachineCandidate(
        id=row.id,
        label=row.label,
        kind=row.kind,
        brand=row.brand,
        model=row.model,
        last_used_at=row.last_used_at,
    )


class SqlAlchemyMachineRepository:
    """Implements `MachineRepositoryPort` (ADR-0004: repositories live in adapters/)."""

    def __init__(self, session_factory: Callable[[], AsyncSession]) -> None:
        self._session_factory = session_factory

    async def shortlist(
        self, user_id: UUID, query: str, *, threshold: float, limit: int
    ) -> Sequence[MachineCandidate]:
        norm = func.exercise_name_norm(query)
        score = func.similarity(AthleteMachineOrm.match_text, norm)
        async with self._session_factory() as session:
            rows = await session.scalars(
                select(AthleteMachineOrm)
                .where(AthleteMachineOrm.user_id == user_id, score >= threshold)
                .order_by(
                    score.desc(),
                    AthleteMachineOrm.last_used_at.desc().nulls_last(),
                    AthleteMachineOrm.label,
                    AthleteMachineOrm.id,
                )
                .limit(limit)
            )
            return [_candidate(row) for row in rows]

    async def get(self, user_id: UUID, machine_id: UUID) -> MachineCandidate | None:
        async with self._session_factory() as session:
            row = await session.scalar(
                select(AthleteMachineOrm).where(
                    AthleteMachineOrm.id == machine_id,
                    AthleteMachineOrm.user_id == user_id,
                )
            )
            return None if row is None else _candidate(row)

    async def label_set(self, user_id: UUID) -> frozenset[str]:
        async with self._session_factory() as session:
            rows = await session.scalars(
                select(func.lower(AthleteMachineOrm.label)).where(
                    AthleteMachineOrm.user_id == user_id
                )
            )
            return frozenset(rows)

    async def exercises_on_machine(
        self, user_id: UUID, machine_id: UUID
    ) -> Sequence[MachineExercise]:
        async with self._session_factory() as session:
            rows = await session.execute(
                select(
                    ExerciseOrm.id,
                    ExerciseOrm.name,
                    ExerciseOrm.default_measure,
                    ExerciseOrm.equipment,
                    ExerciseOrm.target,
                    ExerciseTextOrm.instructions,
                )
                .join(GymExerciseEntryOrm, GymExerciseEntryOrm.exercise_id == ExerciseOrm.id)
                .join(
                    TrainingSessionOrm,
                    and_(
                        TrainingSessionOrm.id == GymExerciseEntryOrm.session_id,
                        TrainingSessionOrm.user_id == user_id,
                    ),
                )
                .outerjoin(
                    ExerciseTextOrm,
                    and_(
                        ExerciseTextOrm.exercise_id == ExerciseOrm.id,
                        ExerciseTextOrm.lang == _CARD_LANG,
                    ),
                )
                .where(
                    GymExerciseEntryOrm.user_id == user_id,
                    GymExerciseEntryOrm.athlete_machine_id == machine_id,
                    visible_to(user_id),
                )
                .group_by(
                    ExerciseOrm.id,
                    ExerciseOrm.name,
                    ExerciseOrm.default_measure,
                    ExerciseOrm.equipment,
                    ExerciseOrm.target,
                    ExerciseTextOrm.instructions,
                )
                .order_by(
                    func.count(GymExerciseEntryOrm.id).desc(),
                    func.max(TrainingSessionOrm.occurred_on).desc(),
                    ExerciseOrm.name,
                )
            )
            return [
                MachineExercise(
                    id=id_,
                    name=name,
                    default_measure=ExerciseMeasure(default_measure),
                    equipment=equipment,
                    target=target,
                    how=_flat(instructions),
                )
                for id_, name, default_measure, equipment, target, instructions in rows.tuples()
            ]
