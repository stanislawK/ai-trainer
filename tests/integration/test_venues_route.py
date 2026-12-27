"""My gyms in Settings on the real app and PostgreSQL (PRD 0015 B27, F18, ADR-0027, #967): an
athlete adds, edits and removes their own gyms, a refused form marks its field and writes nothing,
and another athlete's gym is a 404."""

import re
from collections.abc import Callable, Mapping, Sequence
from datetime import timedelta
from html import unescape
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer import main as app_main
from ai_trainer.adapters.onboarding_repository import SqlAlchemyOnboardingRepository
from ai_trainer.adapters.sessions_repository import SqlAlchemySessionsRepository
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.domain.athlete_profile import AthleteProfile
from ai_trainer.domain.sessions import NewSession
from ai_trainer.domain.sport_profile import SportProfile
from ai_trainer.domain.users import NewUser, UserStatus
from ai_trainer.settings import Settings
from ai_trainer.web.auth import SESSION_COOKIE_NAME
from tests.chat_support import FROZEN_NOW, FixedClock

type Factory = Callable[[], AsyncSession]
type Form = Mapping[str, str | Sequence[str]]

_CSRF = re.compile(r'"X-CSRF-Token": "([^"]+)"')
_SECTION = 'id="my-gyms"'
MURALL: Form = {
    "name": "Murall",
    "disciplines": ["boulder", "lead"],
    "boulder_type": "numbers",
    "boulder_min": "1",
    "boulder_max": "9",
    "route_type": "french",
}
AVATAR: Form = {
    "name": "Avatar",
    "disciplines": ["boulder"],
    "boulder_type": "colours",
    "boulder_colours": "Yellow, Green , Blue",
}


@pytest.fixture(autouse=True)
def app_on_the_test_transaction(
    monkeypatch: pytest.MonkeyPatch, db_session_factory: Factory
) -> None:
    monkeypatch.setattr(app_main, "build_session_factory", lambda _: db_session_factory)
    monkeypatch.setattr(app_main, "UtcClock", FixedClock)


class Athlete:
    def __init__(self, factory: Factory, user_id: UUID, session_id: UUID) -> None:
        self.user_id = user_id
        self._factory = factory
        self.client = TestClient(app_main.create_app(Settings()))
        self.client.cookies.set(SESSION_COOKIE_NAME, str(session_id))

    def page(self) -> str:
        response = self.client.get("/settings")
        assert response.status_code == 200
        return response.text

    def send(self, method: str, path: str, form: Form | None = None) -> Any:
        token = _CSRF.search(self.page())
        assert token is not None
        return self.client.request(
            method,
            path,
            data=dict(form or {}),
            headers={"HX-Request": "true", "X-CSRF-Token": token[1]},
        )

    async def rows(self) -> list[dict[str, Any]]:
        async with self._factory() as db:
            found = await db.execute(
                text(
                    "SELECT id, name, disciplines, boulder_grading, route_grading"
                    " FROM athlete_venues WHERE user_id = :id ORDER BY name"
                ),
                {"id": self.user_id},
            )
            return [dict(row) for row in found.mappings()]

    async def add(self, form: Form) -> UUID:
        response = self.send("POST", "/settings/gyms", form)
        assert response.status_code == 200
        [gym] = [row["id"] for row in await self.rows() if row["name"] == form["name"]]
        return UUID(str(gym))


async def _athlete(factory: Factory, sub: str, *sports: str) -> Athlete:
    user = await SqlAlchemyUsersRepository(factory).create(
        NewUser(
            sub=sub, email=f"{sub}@example.com", name=None, locale="en", status=UserStatus.ACTIVE
        )
    )
    await SqlAlchemyOnboardingRepository(factory).confirm(
        user.id,
        profile=AthleteProfile(),
        sport_ids=list(sports),
        sport_profiles={sport: SportProfile() for sport in sports},
        goals=(),
        timezone="Europe/Warsaw",
        when=FROZEN_NOW,
    )
    session = await SqlAlchemySessionsRepository(factory).create(
        NewSession(user_id=user.id, expires_at=FROZEN_NOW + timedelta(days=1))
    )
    return Athlete(factory, user.id, session.id)


@pytest.fixture
async def ada(db_session_factory: Factory) -> Athlete:
    return await _athlete(db_session_factory, "gyms-ada", "climbing")


@pytest.fixture
async def ben(db_session_factory: Factory) -> Athlete:
    return await _athlete(db_session_factory, "gyms-ben", "climbing")


def _words(html: str) -> str:
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", html)).split())


def _marked(html: str) -> set[str]:
    """The names of the fields flagged as wrong."""
    tags = re.findall(r"<(?:input|select|fieldset)[^>]*>", html)
    names = [re.search(r'name="([^"]+)"', tag) for tag in tags if 'aria-invalid="true"' in tag]
    return {name[1] for name in names if name}


async def test_added_gym_is_listed_after_a_reload(ada: Athlete) -> None:
    response = ada.send("POST", "/settings/gyms", MURALL)

    assert response.status_code == 200
    for shown in (response.text, ada.page()):
        assert "Murall" in _words(shown)
        assert "Boulder: 1\u20139 · Lead: French" in _words(shown)
    [row] = await ada.rows()
    assert row["disciplines"] == ["boulder", "lead"]
    assert (row["boulder_grading"]["min"], row["boulder_grading"]["max"]) == (1, 9)
    assert row["route_grading"] == {"type": "standard", "scale": "french"}


async def test_a_gym_is_saved_by_name_alone(ada: Athlete) -> None:
    response = ada.send("POST", "/settings/gyms", {"name": "  Skarpa   Wola "})

    assert response.status_code == 200
    assert "Skarpa Wola" in _words(ada.page())
    [row] = await ada.rows()
    assert (row["name"], row["disciplines"]) == ("Skarpa Wola", [])
    assert (row["boulder_grading"], row["route_grading"]) == (None, None)


async def test_colours_are_listed_in_the_athletes_order(ada: Athlete) -> None:
    await ada.add(AVATAR)

    assert "Boulder: Yellow → Green → Blue" in _words(ada.page())


async def test_an_unset_grading_is_said_so(ada: Athlete) -> None:
    await ada.add({**MURALL, "route_type": ""})
    await ada.add({"name": "Makak", "disciplines": ["top_rope", "lead"]})

    listed = _words(ada.page())
    assert "Murall Boulder: 1\u20139 · Lead: not set" in listed
    assert "Makak Lead, Top rope · Grading not set" in listed


async def test_grading_of_a_discipline_the_gym_lacks_is_not_kept(ada: Athlete) -> None:
    """Its fields are hidden, so neither a leftover value nor a mistake in it counts."""
    await ada.add({**MURALL, "disciplines": ["top_rope"], "boulder_max": "0"})

    [row] = await ada.rows()
    assert (row["boulder_grading"], row["route_grading"]["scale"]) == (None, "french")


INVALID = [
    pytest.param({"name": "aVATAR"}, {"name"}, "named “Avatar”", id="duplicate-in-another-case"),
    pytest.param({"name": ""}, {"name"}, "Enter a name", id="empty-name"),
    pytest.param({"name": "   "}, {"name"}, "Enter a name", id="blank-name"),
    pytest.param({"name": "x" * 81}, {"name"}, "80 characters", id="long-name"),
    pytest.param(
        {"boulder_min": "9", "boulder_max": "1"},
        {"boulder_min", "boulder_max"},
        "The starting grade (9) must be lower than the highest grade (1).",
        id="reversed-range",
    ),
    pytest.param(
        {"name": "avatar", "boulder_min": "9", "boulder_max": "1"},
        {"name", "boulder_min", "boulder_max"},
        "named “Avatar”",
        id="duplicate-and-reversed-range",
    ),
    pytest.param(
        {"boulder_min": "", "boulder_max": "nine"},
        {"boulder_min", "boulder_max"},
        "whole numbers from 0 to 100",
        id="not-numbers",
    ),
    pytest.param(
        {"boulder_type": "colours", "boulder_colours": "Red, red"},
        {"boulder_colours"},
        "2 to 30 different colours",
        id="repeated-colour",
    ),
    pytest.param({"route_type": "font"}, {"route_type"}, "from the list", id="unoffered-scale"),
    pytest.param({"boulder_type": "??"}, {"boulder_type"}, "from the list", id="unknown-type"),
    pytest.param(
        {"disciplines": ["boulder", "surfing"]},
        {"disciplines"},
        "from the list",
        id="unknown-discipline",
    ),
]


@pytest.mark.parametrize("editing", [False, True], ids=["add", "edit"])
@pytest.mark.parametrize(("change", "fields", "message"), INVALID)
async def test_invalid_gym_is_422_marks_the_field_and_writes_nothing(
    ada: Athlete, change: Form, fields: set[str], message: str, *, editing: bool
) -> None:
    await ada.add(AVATAR)
    path = "/settings/gyms"
    if editing:
        path = f"{path}/{await ada.add(MURALL)}"
    before = await ada.rows()

    response = ada.send("POST", path, {**MURALL, "name": "Makak", **change})

    assert response.status_code == 422
    assert _marked(response.text) == fields
    assert message in _words(response.text)
    assert await ada.rows() == before
    # What was typed is still there to fix.
    typed = change.get("name", "Makak")
    assert f'value="{typed}"' in response.text


async def test_an_edit_replaces_the_gym_and_keeps_its_mapping(
    ada: Athlete, db_session_factory: Factory
) -> None:
    gym = await ada.add(MURALL)
    async with db_session_factory() as db:
        await db.execute(
            text(
                "UPDATE athlete_venues SET boulder_grading = jsonb_set(boulder_grading,"
                ' \'{equivalents}\', \'{"6": {"original": "6B", "scale": "font"},'
                ' "9": {"original": "7C", "scale": "font"}}\') WHERE id = :id'
            ),
            {"id": gym},
        )
        await db.commit()

    response = ada.send(
        "POST", f"/settings/gyms/{gym}", {**MURALL, "name": "MURALL", "boulder_max": "8"}
    )

    assert response.status_code == 200
    [row] = await ada.rows()
    assert (row["id"], row["name"], row["boulder_grading"]["max"]) == (gym, "MURALL", 8)
    assert row["boulder_grading"]["equivalents"] == {"6": {"original": "6B", "scale": "font"}}


async def test_a_removed_gym_leaves_the_list(ada: Athlete) -> None:
    gym = await ada.add(MURALL)

    response = ada.send("DELETE", f"/settings/gyms/{gym}")

    assert response.status_code == 200
    assert await ada.rows() == []
    assert "No gyms yet" in _words(response.text)
    assert "Murall" not in _words(ada.page())


async def test_the_remove_dialog_opens_on_cancel(ada: Athlete) -> None:
    """`showModal()` focuses the first control, and a held Enter must not remove the gym."""
    await ada.add(MURALL)

    [dialog] = re.findall(r"<dialog id=\"gym-.*?</dialog>", ada.page(), re.DOTALL)

    assert "Cancel" in re.findall(r"<button.*?</button>", dialog, re.DOTALL)[0]


async def test_another_athletes_gym_is_404_and_unchanged(ada: Athlete, ben: Athlete) -> None:
    gym = await ada.add(MURALL)
    before = await ada.rows()

    edited = ben.send("POST", f"/settings/gyms/{gym}", {"name": "Mine now"})
    removed = ben.send("DELETE", f"/settings/gyms/{gym}")

    assert (edited.status_code, removed.status_code) == (404, 404)
    assert "Murall" not in edited.text + removed.text + ben.page()
    assert await ada.rows() == before
    assert await ben.rows() == []


async def test_a_gym_already_removed_answers_with_the_list_and_a_notice(ada: Athlete) -> None:
    await ada.add(AVATAR)

    response = ada.send("DELETE", f"/settings/gyms/{uuid4()}")

    assert response.status_code == 404
    assert _SECTION in response.text
    assert "That gym is no longer in your list." in _words(response.text)
    assert ada.send("DELETE", "/settings/gyms/not-an-id").status_code == 404


@pytest.mark.parametrize("method", ["POST", "DELETE"])
async def test_a_write_needs_a_session_and_a_csrf_token(ada: Athlete, method: str) -> None:
    gym = await ada.add(MURALL)
    before = await ada.rows()
    path = f"/settings/gyms/{gym}"

    assert ada.client.request(method, path).status_code == 403
    signed_out = TestClient(app_main.create_app(Settings()))
    assert signed_out.request(method, path).status_code in (401, 403)
    assert signed_out.get("/settings").status_code == 401
    assert await ada.rows() == before


async def test_only_a_climber_or_an_athlete_with_a_gym_sees_my_gyms(
    ada: Athlete, db_session_factory: Factory
) -> None:
    lifter = await _athlete(db_session_factory, "gyms-lifter", "gym")

    assert _SECTION in ada.page()
    assert _SECTION not in lifter.page()
    # They climbed once and saved a gym: it stays theirs to edit.
    await lifter.add({"name": "Makak"})
    assert _SECTION in lifter.page()
