"""The athlete's delete of a saved session through `SqlAlchemySessionDeleter` (ticket #518,
ADR-0022, ADR-0032): one user-scoped `DELETE` takes the session, and its sources, gym entries and
sets go by their cascades; a draft that pointed at it keeps its row with no session; the
athlete's bands, aliases and custom exercises stay (ADR-0031 invariant 3); an unknown session or
another athlete's is not found and nothing is deleted. The delete stamps those drafts with when
it happened (#931), and locks them before the session."""

import asyncio
from collections.abc import AsyncIterator, Callable
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession

from ai_trainer.adapters.db import build_engine, build_session_factory
from ai_trainer.adapters.exercise_repository import SqlAlchemyExerciseRepository
from ai_trainer.adapters.training_session_editor import SqlAlchemySessionDeleter
from ai_trainer.domain.training import SessionNotFoundError
from ai_trainer.settings import Settings
from tests.chat_support import FROZEN_NOW, FixedClock
from tests.integration.test_gym_activity_store import _custom, _gym, _id, _logged, _sets, _settled
from tests.integration.test_session_continuity_repository import (
    _START,
    _Athlete,
    _athlete,
    _session,
)

_AFTER = _START + timedelta(minutes=5)


class _LaterClock:
    def now(self) -> datetime:
        return FROZEN_NOW + timedelta(hours=1)


def _deleter(factory: Callable[[], AsyncSession]) -> SqlAlchemySessionDeleter:
    return SqlAlchemySessionDeleter(factory, clock=FixedClock())


async def _stamps(factory: Callable[[], AsyncSession], athlete: _Athlete) -> list[datetime | None]:
    """When the session of each of the athlete's drafts was deleted, oldest draft first."""
    async with factory() as db:
        rows = await db.scalars(
            text(
                "SELECT session_deleted_at FROM session_drafts WHERE user_id = :id"
                " ORDER BY created_at, id"
            ),
            {"id": athlete.user_id},
        )
        return list(rows.all())


async def _count(factory: Callable[[], AsyncSession], sql: str, **params: Any) -> int:
    async with factory() as db:
        return int(await db.scalar(text(sql), params) or 0)


async def _remaining(factory: Callable[[], AsyncSession], session_id: UUID) -> tuple[int, ...]:
    """The session's own rows: itself, its sources, its gym entries and its sets."""
    return (
        await _count(
            factory, "SELECT count(*) FROM training_sessions WHERE id = :id", id=session_id
        ),
        await _count(
            factory,
            "SELECT count(*) FROM training_session_sources WHERE session_id = :id",
            id=session_id,
        ),
        await _count(
            factory,
            "SELECT count(*) FROM gym_exercise_entries WHERE session_id = :id",
            id=session_id,
        ),
        len(await _sets(factory, session_id)),
    )


async def test_delete_removes_the_session_and_its_rows_and_keeps_the_athletes_own(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    athlete = await _athlete(db_session_factory, "delete-own")
    exercise_id = await _custom(athlete, db_session_factory, "Bench")
    confirmed = await _logged(athlete, "bench 3x8 60", _settled(exercise_id, "bench press"))
    session_id = _id(confirmed.session_id)
    await _logged(
        athlete,
        "red band rows",
        _gym({"name": "rows", "sets": 3, "reps": 10, "band": "red"}),
        extends=session_id,
    )
    assert await _remaining(db_session_factory, session_id) == (1, 2, 2, 6)

    await _deleter(db_session_factory).delete(athlete.user_id, session_id)

    assert await _remaining(db_session_factory, session_id) == (0, 0, 0, 0)
    assert await _session(db_session_factory, session_id) is None
    # The drafts that made it keep their rows, pointing at no session.
    async with db_session_factory() as db:
        drafts = (
            await db.execute(
                text("SELECT session_id FROM session_drafts WHERE id = :id"),
                {"id": confirmed.id},
            )
        ).all()
    assert [row[0] for row in drafts] == [None]
    # The athlete's own data stays (ADR-0031 invariant 3, ADR-0032).
    exercises = SqlAlchemyExerciseRepository(db_session_factory)
    [alias] = await exercises.user_aliases(athlete.user_id)
    assert (alias.alias, alias.exercise_id) == ("bench press", exercise_id)
    assert await exercises.get(athlete.user_id, exercise_id) is not None
    assert (
        await _count(
            db_session_factory,
            "SELECT count(*) FROM athlete_bands WHERE user_id = :id",
            id=athlete.user_id,
        )
        == 1
    )


async def test_unknown_session_is_not_found(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    athlete = await _athlete(db_session_factory, "delete-unknown")

    with pytest.raises(SessionNotFoundError):
        await _deleter(db_session_factory).delete(athlete.user_id, uuid4())


async def test_another_athletes_session_is_not_found_and_kept(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    owner = await _athlete(db_session_factory, "delete-owner")
    stranger = await _athlete(db_session_factory, "delete-stranger")
    exercise_id = await _custom(owner, db_session_factory, "Bench")
    confirmed = await _logged(owner, "bench 3x8 60", _settled(exercise_id, "bench press"))
    session_id = _id(confirmed.session_id)
    before = await _remaining(db_session_factory, session_id)

    with pytest.raises(SessionNotFoundError):
        await _deleter(db_session_factory).delete(stranger.user_id, session_id)

    assert await _remaining(db_session_factory, session_id) == before == (1, 1, 1, 3)


async def test_a_delete_stamps_every_draft_that_made_the_session_and_no_other(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    athlete = await _athlete(db_session_factory, "delete-stamps")
    exercise_id = await _custom(athlete, db_session_factory, "Bench")
    bench = _settled(exercise_id, "bench press")
    first = await _logged(athlete, "bench 3x8 60", bench)
    session_id = _id(first.session_id)
    await _logged(athlete, "more bench", bench, at=_AFTER, extends=session_id)
    await _logged(athlete, "bench, another day", bench, at=_AFTER + timedelta(hours=5))

    await _deleter(db_session_factory).delete(athlete.user_id, session_id)

    assert await _stamps(db_session_factory, athlete) == [FROZEN_NOW, FROZEN_NOW, None]


async def test_a_delete_that_finds_no_session_marks_no_draft(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    owner = await _athlete(db_session_factory, "mark-owner")
    stranger = await _athlete(db_session_factory, "mark-stranger")
    exercise_id = await _custom(owner, db_session_factory, "Bench")
    confirmed = await _logged(owner, "bench 3x8 60", _settled(exercise_id, "bench press"))
    session_id = _id(confirmed.session_id)

    for user_id, wanted in ((owner.user_id, uuid4()), (stranger.user_id, session_id)):
        with pytest.raises(SessionNotFoundError):
            await _deleter(db_session_factory).delete(user_id, wanted)
        assert await _stamps(db_session_factory, owner) == [None]

    await _deleter(db_session_factory).delete(owner.user_id, session_id)
    later = SqlAlchemySessionDeleter(db_session_factory, clock=_LaterClock())
    with pytest.raises(SessionNotFoundError):
        await later.delete(owner.user_id, session_id)
    assert await _stamps(db_session_factory, owner) == [FROZEN_NOW]


@pytest.fixture
async def committed() -> AsyncIterator[tuple[AsyncEngine, _Athlete]]:
    """An athlete on real connections, removed afterwards with all they own."""
    engine = build_engine(str(Settings().database_url))
    athlete = await _athlete(build_session_factory(engine), f"delete-race-{uuid4()}")
    try:
        yield engine, athlete
    finally:
        async with engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM users WHERE id = :id"), {"id": athlete.user_id}
            )
        await engine.dispose()


async def _takes_the_session_first(
    factory: Callable[[], AsyncSession],
    holder: AsyncConnection,
    deleting: asyncio.Task[None],
    session_id: UUID,
) -> None:
    """Once the delete waits for the draft `holder` has locked, `holder` can lock the session."""
    blocker = await holder.scalar(text("SELECT pg_backend_pid()"))
    while not await _count(
        factory,
        "SELECT count(*) FROM pg_stat_activity WHERE :pid = ANY(pg_blocking_pids(pid))",
        pid=blocker,
    ):
        assert not deleting.done()
        await asyncio.sleep(0.01)
    await holder.execute(
        text("SELECT id FROM training_sessions WHERE id = :id FOR UPDATE NOWAIT"),
        {"id": session_id},
    )


async def test_a_delete_waits_for_an_undo_of_the_same_draft(
    committed: tuple[AsyncEngine, _Athlete],
) -> None:
    """An undo locks the draft, then the session. A delete that held the session while it waited
    for the draft would deadlock with it."""
    engine, athlete = committed
    factory = build_session_factory(engine)
    exercise_id = await _custom(athlete, factory, "Bench")
    confirmed = await _logged(athlete, "bench 3x8 60", _settled(exercise_id, "bench press"))
    session_id = _id(confirmed.session_id)

    async with asyncio.TaskGroup() as group, asyncio.timeout(10), engine.begin() as undo:
        await undo.execute(
            text("SELECT id FROM session_drafts WHERE id = :id FOR UPDATE"), {"id": confirmed.id}
        )
        deleting = group.create_task(_deleter(factory).delete(athlete.user_id, session_id))
        await _takes_the_session_first(factory, undo, deleting, session_id)

    assert await _remaining(factory, session_id) == (0, 0, 0, 0)
    assert await _stamps(factory, athlete) == [FROZEN_NOW]


async def test_a_delete_waits_for_a_confirm_that_adds_to_the_session_and_stamps_its_draft(
    committed: tuple[AsyncEngine, _Athlete],
) -> None:
    """A confirm locks its pending draft, then the session the draft extends. The delete's cascade
    clears `extends_session_id` on that draft, so it would deadlock with the confirm too."""
    engine, athlete = committed
    factory = build_session_factory(engine)
    exercise_id = await _custom(athlete, factory, "Bench")
    bench = _settled(exercise_id, "bench press")
    session_id = _id((await _logged(athlete, "bench 3x8 60", bench)).session_id)
    added = await athlete.draft("more bench", _AFTER, bench, sport_id="gym", extends=session_id)

    async with asyncio.TaskGroup() as group, asyncio.timeout(10), engine.begin() as confirm:
        await confirm.execute(
            text("SELECT id FROM session_drafts WHERE id = :id FOR UPDATE"), {"id": added.id}
        )
        deleting = group.create_task(_deleter(factory).delete(athlete.user_id, session_id))
        await _takes_the_session_first(factory, confirm, deleting, session_id)
        await confirm.execute(
            text("UPDATE session_drafts SET status = 'confirmed', session_id = :s WHERE id = :id"),
            {"s": session_id, "id": added.id},
        )

    assert await _remaining(factory, session_id) == (0, 0, 0, 0)
    assert await _stamps(factory, athlete) == [FROZEN_NOW, FROZEN_NOW]


async def test_a_pending_draft_that_only_extends_the_deleted_session_is_not_stamped(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    athlete = await _athlete(db_session_factory, "delete-extended")
    exercise_id = await _custom(athlete, db_session_factory, "Bench")
    bench = _settled(exercise_id, "bench press")
    session_id = _id((await _logged(athlete, "bench 3x8 60", bench)).session_id)
    await athlete.draft("more bench", _AFTER, bench, sport_id="gym", extends=session_id)

    await _deleter(db_session_factory).delete(athlete.user_id, session_id)

    assert await _stamps(db_session_factory, athlete) == [FROZEN_NOW, None]
