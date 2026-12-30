"""The `climbing` and `cycling` seed scenarios on PostgreSQL (ADR-0013, #883): seeded through
`make seed`'s own `main`, then read on the real app's pages. In the `seed_users` group, as every
test creates the same seed users."""

import json
import re
from collections.abc import Callable
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer import main as app_main
from ai_trainer.adapters.orm import (
    AthleteVenueOrm,
    ChatMessageOrm,
    ClarificationOrm,
    ConversationOrm,
    CyclingRideOrm,
    GymExerciseEntryOrm,
    SessionDraftOrm,
    TrainingSessionOrm,
)
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.domain.sports.climbing.payload import ClimbingPayload
from ai_trainer.domain.users import User
from ai_trainer.settings import Settings
from scripts.seed import __main__ as cli
from tests.chat_support import FROZEN_NOW, FixedClock

type Factory = Callable[[], AsyncSession]

_CSRF = re.compile(r'"X-CSRF-Token": "([^"]+)"')
_EVERYTHING = ("gym", "climbing", "cycling", "chats", "draft", "draft-question")


@pytest.fixture(autouse=True)
def command(monkeypatch: pytest.MonkeyPatch, db_session_factory: Factory) -> None:
    """`main` past its guard, and the real app, both inside the test's transaction and on one
    fixed clock."""
    monkeypatch.setattr(cli, "local_checkout", lambda _: True)
    monkeypatch.setattr(cli, "build_session_factory", lambda _: db_session_factory)
    monkeypatch.setattr(cli, "UtcClock", FixedClock)
    monkeypatch.setattr(app_main, "build_session_factory", lambda _: db_session_factory)
    monkeypatch.setattr(app_main, "UtcClock", FixedClock)


class App:
    """The real app signed in as the seeded athlete. No model is reachable: `ALLOW_MODEL_REQUESTS`
    is off for the whole suite."""

    def __init__(self, cookie_file: Path) -> None:
        cookie = json.loads(cookie_file.read_text())
        self.client = TestClient(app_main.create_app(Settings()))
        self.client.cookies.set(cookie["name"], cookie["value"])

    def page(self, path: str = "/") -> str:
        response = self.client.get(path)
        assert response.status_code == 200
        return response.text

    def post(self, path: str, data: dict[str, str] | None = None) -> str:
        token = _CSRF.search(self.page())
        assert token is not None
        response = self.client.post(
            path, data=data or {}, headers={"HX-Request": "true", "X-CSRF-Token": token[1]}
        )
        assert response.status_code == 200
        return response.text


async def seeded(factory: Factory, tmp_path: Path, *names: str) -> tuple[User, App]:
    cookie = tmp_path / "cookie.json"
    assert await cli.main([*names, "--cookie", str(cookie)]) == 0
    user = await SqlAlchemyUsersRepository(factory).get_by_sub("seed-athlete")
    assert user is not None
    return user, App(cookie)


async def rows_of(factory: Factory, orm: Any, user_id: UUID, *order: Any) -> list[Any]:
    async with factory() as db:
        found = await db.scalars(select(orm).where(orm.user_id == user_id).order_by(*order))
        return list(found.all())


def _confirmed_rows(app: App, conversations: list[ConversationOrm]) -> list[str]:
    """The text of the confirmed row each conversation's page shows, one per conversation."""
    listed = app.page()
    found = []
    for conversation in conversations:
        assert f'data-conversation-row="{conversation.id}"' in listed
        page = app.page(f"/c/{conversation.id}")
        assert page.count("data-confirmed-draft=") == 1
        (row,) = re.findall(r"Logged\s+(.*?)\s+to\s", page, re.DOTALL)
        found.append(" ".join(row.split()))
    return found


async def test_climbing_saves_font_and_french_grades_and_chat_shows_them(
    db_session_factory: Factory, tmp_path: Path
) -> None:
    user, app = await seeded(db_session_factory, tmp_path, "climbing")

    sessions = await rows_of(db_session_factory, TrainingSessionOrm, user.id)
    assert sessions
    assert {s.sport_id for s in sessions} == {"climbing"}
    climbs = [a for s in sessions for a in ClimbingPayload.model_validate(s.payload).climbs]
    scales = {(a.kind == "boulder", a.grade.scale) for a in climbs if a.grade is not None}
    assert scales == {(True, "font"), (False, "french"), (True, "gym"), (True, None)}
    ages = {FROZEN_NOW.date() - s.occurred_on for s in sessions}
    assert all(timedelta(days=1) <= age <= timedelta(days=12) for age in ages)

    drafts = await rows_of(db_session_factory, SessionDraftOrm, user.id)
    pending = {draft.conversation_id for draft in drafts if draft.status == "pending"}
    conversations = [
        conversation
        for conversation in await rows_of(db_session_factory, ConversationOrm, user.id)
        if conversation.id not in pending
    ]
    assert len(conversations) == len(sessions)
    rows = _confirmed_rows(app, conversations)
    assert any("6a+" in row for row in rows)
    assert any("climbs" in row for row in rows)


async def test_climbing_seeds_board_climbs(db_session_factory: Factory, tmp_path: Path) -> None:
    """One on a MoonBoard at 40°, and one of a bare grade with no angle (#982)."""
    user, app = await seeded(db_session_factory, tmp_path, "climbing")

    sessions = await rows_of(db_session_factory, TrainingSessionOrm, user.id)
    on_boards = [
        (climb.board, climb.angle, climb.grade.original, climb.grade.scale)
        for session in sessions
        for climb in ClimbingPayload.model_validate(session.payload).climbs
        if climb.board is not None and climb.grade is not None
    ]
    assert on_boards == [("MoonBoard", 40, "6B+", "font"), ("Kilter", None, "6", None)]
    assert "MoonBoard 40°" in app.page("/history")


async def test_climbing_seeds_drills(db_session_factory: Factory, tmp_path: Path) -> None:
    """A visit of only drills, and a drill after climbs (B56, #983)."""
    user, app = await seeded(db_session_factory, tmp_path, "climbing")

    sessions = await rows_of(db_session_factory, TrainingSessionOrm, user.id)
    drills = {
        frozenset(entry["name"] for entry in entries if entry["type"] == "drill"): len(entries)
        for entries in (session.payload["activities"] for session in sessions)
        if any(entry["type"] == "drill" for entry in entries)
    }
    assert drills == {frozenset({"Hangboard", "Campus board"}): 2, frozenset({"Hangboard"}): 3}
    assert "6 sets · 7 s on · 3 min rest · 15 mm edge · +5 kg" in app.page("/history")


async def test_climbing_saves_two_gyms_that_settings_lists(
    db_session_factory: Factory, tmp_path: Path
) -> None:
    _, app = await seeded(db_session_factory, tmp_path, "climbing")

    listed = " ".join(re.sub(r"<[^>]+>", " ", app.page("/settings")).split())
    assert "Murall Boulder: 1\u20139 · Lead: French" in listed
    assert "Avatar Boulder: Yellow → " in listed


async def test_climbing_leaves_a_draft_whose_gym_is_still_to_pick(
    db_session_factory: Factory, tmp_path: Path
) -> None:
    user, app = await seeded(db_session_factory, tmp_path, "climbing")

    drafts = await rows_of(db_session_factory, SessionDraftOrm, user.id)
    (pending,) = [draft for draft in drafts if draft.status == "pending"]
    page = app.page(f"/c/{pending.conversation_id}")
    assert "No gym set" in page
    assert page.count("data-gym-option=") == 3


async def test_cycling_saves_distance_elevation_zones_and_chat_shows_them(
    db_session_factory: Factory, tmp_path: Path
) -> None:
    user, app = await seeded(db_session_factory, tmp_path, "cycling")

    sessions = await rows_of(db_session_factory, TrainingSessionOrm, user.id)
    rides = await rows_of(db_session_factory, CyclingRideOrm, user.id)
    assert len(sessions) >= 3
    assert {ride.training_session_id for ride in rides} == {s.id for s in sessions}
    typed = [ride for ride in rides if ride.external_provider is None]
    assert len(typed) >= 3
    for ride in typed:
        assert ride.distance_km > Decimal(0)
        assert ride.elevation_m > 0
        assert ride.zones
    ages = {FROZEN_NOW.date() - s.occurred_on for s in sessions}
    assert all(timedelta(days=1) <= age <= timedelta(days=12) for age in ages)

    conversations = await rows_of(db_session_factory, ConversationOrm, user.id)
    assert len(conversations) == len(sessions)
    assert all("km ride" in row or "rides" in row for row in _confirmed_rows(app, conversations))


async def test_cycling_seeds_an_imported_ride_that_history_shows(
    db_session_factory: Factory, tmp_path: Path
) -> None:
    user, app = await seeded(db_session_factory, tmp_path, "cycling")

    rides = await rows_of(db_session_factory, CyclingRideOrm, user.id)
    (imported,) = [ride for ride in rides if ride.external_provider == "intervals_icu"]
    assert None not in (imported.avg_watts, imported.avg_hr, imported.training_load)
    listed = app.page("/history")
    sessions = await rows_of(db_session_factory, TrainingSessionOrm, user.id)
    assert all(f'href="/history/{session.id}"' in listed for session in sessions)
    opened = app.page(f"/history/{imported.training_session_id}")
    assert "Imported from Intervals.icu" in opened
    assert f"{imported.avg_watts} W" in opened


async def _snapshot(factory: Factory, user_id: UUID) -> list[list[tuple[object, ...]]]:
    """Everything a run saved, without the IDs a rebuild renews."""

    async def of(orm: Any, *fields: str) -> list[tuple[object, ...]]:
        found = [
            tuple(getattr(row, field) for field in fields)
            for row in await rows_of(factory, orm, user_id)
        ]
        return sorted(found, key=repr)

    return [
        await of(ConversationOrm, "title", "created_at", "last_message_at"),
        await of(ChatMessageOrm, "role", "text", "created_at", "template_id", "sports"),
        await of(SessionDraftOrm, "sport_id", "draft", "status", "created_at"),
        await of(TrainingSessionOrm, "sport_id", "occurred_on", "payload"),
        await of(CyclingRideOrm, "position", "distance_km", "avg_watts", "training_load"),
        await of(GymExerciseEntryOrm, "position", "name_as_typed"),
        await of(ClarificationOrm, "purpose", "status"),
        await of(AthleteVenueOrm, "name", "disciplines", "boulder_grading", "route_grading"),
    ]


async def test_each_scenario_repeats_identically_and_all_combine_with_gym(
    db_session_factory: Factory, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    user, _ = await seeded(db_session_factory, tmp_path, *_EVERYTHING)
    first = await _snapshot(db_session_factory, user.id)
    first_output = capsys.readouterr().out
    again, _ = await seeded(db_session_factory, tmp_path, *_EVERYTHING)

    assert await _snapshot(db_session_factory, again.id) == first
    assert capsys.readouterr().out == first_output
    sports = {row[0] for row in first[3]}
    assert sports == {"gym", "climbing", "cycling"}
    # 8 gym, 7 climbing, 5 cycling and the session the draft-question asks about.
    assert "21 sessions, 3 sports, 3 goals, 3 drafts, 3 chats" in first_output
    assert "http://testserver/  http://testserver/history" in first_output
