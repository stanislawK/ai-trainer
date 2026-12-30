"""`GET /history` and `GET /history/{id}` on PostgreSQL (PRD 0011 F3, B4, ADR-0005, ticket #515):
the athlete's own gym sessions newest first with canonical names and sets, the empty state, the
session view, and another athlete's sessions never listed and never opened."""

from collections.abc import Callable
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID, uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.climbing_session_reader import SqlAlchemyClimbingSessionReader
from ai_trainer.adapters.cycling_session_reader import SqlAlchemyRideSessionReader
from ai_trainer.adapters.gym_session_reader import SqlAlchemyGymSessionReader
from ai_trainer.adapters.orm import (
    ExerciseOrm,
    GymExerciseEntryOrm,
    GymSetOrm,
    TrainingSessionOrm,
    TrainingSessionSourceOrm,
)
from ai_trainer.adapters.training_session_editor import (
    SqlAlchemySessionDeleter,
    SqlAlchemySessionEditor,
)
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.application.session_history import (
    ClimbingSessionEdit,
    GymSessionDelete,
    GymSessionEdit,
    GymSessionHistory,
    RideSessionEdit,
    SessionEdit,
    SessionHistory,
)
from ai_trainer.domain.sports.registry import default_sport_registry
from ai_trainer.domain.users import NewUser, User, UserStatus
from ai_trainer.web.csrf import CsrfMiddleware
from ai_trainer.web.history import build_history_router
from ai_trainer.web.icons import render_icon
from ai_trainer.web.templating import build_templates
from tests.activity_support import STORES
from tests.chat_support import FixedClock, sign_in_as

_SET = tuple[int | None, Decimal | None, str | None]


async def _user(factory: Callable[[], AsyncSession]) -> User:
    sub = f"history-{uuid4()}"
    return await SqlAlchemyUsersRepository(factory).create(
        NewUser(
            sub=sub, email=f"{sub}@example.com", name=None, locale="en", status=UserStatus.ACTIVE
        )
    )


async def _session(
    factory: Callable[[], AsyncSession],
    user: User,
    day: date,
    logged_at: datetime,
    exercises: dict[str, list[_SET]],
    *,
    canonical: dict[str, str] | None = None,
    duration_min: int | None = None,
    rpe: int | None = None,
) -> UUID:
    """A gym session with its source log and one entry per `exercises` item, its sets as
    (reps, kg, text as typed); `canonical` settles a typed name to a custom exercise."""
    session_id, source_id = uuid4(), uuid4()
    async with factory() as db:
        db.add(
            TrainingSessionOrm(
                id=session_id,
                user_id=user.id,
                sport_id="gym",
                occurred_on=day,
                timezone="Europe/Warsaw",
                payload={},
                payload_version=2,
                duration_min=duration_min,
                rpe=rpe,
                created_at=logged_at,
                updated_at=logged_at,
            )
        )
        await db.flush()
        db.add(
            TrainingSessionSourceOrm(
                id=source_id,
                user_id=user.id,
                session_id=session_id,
                raw_text="log",
                source="chat",
                logged_at=logged_at,
            )
        )
        await db.flush()
        for position, (name, sets) in enumerate(exercises.items(), start=1):
            exercise_id = None
            if canonical and name in canonical:
                exercise_id = uuid4()
                db.add(
                    ExerciseOrm(
                        id=exercise_id,
                        sport_id="gym",
                        owner_user_id=user.id,
                        source="custom",
                        name=canonical[name],
                        default_measure="load_reps",
                    )
                )
                await db.flush()
            entry_id = uuid4()
            db.add(
                GymExerciseEntryOrm(
                    id=entry_id,
                    user_id=user.id,
                    session_id=session_id,
                    source_id=source_id,
                    position=position,
                    exercise_id=exercise_id,
                    name_as_typed=name,
                    measure="load_reps",
                )
            )
            await db.flush()
            for set_no, (reps, kg, original) in enumerate(sets, start=1):
                db.add(
                    GymSetOrm(
                        user_id=user.id,
                        entry_id=entry_id,
                        set_no=set_no,
                        reps=reps,
                        load_kg=kg,
                        load_original=original,
                    )
                )
        await db.commit()
    return session_id


def _client(factory: Callable[[], AsyncSession], user: User) -> TestClient:
    app = FastAPI()
    reader = SqlAlchemyGymSessionReader(factory)
    rides = SqlAlchemyRideSessionReader(factory)
    climbing = SqlAlchemyClimbingSessionReader(factory)
    editor = SqlAlchemySessionEditor(factory, stores=STORES, clock=FixedClock())
    app.include_router(
        build_history_router(
            build_templates(),
            sports=default_sport_registry(),
            history=SessionHistory(GymSessionHistory(reader), rides, climbing),
            editing=SessionEdit(
                GymSessionEdit(reader, editor),
                RideSessionEdit(rides, editor),
                ClimbingSessionEdit(climbing, editor),
            ),
            deleting=GymSessionDelete(SqlAlchemySessionDeleter(factory, clock=FixedClock())),
        )
    )
    sign_in_as(app, user.model_copy(update={"timezone": "Europe/Warsaw"}))
    return TestClient(app)


_BENCH: list[_SET] = [(8, Decimal("60"), "60 kg")] * 3


async def test_lists_three_gym_sessions_newest_first_with_canonical_names_and_sets(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    user = await _user(db_session_factory)
    await _session(
        db_session_factory, user, date(2026, 10, 1), datetime(2026, 10, 1, 16, 30, tzinfo=UTC),
        {"squat": [(5, Decimal("100"), "100 kg")]},
    )  # fmt: skip
    await _session(
        db_session_factory, user, date(2026, 11, 3), datetime(2026, 11, 3, 17, 40, tzinfo=UTC),
        {"bench": _BENCH}, canonical={"bench": "Barbell Bench Press"},
    )  # fmt: skip
    await _session(
        db_session_factory, user, date(2026, 10, 20), datetime(2026, 10, 20, 6, 15, tzinfo=UTC),
        {"pull-up": [(8, None, None)] * 3},
    )  # fmt: skip

    page = _client(db_session_factory, user).get("/history").text

    assert page.index("Barbell Bench Press") < page.index("Pull-up") < page.index("Squat")
    assert "3 \u00d7 8 · 60 kg" in page
    assert "3 \u00d7 8" in page
    assert f"18:40 · {render_icon('dumbbell', 'size-3.5')}<span>Gym · 1 exercise</span>" in page


async def test_empty_history_shows_empty_state(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    user = await _user(db_session_factory)

    page = _client(db_session_factory, user).get("/history").text

    assert "No sessions yet" in page
    assert "Log a session in the chat" in page


async def test_other_users_sessions_never_listed(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    alice, bob = await _user(db_session_factory), await _user(db_session_factory)
    await _session(
        db_session_factory, bob, date(2026, 11, 3), datetime(2026, 11, 3, 17, 40, tzinfo=UTC),
        {"secret lift": _BENCH},
    )  # fmt: skip

    page = _client(db_session_factory, alice).get("/history").text

    assert "Secret lift" not in page
    assert "No sessions yet" in page


async def test_other_users_session_id_is_404(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    alice, bob = await _user(db_session_factory), await _user(db_session_factory)
    theirs = await _session(
        db_session_factory, bob, date(2026, 11, 3), datetime(2026, 11, 3, 17, 40, tzinfo=UTC),
        {"secret lift": _BENCH},
    )  # fmt: skip

    response = _client(db_session_factory, alice).get(f"/history/{theirs}")

    assert response.status_code == 404
    assert "Secret lift" not in response.text


async def test_unknown_session_id_is_404(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    user = await _user(db_session_factory)
    client = _client(db_session_factory, user)

    assert client.get(f"/history/{uuid4()}").status_code == 404
    assert client.get("/history/not-an-id").status_code == 404


async def test_session_view_shows_exercise_lines(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    user = await _user(db_session_factory)
    opened = await _session(
        db_session_factory, user, date(2026, 11, 5), datetime(2026, 11, 5, 17, 40, tzinfo=UTC),
        {"bench": _BENCH}, canonical={"bench": "Barbell Bench Press"},
    )  # fmt: skip

    page = _client(db_session_factory, user).get(f"/history/{opened}").text

    assert 'aria-label="Saved session"' in page
    assert "Thu 5 Nov" in page
    assert "18:40 · Gym · 1 exercise" in page
    assert "3 \u00d7 8 · 60 kg" in page
    assert f'hx-get="/history/{opened}/edit"' in page
    assert 'data-history-delete="history-delete"' in page
    assert 'aria-current="true"' in page


async def test_session_view_shows_duration_and_rpe_and_leaves_them_out_when_not_given(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    user = await _user(db_session_factory)
    timed = await _session(
        db_session_factory, user, date(2026, 11, 5), datetime(2026, 11, 5, 17, 40, tzinfo=UTC),
        {"bench": _BENCH}, duration_min=50, rpe=8,
    )  # fmt: skip
    bare = await _session(
        db_session_factory, user, date(2026, 11, 4), datetime(2026, 11, 4, 17, 40, tzinfo=UTC),
        {"bench": _BENCH},
    )  # fmt: skip
    client = _client(db_session_factory, user)

    with_meta = client.get(f"/history/{timed}").text
    without = client.get(f"/history/{bare}").text

    assert "50 min" in with_meta
    assert "RPE 8" in with_meta
    assert "lucide-clock" not in without
    assert "RPE" not in without


async def test_session_rows_link_to_progress(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    user = await _user(db_session_factory)
    opened = await _session(
        db_session_factory, user, date(2026, 11, 5), datetime(2026, 11, 5, 17, 40, tzinfo=UTC),
        {"bench": _BENCH, "squat": _BENCH},
    )  # fmt: skip

    page = _client(db_session_factory, user).get(f"/history/{opened}").text

    assert f'href="/history/{opened}/exercises/0"' in page
    assert f'href="/history/{opened}/exercises/1"' in page


async def test_htmx_request_gets_partial(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    user = await _user(db_session_factory)
    opened = await _session(
        db_session_factory, user, date(2026, 11, 5), datetime(2026, 11, 5, 17, 40, tzinfo=UTC),
        {"bench": _BENCH},
    )  # fmt: skip
    client = _client(db_session_factory, user)

    for path in ("/history", f"/history/{opened}"):
        partial = client.get(path, headers={"HX-Request": "true"}).text

        assert '<div id="history-content"' in partial
        assert "<html" not in partial


async def test_session_view_offers_delete_in_its_dialog(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    user = await _user(db_session_factory)
    opened = await _session(
        db_session_factory, user, date(2026, 11, 5), datetime(2026, 11, 5, 17, 40, tzinfo=UTC),
        {"bench": _BENCH},
    )  # fmt: skip

    page = _client(db_session_factory, user).get(f"/history/{opened}").text

    assert '<dialog id="history-delete"' in page
    assert "Delete this session?" in page
    assert "This can&#39;t be undone." in page or "This can't be undone." in page
    assert "Delete session" in page
    assert f'hx-delete="/history/{opened}"' in page
    assert 'hx-disable="this"' in page  # a double tap sends one DELETE
    assert 'hx-target="#history-content"' in page
    assert "/static/js/history_delete.js" in page


async def test_history_list_offers_no_delete(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    user = await _user(db_session_factory)
    await _session(
        db_session_factory, user, date(2026, 11, 5), datetime(2026, 11, 5, 17, 40, tzinfo=UTC),
        {"bench": _BENCH},
    )  # fmt: skip

    page = _client(db_session_factory, user).get("/history").text

    assert "hx-delete" not in page
    assert "This session was already deleted." not in page


async def test_delete_without_a_csrf_token_is_refused(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    user = await _user(db_session_factory)
    opened = await _session(
        db_session_factory, user, date(2026, 11, 5), datetime(2026, 11, 5, 17, 40, tzinfo=UTC),
        {"bench": _BENCH},
    )  # fmt: skip
    client = _client(db_session_factory, user)
    app = client.app
    assert isinstance(app, FastAPI)
    app.add_middleware(CsrfMiddleware, secret_key=b"history-csrf", templates=build_templates())

    response = client.delete(f"/history/{opened}", headers={"HX-Request": "true"})

    assert response.status_code == 403
    assert client.get(f"/history/{opened}").status_code == 200


async def test_list_and_session_lines_show_the_pace_of_a_timed_distance(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    """A rower set of 2000 m in 7:50 reads with its pace on the History list and in the
    session (PRD 0013 B42, ticket #626)."""
    user = await _user(db_session_factory)
    opened = await _session(
        db_session_factory, user, date(2026, 11, 19), datetime(2026, 11, 19, 17, 40, tzinfo=UTC),
        {"rower": []},
    )  # fmt: skip
    async with db_session_factory() as db:
        entry = (
            await db.execute(
                select(GymExerciseEntryOrm).where(
                    GymExerciseEntryOrm.session_id == opened,
                    GymExerciseEntryOrm.user_id == user.id,
                )
            )
        ).scalar_one()
        entry.measure = "distance_time"
        db.add(
            GymSetOrm(
                user_id=user.id,
                entry_id=entry.id,
                set_no=1,
                duration_s=470,
                distance_m=Decimal("2000"),
            )
        )
        await db.commit()
    client = _client(db_session_factory, user)

    listed = client.get("/history").text
    session = client.get(f"/history/{opened}").text

    assert "2000 m in 7:50 · 1:57.5 /500 m" in listed
    assert "2000 m in 7:50 · 1:57.5 /500 m" in session


async def _machine_session(
    factory: Callable[[], AsyncSession], user: User, name: str, gym_set: GymSetOrm
) -> UUID:
    """A gym session of one timed machine entry holding `gym_set` (#630)."""
    opened = await _session(
        factory, user, date(2026, 11, 24), datetime(2026, 11, 24, 17, 40, tzinfo=UTC),
        {name: []},
    )  # fmt: skip
    async with factory() as db:
        entry = (
            await db.execute(
                select(GymExerciseEntryOrm).where(
                    GymExerciseEntryOrm.session_id == opened,
                    GymExerciseEntryOrm.user_id == user.id,
                )
            )
        ).scalar_one()
        entry.measure = "time"
        gym_set.user_id, gym_set.entry_id, gym_set.set_no = user.id, entry.id, 1
        db.add(gym_set)
        await db.commit()
    return opened


async def test_history_shows_a_sets_incline(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    """A treadmill set with incline 5 reads "incline 5 %" on the History list and in the
    session (PRD 0013 B44, ticket #630)."""
    user = await _user(db_session_factory)
    opened = await _machine_session(
        db_session_factory, user, "treadmill",
        GymSetOrm(duration_s=1200, incline_pct=Decimal("5.0")),
    )  # fmt: skip
    client = _client(db_session_factory, user)

    listed = client.get("/history").text
    session = client.get(f"/history/{opened}").text

    assert " · incline 5 %" in listed
    assert " · incline 5 %" in session


async def test_history_shows_watts_and_level_in_the_mock_order(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    """A bike set reads "150 W · level 6" as Gym Measures v2 draws it, and a setting not given
    (incline) isn't shown."""
    user = await _user(db_session_factory)
    opened = await _machine_session(
        db_session_factory, user, "bike", GymSetOrm(duration_s=1800, watts=150, machine_level=6)
    )
    client = _client(db_session_factory, user)

    session = client.get(f"/history/{opened}").text

    assert " · 150 W · level 6" in session
    assert "incline" not in session
