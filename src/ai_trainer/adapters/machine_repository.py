"""User-scoped reads over `athlete_machines` and their logged exercises (ADR-0037). Writes happen
only on draft confirm through the gym `ActivityStore` (`adapters/gym_machines.py`)."""

from collections.abc import Callable, Collection, Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import and_, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.exercise_repository import visible_to
from ai_trainer.adapters.orm import (
    AthleteMachineOrm,
    ExerciseOrm,
    ExerciseTextOrm,
    GymExerciseEntryOrm,
    GymSetOrm,
    TrainingSessionOrm,
)
from ai_trainer.domain.exercises import ExerciseEntry, ExerciseMeasure, LoggedSet
from ai_trainer.domain.sports.gym.machines import (
    DuplicateMachineLabelError,
    ExerciseMachineCount,
    MachineCandidate,
    MachineExercise,
    UnknownMachineError,
)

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


def _number(value: object) -> float | None:
    return None if value is None else float(str(value))


def _logged_set(row: GymSetOrm) -> LoggedSet:
    return LoggedSet(
        set_no=row.set_no,
        reps=row.reps,
        load_kg=_number(row.load_kg),
        load_original=row.load_original,
        duration_s=row.duration_s,
        distance_m=_number(row.distance_m),
        band_label=row.band_label,
        incline_pct=_number(row.incline_pct),
        machine_level=row.machine_level,
        watts=row.watts,
    )


class SqlAlchemyMachineRepository:
    """Implements `MachineRepositoryPort` and `MachineContextPort` (ADR-0004: repositories live in
    adapters/)."""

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

    async def last_entry_on_machine(
        self, user_id: UUID, *, machine_id: UUID, exercise_id: UUID
    ) -> ExerciseEntry | None:
        async with self._session_factory() as session:
            found = (
                (
                    await session.execute(
                        select(
                            GymExerciseEntryOrm,
                            TrainingSessionOrm.occurred_on,
                            AthleteMachineOrm.label,
                        )
                        .join(
                            TrainingSessionOrm,
                            and_(
                                TrainingSessionOrm.id == GymExerciseEntryOrm.session_id,
                                TrainingSessionOrm.user_id == user_id,
                            ),
                        )
                        .join(
                            AthleteMachineOrm,
                            and_(
                                AthleteMachineOrm.id == GymExerciseEntryOrm.athlete_machine_id,
                                AthleteMachineOrm.user_id == user_id,
                            ),
                        )
                        .where(
                            GymExerciseEntryOrm.user_id == user_id,
                            GymExerciseEntryOrm.athlete_machine_id == machine_id,
                            GymExerciseEntryOrm.exercise_id == exercise_id,
                        )
                        .order_by(
                            TrainingSessionOrm.occurred_on.desc(),
                            TrainingSessionOrm.created_at.desc(),
                            GymExerciseEntryOrm.position.desc(),
                        )
                        .limit(1)
                    )
                )
                .tuples()
                .first()
            )
            if found is None:
                return None
            entry, occurred_on, machine_label = found
            sets = (
                await session.scalars(
                    select(GymSetOrm)
                    .where(GymSetOrm.user_id == user_id, GymSetOrm.entry_id == entry.id)
                    .order_by(GymSetOrm.set_no)
                )
            ).all()
        return ExerciseEntry(
            session_id=entry.session_id,
            occurred_on=occurred_on,
            name_as_typed=entry.name_as_typed,
            measure=ExerciseMeasure(entry.measure),
            per_side=entry.per_side,
            implements=entry.implements,
            rir=entry.rir,
            sets=tuple(_logged_set(row) for row in sets),
            machine_id=entry.athlete_machine_id,
            machine_label=machine_label,
        )

    async def exercise_machine_counts(
        self, user_id: UUID, exercise_ids: Collection[UUID]
    ) -> Sequence[ExerciseMachineCount]:
        if not exercise_ids:
            return ()
        async with self._session_factory() as session:
            rows = await session.execute(
                select(
                    GymExerciseEntryOrm.exercise_id,
                    GymExerciseEntryOrm.athlete_machine_id,
                    func.count(GymExerciseEntryOrm.id),
                )
                .where(
                    GymExerciseEntryOrm.user_id == user_id,
                    GymExerciseEntryOrm.exercise_id.in_(exercise_ids),
                )
                .group_by(
                    GymExerciseEntryOrm.exercise_id,
                    GymExerciseEntryOrm.athlete_machine_id,
                )
            )
            return [
                ExerciseMachineCount(exercise_id=ex_id, machine_id=mach_id, entries=count)
                for ex_id, mach_id, count in rows.tuples()
                if ex_id is not None
            ]

    async def rename(
        self, user_id: UUID, machine_id: UUID, label: str, *, updated_at: datetime
    ) -> MachineCandidate:
        clean = label.strip()
        async with self._session_factory() as session:
            try:
                row = await session.scalar(
                    update(AthleteMachineOrm)
                    .where(
                        AthleteMachineOrm.id == machine_id,
                        AthleteMachineOrm.user_id == user_id,
                    )
                    .values(label=clean, updated_at=updated_at)
                    .returning(AthleteMachineOrm)
                )
            except IntegrityError:
                await session.rollback()
                raise DuplicateMachineLabelError from None
            if row is None:
                raise UnknownMachineError(machine_id)
            candidate = _candidate(row)
            await session.commit()
            return candidate
