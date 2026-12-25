from collections.abc import Callable, Collection, Mapping, Sequence
from uuid import UUID

from sqlalchemy import (
    ARRAY,
    Text,
    Uuid,
    and_,
    cast,
    column,
    func,
    or_,
    select,
)
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.exercise_catalogue_write import (
    catalogue_ids,
    upsert_exercises,
    upsert_texts,
)
from ai_trainer.adapters.exercise_rows import (
    ALIAS_COLUMNS,
    CARD_LANG,
    MAX_DESCRIPTION,
    alias_from_row,
    custom_row,
    exercise_from_row,
    flat,
    name_score,
    short,
    visible_to,
    write_user_alias,
)
from ai_trainer.adapters.orm import ExerciseAliasOrm, ExerciseOrm, ExerciseTextOrm
from ai_trainer.domain.exercises import (
    CatalogueExercise,
    CatalogueWrite,
    Exercise,
    ExerciseAlias,
    ExerciseCandidate,
    ExerciseCategory,
    ExerciseDetail,
    ExerciseLabel,
    ExerciseMeasure,
)

__all__ = [
    "MAX_DESCRIPTION",
    "SqlAlchemyExerciseRepository",
    "custom_row",
    "visible_to",
    "write_user_alias",
]


class SqlAlchemyExerciseRepository:
    """Implements `ExerciseRepositoryPort` (ADR-0004: repositories live in adapters/)."""

    def __init__(self, session_factory: Callable[[], AsyncSession]) -> None:
        self._session_factory = session_factory

    async def upsert_catalogue(self, exercises: Sequence[CatalogueExercise]) -> CatalogueWrite:
        async with self._session_factory() as session:
            inserted, updated = await upsert_exercises(session, exercises)
            ids = await catalogue_ids(session, exercises)
            texts_written = await upsert_texts(session, exercises, ids)
            await session.commit()
        return CatalogueWrite(
            inserted=inserted,
            updated=updated,
            unchanged=len(exercises) - inserted - updated,
            texts_written=texts_written,
        )

    async def get(self, user_id: UUID, exercise_id: UUID) -> Exercise | None:
        async with self._session_factory() as session:
            row = await session.scalar(
                select(ExerciseOrm).where(ExerciseOrm.id == exercise_id, visible_to(user_id))
            )
            return None if row is None else exercise_from_row(row)

    async def match_user_aliases(
        self, user_id: UUID, *, sport_id: str, names: Sequence[str], near: float
    ) -> Mapping[str, UUID]:
        typed = func.unnest(cast(list(names), ARRAY(Text))).column_valued("typed")
        norm = func.exercise_name_norm(typed)
        similarity = func.similarity(ExerciseAliasOrm.alias_norm, norm)
        exact = ExerciseAliasOrm.alias_norm == norm
        async with self._session_factory() as session:
            rows = await session.execute(
                select(typed, ExerciseAliasOrm.exercise_id)
                .ext(distinct_on(typed))
                .join(ExerciseAliasOrm, or_(exact, similarity >= near))
                .join(ExerciseOrm, ExerciseOrm.id == ExerciseAliasOrm.exercise_id)
                .where(ExerciseAliasOrm.user_id == user_id, ExerciseOrm.sport_id == sport_id)
                .order_by(typed, exact.desc(), similarity.desc(), ExerciseAliasOrm.alias_norm)
            )
            return dict(rows.all())

    async def shortlist(
        self,
        user_id: UUID,
        *,
        sport_id: str,
        name: str,
        measure: str,
        floor: float,
        limit: int,
        equipment: Collection[str] | None = None,
    ) -> Sequence[ExerciseCandidate]:
        typed = func.exercise_name_norm(name)
        by_alias = (
            select(func.max(name_score(ExerciseAliasOrm.alias_norm, typed, floor)))
            .where(
                ExerciseAliasOrm.exercise_id == ExerciseOrm.id,
                or_(ExerciseAliasOrm.user_id.is_(None), ExerciseAliasOrm.user_id == user_id),
            )
            .scalar_subquery()
        )
        score = func.greatest(
            name_score(func.exercise_name_norm(ExerciseOrm.name), typed, floor),
            func.coalesce(by_alias, 0.0),
        )
        base = (
            select(
                ExerciseOrm.id,
                ExerciseOrm.name,
                ExerciseOrm.equipment,
                ExerciseOrm.target,
                ExerciseTextOrm.instructions,
                score,
            )
            .outerjoin(
                ExerciseTextOrm,
                and_(
                    ExerciseTextOrm.exercise_id == ExerciseOrm.id,
                    ExerciseTextOrm.lang == CARD_LANG,
                ),
            )
            .where(ExerciseOrm.sport_id == sport_id, visible_to(user_id), score >= floor)
            .order_by(
                (ExerciseOrm.default_measure == measure).desc(),
                score.desc(),
                ExerciseOrm.name,
            )
            .limit(limit)
        )
        async with self._session_factory() as session:
            rows = (
                (await session.execute(base.where(ExerciseOrm.equipment.in_(equipment)))).all()
                if equipment
                else []
            )
            if not rows:
                rows = (await session.execute(base)).all()
            return [
                ExerciseCandidate(
                    id=id_,
                    name=found,
                    equipment=row_equipment,
                    target=target,
                    how=flat(how),
                    name_score=float(fit),
                )
                for id_, found, row_equipment, target, how, fit in rows
            ]

    async def candidates(
        self, user_id: UUID, exercise_ids: Sequence[UUID], *, measure: str
    ) -> Sequence[ExerciseCandidate]:
        async with self._session_factory() as session:
            rows = await session.execute(
                select(
                    ExerciseOrm.id,
                    ExerciseOrm.name,
                    ExerciseOrm.equipment,
                    ExerciseOrm.target,
                    ExerciseTextOrm.instructions,
                    ExerciseOrm.default_measure,
                )
                .outerjoin(
                    ExerciseTextOrm,
                    and_(
                        ExerciseTextOrm.exercise_id == ExerciseOrm.id,
                        ExerciseTextOrm.lang == CARD_LANG,
                    ),
                )
                .where(ExerciseOrm.id.in_(exercise_ids), visible_to(user_id))
            )
            found = {
                id_: (
                    default == measure,
                    ExerciseCandidate(
                        id=id_, name=name, equipment=equipment, target=target, how=flat(how)
                    ),
                )
                for id_, name, equipment, target, how, default in rows
            }
        # The entry's own measure first, as the trigram shortlist orders it; the given order
        # otherwise (a stable sort over the order given).
        ordered = [found[exercise_id] for exercise_id in exercise_ids if exercise_id in found]
        return [candidate for _, candidate in sorted(ordered, key=lambda pair: not pair[0])]

    async def labels(
        self, user_id: UUID, *, named: Mapping[str, UUID], near: float
    ) -> Mapping[str, ExerciseLabel]:
        pairs = (
            func.unnest(cast(list(named), ARRAY(Text)), cast(list(named.values()), ARRAY(Uuid)))
            .table_valued(column("typed", Text), column("exercise_id", Uuid))
            .render_derived(name="pairs")
        )
        norm = func.exercise_name_norm(pairs.c.typed)
        similarity = func.similarity(ExerciseAliasOrm.alias_norm, norm)
        exact = ExerciseAliasOrm.alias_norm == norm
        async with self._session_factory() as session:
            names = await session.execute(
                select(ExerciseOrm.id, ExerciseOrm.name).where(
                    ExerciseOrm.id.in_(named.values()), visible_to(user_id)
                )
            )
            by_id = dict(names.all())
            aliases = await session.execute(
                select(pairs.c.typed, ExerciseAliasOrm.alias, exact)
                .ext(distinct_on(pairs.c.typed))
                .join(
                    ExerciseAliasOrm,
                    and_(
                        ExerciseAliasOrm.exercise_id == pairs.c.exercise_id,
                        ExerciseAliasOrm.user_id == user_id,
                        or_(exact, similarity >= near),
                    ),
                )
                .order_by(pairs.c.typed, exact.desc(), similarity.desc(), ExerciseAliasOrm.alias)
            )
            usual = {typed: alias for typed, alias, is_exact in aliases if not is_exact}
        return {
            typed: ExerciseLabel(name=by_id[exercise_id], usual=usual.get(typed))
            for typed, exercise_id in named.items()
            if exercise_id in by_id
        }

    async def describe(
        self, user_id: UUID, exercise_ids: Sequence[UUID], *, lang: str
    ) -> Sequence[ExerciseDetail]:
        async with self._session_factory() as session:
            rows = await session.scalars(
                select(ExerciseOrm).where(ExerciseOrm.id.in_(exercise_ids), visible_to(user_id))
            )
            by_id = {row.id: row for row in rows}
            texts = await session.execute(
                select(ExerciseTextOrm.exercise_id, ExerciseTextOrm.instructions)
                .where(ExerciseTextOrm.exercise_id.in_(by_id))
                .order_by(
                    ExerciseTextOrm.exercise_id,
                    (ExerciseTextOrm.lang == lang).desc(),
                    ExerciseTextOrm.lang,
                )
            )
            first: dict[UUID, str] = {}
            for exercise_id, instructions in texts:
                first.setdefault(exercise_id, instructions)
        return [
            ExerciseDetail(
                id=by_id[exercise_id].id,
                name=by_id[exercise_id].name,
                equipment=by_id[exercise_id].equipment,
                target=by_id[exercise_id].target,
                category=ExerciseCategory(by_id[exercise_id].category),
                description=short(first.get(exercise_id)),
            )
            for exercise_id in exercise_ids
            if exercise_id in by_id
        ]

    async def create_custom(
        self, user_id: UUID, *, sport_id: str, name: str, default_measure: ExerciseMeasure
    ) -> Exercise:
        async with self._session_factory() as session:
            row = custom_row(user_id, sport_id=sport_id, name=name, measure=default_measure.value)
            session.add(row)
            exercise = exercise_from_row(row)
            await session.commit()
            return exercise

    async def add_user_alias(
        self, user_id: UUID, exercise_id: UUID, alias: str
    ) -> ExerciseAlias | None:
        async with self._session_factory() as session:
            visible = await session.scalar(
                select(ExerciseOrm.id).where(ExerciseOrm.id == exercise_id, visible_to(user_id))
            )
            if visible is None:
                return None
            alias_row = await write_user_alias(session, user_id, exercise_id, alias)
            await session.commit()
            return alias_row

    async def user_aliases(self, user_id: UUID) -> Sequence[ExerciseAlias]:
        async with self._session_factory() as session:
            rows = await session.execute(
                select(*ALIAS_COLUMNS)
                .where(ExerciseAliasOrm.user_id == user_id)
                .order_by(ExerciseAliasOrm.alias_norm)
            )
            return [alias_from_row(row) for row in rows]
