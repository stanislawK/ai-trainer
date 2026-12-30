"""Integration tests for climbing sessions in History on PostgreSQL (PRD 0015 B4, F3,
ADR-0021, ADR-0027, ADR-0030, ticket #977)."""

import logging
import re
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import JsonValue
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.climbing_session_reader import SqlAlchemyClimbingSessionReader
from ai_trainer.adapters.cycling_session_reader import SqlAlchemyRideSessionReader
from ai_trainer.adapters.gym_session_reader import SqlAlchemyGymSessionReader
from ai_trainer.adapters.orm import TrainingSessionOrm, TrainingSessionSourceOrm
from ai_trainer.adapters.training_session_editor import (
    SqlAlchemySessionDeleter,
    SqlAlchemySessionEditor,
)
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.adapters.venue_repository import SqlAlchemyVenueRepository
from ai_trainer.application.session_history import (
    ClimbingSessionEdit,
    GymSessionDelete,
    GymSessionEdit,
    GymSessionHistory,
    RideSessionEdit,
    SessionEdit,
    SessionHistory,
)
from ai_trainer.domain.sports.climbing.payload import (
    CLIMBING_PAYLOAD_VERSION,
    CLIMBING_SPORT_ID,
)
from ai_trainer.domain.sports.registry import default_sport_registry
from ai_trainer.domain.training import SessionDraft
from ai_trainer.domain.users import NewUser, User, UserStatus
from ai_trainer.domain.venues import (
    Discipline,
    NumbersGrading,
    StandardGrading,
    Venue,
    VenueDetails,
)
from ai_trainer.web.history import build_history_router
from ai_trainer.web.templating import build_templates
from tests.activity_support import STORES
from tests.chat_support import FixedClock, sign_in_as
from tests.integration.test_session_draft_gym import _Climber


async def _user(factory: Callable[[], AsyncSession]) -> User:
    sub = f"climb-history-{uuid4()}"
    return await SqlAlchemyUsersRepository(factory).create(
        NewUser(
            sub=sub, email=f"{sub}@example.com", name=None, locale="en", status=UserStatus.ACTIVE
        )
    )


async def _venue(factory: Callable[[], AsyncSession], user: User, name: str = "Murall") -> Venue:
    return await SqlAlchemyVenueRepository(factory).add(
        user.id,
        VenueDetails(
            name=name,
            disciplines=(Discipline.BOULDER, Discipline.LEAD),
            boulder_grading=NumbersGrading(min=1, max=9),
            route_grading=StandardGrading(scale="french"),
        ),
        when=datetime(2026, 12, 1, 10, 0, tzinfo=UTC),
    )


async def _climbing_session(
    factory: Callable[[], AsyncSession],
    user: User,
    day: date,
    logged_at: datetime,
    payload: dict[str, object],
    *,
    venue_id: UUID | None = None,
    version: int = CLIMBING_PAYLOAD_VERSION,
    duration_min: int | None = None,
    rpe: int | None = None,
) -> UUID:
    session_id = uuid4()
    async with factory() as db:
        db.add(
            TrainingSessionOrm(
                id=session_id,
                user_id=user.id,
                sport_id=CLIMBING_SPORT_ID,
                occurred_on=day,
                timezone="Europe/Warsaw",
                athlete_venue_id=venue_id,
                payload=payload,
                payload_version=version,
                duration_min=duration_min,
                rpe=rpe,
                created_at=logged_at,
                updated_at=logged_at,
            )
        )
        await db.flush()
        db.add(
            TrainingSessionSourceOrm(
                id=uuid4(),
                user_id=user.id,
                session_id=session_id,
                raw_text="climbing log",
                source="chat",
                logged_at=logged_at,
            )
        )
        await db.commit()
    return session_id


def _client(factory: Callable[[], AsyncSession], user: User) -> TestClient:
    app = FastAPI()
    templates = build_templates()
    gym = SqlAlchemyGymSessionReader(factory)
    rides = SqlAlchemyRideSessionReader(factory)
    climbing = SqlAlchemyClimbingSessionReader(factory)
    editor = SqlAlchemySessionEditor(factory, stores=STORES, clock=FixedClock())
    app.include_router(
        build_history_router(
            templates,
            sports=default_sport_registry(),
            history=SessionHistory(GymSessionHistory(gym), rides, climbing),
            editing=SessionEdit(
                GymSessionEdit(gym, editor),
                RideSessionEdit(rides, editor),
                ClimbingSessionEdit(climbing, editor),
            ),
            deleting=GymSessionDelete(SqlAlchemySessionDeleter(factory, clock=FixedClock())),
        )
    )
    sign_in_as(app, user.model_copy(update={"timezone": "Europe/Warsaw"}))
    return TestClient(app)


async def test_lists_pre_gym_and_gym_graded_climbs_with_grades_as_typed(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    user = await _user(db_session_factory)
    murall = await _venue(db_session_factory, user, "Murall")
    pre_gym_id = await _climbing_session(
        db_session_factory,
        user,
        date(2026, 12, 20),
        datetime(2026, 12, 20, 10, 20, tzinfo=UTC),
        {
            "sport": "climbing",
            "activities": [
                {
                    "kind": "lead",
                    "count": 1,
                    "grade": {"original": "7a", "scale": "french"},
                    "style": "redpoint",
                    "attempts": 2,
                    "route": {"name": "Hades"},
                },
                {
                    "kind": "boulder",
                    "count": 2,
                    "grade": {"original": "6A", "scale": "font"},
                },
            ],
        },
        duration_min=140,
    )
    gym_id = await _climbing_session(
        db_session_factory,
        user,
        date(2026, 12, 25),
        datetime(2026, 12, 25, 17, 10, tzinfo=UTC),
        {
            "sport": "climbing",
            "activities": [
                {
                    "kind": "boulder",
                    "count": 2,
                    "grade": {"original": "6", "scale": "gym"},
                    "style": "flash",
                },
                {
                    "kind": "boulder",
                    "count": 1,
                    "grade": None,
                },
            ],
        },
        venue_id=murall.id,
        duration_min=95,
        rpe=7,
    )
    client = _client(db_session_factory, user)

    listing = client.get("/history", headers={"HX-Request": "true"})
    assert listing.status_code == 200
    assert "Climbing · Murall" in listing.text
    assert "2 \u00d7 6" in listing.text
    assert "1 \u00d7 Boulder" in listing.text
    assert "1 \u00d7 7a" in listing.text
    assert "2 \u00d7 6A" in listing.text

    opened_gym = client.get(f"/history/{gym_id}", headers={"HX-Request": "true"})
    assert opened_gym.status_code == 200
    assert "Climbing · Murall" in opened_gym.text
    assert "6 (Murall)" in opened_gym.text
    assert "95 min" in opened_gym.text
    assert "RPE 7" in opened_gym.text
    assert "Flash" in opened_gym.text
    assert f'hx-get="/history/{gym_id}/edit"' in opened_gym.text

    opened_pre = client.get(f"/history/{pre_gym_id}")
    assert opened_pre.status_code == 200
    assert "7a" in opened_pre.text
    assert "Hades" in opened_pre.text
    assert "2 tries" in opened_pre.text
    assert "Murall" not in opened_pre.text.split('id="history-session"')[1]


# AC 6 (#982)
async def test_board_climbs_show_in_the_list_and_the_session(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    user = await _user(db_session_factory)
    murall = await _venue(db_session_factory, user)
    six = {"original": "6", "scale": None}
    session_id = await _climbing_session(
        db_session_factory,
        user,
        date(2026, 12, 23),
        datetime(2026, 12, 23, 18, 0, tzinfo=UTC),
        {
            "sport": "climbing",
            "activities": [
                {
                    "kind": "boulder",
                    "count": 3,
                    "grade": six,
                    "style": "attempt",
                    "board": "MoonBoard",
                    "angle": 40,
                },
                {"kind": "boulder", "count": 2, "grade": six, "board": "Kilter"},
                {"kind": "boulder", "count": 4, "grade": None, "board": "Tension", "angle": 30},
                {"kind": "lead", "count": 1, "grade": None, "angle": 15},
            ],
        },
        venue_id=murall.id,
    )
    client = _client(db_session_factory, user)

    listing = _rows(client.get("/history", headers={"HX-Request": "true"}).text)
    opened = _rows(client.get(f"/history/{session_id}", headers={"HX-Request": "true"}).text)

    for row in (
        "3 \u00d7 6 · MoonBoard 40° · Boulder",
        "2 \u00d7 6 · Kilter · Boulder",
        "4 \u00d7 Boulder · Tension 30°",
        "1 \u00d7 Lead · 15°",
    ):
        assert row in listing
    for row in (
        "3 \u00d7 6 MoonBoard · 40° · Boulder · Attempt",
        "2 \u00d7 6 Kilter · Boulder",
        "4 \u00d7 Boulder Tension · 30° · Boulder",
        "1 \u00d7 Lead 15° · Lead",
    ):
        assert row in opened


_HANGBOARD: dict[str, JsonValue] = {
    "type": "drill",
    "name": "Hangboard",
    "sets": 5,
    "work_s": 10,
    "edge_mm": 20,
}


# AC 6 (#983)
async def test_a_drill_shows_on_the_history_card_and_session(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    user = await _user(db_session_factory)
    climb = {"kind": "boulder", "count": 1, "grade": {"original": "6B", "scale": "font"}}
    at = datetime(2026, 12, 23, 18, 0, tzinfo=UTC)
    mixed, drills = [
        await _climbing_session(
            db_session_factory,
            user,
            day,
            at,
            {"sport": "climbing", "activities": activities},
        )
        for day, activities in (
            (date(2026, 12, 23), [{**_HANGBOARD, "rest_s": 180}, climb]),
            (date(2026, 12, 21), [{"type": "drill", "name": "Campus board"}, _HANGBOARD]),
        )
    ]
    client = _client(db_session_factory, user)

    listing = _rows(client.get("/history", headers={"HX-Request": "true"}).text)
    with_climb = client.get(f"/history/{mixed}", headers={"HX-Request": "true"}).text
    alone = client.get(f"/history/{drills}", headers={"HX-Request": "true"}).text

    line = "Hangboard · 5 sets · 10 s on · 3 min rest · 20 mm edge"
    assert f"1 \u00d7 6B · Boulder {line}" in listing
    assert "Campus board Hangboard · 5 sets · 10 s on · 20 mm edge" in listing
    opened = _rows(with_climb.split('id="history-session"')[1])
    assert "1 \u00d7 6B Boulder Drills Hangboard 5 sets · 10 s on · 3 min rest" in opened
    assert f"/history/{mixed}/edit" in with_climb
    # A drill-only session has no climbs to list, and Edit opens its drill form (#985).
    assert 'aria-label="Drills"' in alone
    assert 'aria-label="Climbs"' not in alone
    assert f"/history/{drills}/edit" in alone
    assert "Delete" in alone
    assert client.get(f"/history/{drills}/edit").status_code == 200


# AC 2 (#983)
async def test_undo_of_an_added_drill_restores_the_session(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    ada = await _Climber.create(db_session_factory, f"drill-undo-{uuid4()}")
    session_id = await ada.session()
    before = await _payload_of(db_session_factory, session_id)
    drill = await ada.draft(
        extends=session_id,
        draft=SessionDraft(
            occurred_on=date(2026, 10, 2),
            date_source="assumed_today",
            timezone="Europe/Warsaw",
            payload={"sport": "climbing", "activities": [_HANGBOARD]},
        ),
    )

    added, joined = await ada.confirm(drill)
    both = await _payload_of(db_session_factory, session_id)
    await ada.drafts.undo(ada.user_id, added.id, undone_at=added.created_at + timedelta(minutes=1))

    assert joined == session_id
    assert [entry.get("type") for entry in both["activities"]] == ["climb", "climb", "drill"]
    assert await _payload_of(db_session_factory, session_id) == before


async def _payload_of(factory: Callable[[], AsyncSession], session_id: UUID) -> Any:
    async with factory() as db:
        return await db.scalar(
            select(TrainingSessionOrm.payload).where(TrainingSessionOrm.id == session_id)
        )


def _rows(markup: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", markup).split())


async def test_session_with_removed_gym_shows_grades_with_no_gym_name(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    user = await _user(db_session_factory)
    murall = await _venue(db_session_factory, user, "Murall")
    session_id = await _climbing_session(
        db_session_factory,
        user,
        date(2026, 12, 22),
        datetime(2026, 12, 22, 18, 0, tzinfo=UTC),
        {
            "sport": "climbing",
            "activities": [
                {
                    "kind": "boulder",
                    "count": 2,
                    "grade": {"original": "6", "scale": "gym"},
                }
            ],
        },
        venue_id=murall.id,
    )
    await SqlAlchemyVenueRepository(db_session_factory).remove(user.id, murall.id)
    client = _client(db_session_factory, user)

    opened = client.get(f"/history/{session_id}", headers={"HX-Request": "true"})
    assert opened.status_code == 200
    assert "2 \u00d7 6" in opened.text
    assert "Murall" not in opened.text
    assert "6 (" not in opened.text


async def test_delete_removes_climbing_session(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    user = await _user(db_session_factory)
    session_id = await _climbing_session(
        db_session_factory,
        user,
        date(2026, 12, 21),
        datetime(2026, 12, 21, 16, 0, tzinfo=UTC),
        {
            "sport": "climbing",
            "activities": [
                {"kind": "boulder", "count": 1, "grade": {"original": "6B", "scale": "font"}}
            ],
        },
    )
    client = _client(db_session_factory, user)

    deleted = client.delete(
        f"/history/{session_id}",
        headers={"HX-Request": "true"},
    )
    assert deleted.status_code == 200
    assert "1 \u00d7 6B" not in deleted.text

    async with db_session_factory() as db:
        row = await db.scalar(select(TrainingSessionOrm).where(TrainingSessionOrm.id == session_id))
    assert row is None


async def test_other_users_climbing_session_is_404(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    owner = await _user(db_session_factory)
    other = await _user(db_session_factory)
    session_id = await _climbing_session(
        db_session_factory,
        owner,
        date(2026, 12, 21),
        datetime(2026, 12, 21, 16, 0, tzinfo=UTC),
        {
            "sport": "climbing",
            "activities": [
                {"kind": "boulder", "count": 1, "grade": {"original": "6B", "scale": "font"}}
            ],
        },
    )
    client = _client(db_session_factory, other)

    listing = client.get("/history")
    assert listing.status_code == 200
    assert "6B" not in listing.text
    assert client.get(f"/history/{session_id}").status_code == 404

    reader = SqlAlchemyClimbingSessionReader(db_session_factory)
    assert await reader.get_session(owner.id, session_id) is not None
    assert await reader.get_session(other.id, session_id) is None


async def test_unreadable_climbing_payload_shows_designed_state_not_error(
    db_session_factory: Callable[[], AsyncSession],
    caplog: pytest.LogCaptureFixture,
) -> None:
    user = await _user(db_session_factory)
    secret_grade = "SECRET-ATHLETE-TEXT"
    session_id = await _climbing_session(
        db_session_factory,
        user,
        date(2026, 12, 19),
        datetime(2026, 12, 19, 14, 20, tzinfo=UTC),
        {"sport": "climbing", "activities": [{"bad": secret_grade}]},
    )
    client = _client(db_session_factory, user)

    with caplog.at_level(logging.WARNING):
        listing = client.get("/history", headers={"HX-Request": "true"})
        opened = client.get(f"/history/{session_id}", headers={"HX-Request": "true"})

    assert listing.status_code == 200
    assert "Details can&#39;t be read" in listing.text or "Details can't be read" in listing.text
    assert opened.status_code == 200
    assert (
        "This session can&#39;t be read." in opened.text
        or "This session can't be read." in opened.text
    )
    assert "You can still delete it from History." in opened.text
    assert f"/history/{session_id}/edit" not in opened.text
    assert secret_grade not in caplog.text
