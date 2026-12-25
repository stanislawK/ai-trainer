from collections.abc import Mapping, Sequence
from uuid import UUID, uuid4

from sqlalchemy import Boolean, literal_column, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.orm import ExerciseOrm, ExerciseTextOrm
from ai_trainer.domain.exercises import CatalogueExercise

_IMPORTED_COLUMNS = (
    "sport_id",
    "name",
    "equipment",
    "body_part",
    "target",
    "secondary_muscles",
    "default_measure",
    "category",
    "attribution",
)
_TEXT_COLUMNS = ("instructions", "steps")


async def upsert_exercises(
    session: AsyncSession, exercises: Sequence[CatalogueExercise]
) -> tuple[int, int]:
    """How many rows were inserted and how many updated."""
    table = ExerciseOrm.__table__
    statement = insert(ExerciseOrm).values(
        [
            {
                "id": uuid4(),
                "source": exercise.source,
                "source_ref": exercise.source_ref,
                "sport_id": exercise.sport_id,
                "name": exercise.name,
                "equipment": exercise.equipment,
                "body_part": exercise.body_part,
                "target": exercise.target,
                "secondary_muscles": list(exercise.secondary_muscles),
                "default_measure": exercise.default_measure.value,
                "category": exercise.category.value,
                "attribution": exercise.attribution,
            }
            for exercise in exercises
        ]
    )
    # An unchanged row isn't rewritten, so a second import leaves every row version alone. `xmax`
    # is 0 only on a row this statement inserted.
    written = await session.execute(
        statement.on_conflict_do_update(
            constraint="exercises_source_source_ref_key",
            set_={column: statement.excluded[column] for column in _IMPORTED_COLUMNS},
            where=or_(
                *(
                    table.c[column].is_distinct_from(statement.excluded[column])
                    for column in _IMPORTED_COLUMNS
                )
            ),
        ).returning(literal_column("xmax = 0", Boolean()))
    )
    inserted = [row[0] for row in written]
    return sum(inserted), len(inserted) - sum(inserted)


async def catalogue_ids(
    session: AsyncSession, exercises: Sequence[CatalogueExercise]
) -> Mapping[tuple[str, str | None], UUID]:
    rows = await session.execute(
        select(ExerciseOrm.source, ExerciseOrm.source_ref, ExerciseOrm.id).where(
            ExerciseOrm.source.in_({exercise.source for exercise in exercises}),
            ExerciseOrm.source_ref.in_({exercise.source_ref for exercise in exercises}),
        )
    )
    return {(source, source_ref): id_ for source, source_ref, id_ in rows}


async def upsert_texts(
    session: AsyncSession,
    exercises: Sequence[CatalogueExercise],
    ids: Mapping[tuple[str, str | None], UUID],
) -> int:
    table = ExerciseTextOrm.__table__
    statement = insert(ExerciseTextOrm).values(
        [
            {
                "exercise_id": ids[exercise.source, exercise.source_ref],
                "lang": exercise_text.lang,
                "instructions": exercise_text.instructions,
                "steps": list(exercise_text.steps),
            }
            for exercise in exercises
            for exercise_text in exercise.texts
        ]
    )
    written = await session.execute(
        statement.on_conflict_do_update(
            index_elements=["exercise_id", "lang"],
            set_={column: statement.excluded[column] for column in _TEXT_COLUMNS},
            where=or_(
                *(
                    table.c[column].is_distinct_from(statement.excluded[column])
                    for column in _TEXT_COLUMNS
                )
            ),
        ).returning(table.c.exercise_id)
    )
    return len(written.all())
