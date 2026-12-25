from uuid import UUID, uuid4

from sqlalchemy import (
    ColumnElement,
    Row,
    SQLColumnExpression,
    case,
    func,
    literal_column,
    or_,
    text,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.orm import ExerciseAliasOrm, ExerciseOrm
from ai_trainer.domain.exercises import Exercise, ExerciseAlias, ExerciseMeasure

_CUSTOM_SOURCE = "custom"
# A description is the start of the imported instructions, short enough for a tool result.
MAX_DESCRIPTION = 200
# The exercise card's how-to text: the app is English only in v1 (G5).
CARD_LANG = "en"
# The full-text configuration of ADR-0031's search indexes.
_SIMPLE: ColumnElement[str] = literal_column("'simple'::regconfig")
ALIAS_COLUMNS = (
    ExerciseAliasOrm.exercise_id,
    ExerciseAliasOrm.alias,
    ExerciseAliasOrm.alias_norm,
)


def visible_to(user_id: UUID) -> ColumnElement[bool]:
    """A catalogue row or the athlete's own (ADR-0031 invariant 3)."""
    return or_(ExerciseOrm.owner_user_id.is_(None), ExerciseOrm.owner_user_id == user_id)


def custom_row(user_id: UUID, *, sport_id: str, name: str, measure: str) -> ExerciseOrm:
    """An athlete's own exercise, not yet added to a session."""
    return ExerciseOrm(
        id=uuid4(),
        sport_id=sport_id,
        owner_user_id=user_id,
        source=_CUSTOM_SOURCE,
        name=name,
        default_measure=measure,
    )


async def write_user_alias(
    session: AsyncSession, user_id: UUID, exercise_id: UUID, alias: str
) -> ExerciseAlias:
    """Maps the name onto one exercise, in the caller's transaction, replacing any earlier
    mapping of it. The caller has checked that `user_id` can see the exercise."""
    statement = insert(ExerciseAliasOrm).values(
        id=uuid4(), exercise_id=exercise_id, user_id=user_id, alias=alias
    )
    written = await session.execute(
        statement.on_conflict_do_update(
            index_elements=["user_id", "alias_norm"],
            index_where=text("user_id IS NOT NULL"),
            set_={"exercise_id": exercise_id, "alias": alias},
        ).returning(*ALIAS_COLUMNS)
    )
    return alias_from_row(written.one())


def name_score(
    column: SQLColumnExpression[str], name: SQLColumnExpression[str], floor: float
) -> ColumnElement[float]:
    """How well a stored name fits: its trigram similarity, and at least `floor` when it holds
    every word of the typed name (`simple` full text, as PostgreSQL has no Polish stemmer)."""
    words = func.plainto_tsquery(_SIMPLE, name)
    return func.greatest(
        func.similarity(column, name),
        case((func.to_tsvector(_SIMPLE, column).op("@@")(words), floor), else_=0.0),
    )


def flat(text_: str | None) -> str | None:
    # One line, whole: the exercise card clamps it and its More shows the rest (#581).
    return " ".join((text_ or "").split()) or None


def short(text_: str | None) -> str | None:
    # One line, cut at a word where there is one.
    one_line = flat(text_)
    if one_line is None:
        return None
    if len(one_line) <= MAX_DESCRIPTION:
        return one_line
    cut = one_line[: MAX_DESCRIPTION - 1]
    return (cut.rpartition(" ")[0] or cut) + "…"


def exercise_from_row(row: ExerciseOrm) -> Exercise:
    return Exercise(
        id=row.id,
        sport_id=row.sport_id,
        owner_user_id=row.owner_user_id,
        name=row.name,
        default_measure=ExerciseMeasure(row.default_measure),
    )


def alias_from_row(row: Row[UUID, str, str]) -> ExerciseAlias:
    return ExerciseAlias(exercise_id=row[0], alias=row[1], alias_norm=row[2])
