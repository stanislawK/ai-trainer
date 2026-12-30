"""`GET` and `POST /history/{id}/edit` for a saved climbing session on PostgreSQL (PRD 0015 B4,
B28, F3, ADR-0022, ADR-0027, ticket #978): the athlete's edit changes each climb's count, grade,
style, board and angle (#982), a changed grade is read with the session's gym, and an
unchanged one keeps the scale it was saved with. A rejected value is marked, a stale form comes back
with the conflict banner, and neither, nor another athlete's edit, writes anything."""

import html
import re
from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.venue_repository import SqlAlchemyVenueRepository
from ai_trainer.domain.users import User
from ai_trainer.domain.venues import ColoursGrading, Discipline, Venue, VenueDetails
from tests.integration.test_climbing_history import _client, _climbing_session, _user, _venue

type Factory = Callable[[], AsyncSession]

_HTMX = {"HX-Request": "true"}
_AT = datetime(2026, 12, 25, 17, 10, tzinfo=UTC)
_CONFLICT = "This session was changed somewhere else."


def _climb(count: int, grade: str | None, scale: str | None, **more: Any) -> dict[str, Any]:
    stored = None if grade is None else {"original": grade, "scale": scale}
    return {"kind": "boulder", "count": count, "grade": stored, **more}


_SIXES = _climb(2, "6", "gym", style="flash")
_FIVE = _climb(1, "5", "gym", attempts=3, route={"name": "Blue arete"})


async def _save(
    factory: Factory, user: User, *climbs: dict[str, Any], venue: Venue | None = None, **more: Any
) -> UUID:
    return await _climbing_session(
        factory,
        user,
        date(2026, 12, 25),
        _AT,
        {"sport": "climbing", "activities": list(climbs)},
        venue_id=venue.id if venue else None,
        **more,
    )


async def _at_murall(factory: Factory) -> tuple[User, Venue, UUID]:
    user = await _user(factory)
    murall = await _venue(factory, user)
    return user, murall, await _save(factory, user, _SIXES, _FIVE, venue=murall)


async def _stored(factory: Factory, session_id: UUID) -> Any:
    async with factory() as db:
        found = await db.execute(
            text(
                "SELECT payload, payload_version, athlete_venue_id, updated_at"
                " FROM training_sessions WHERE id = :id"
            ),
            {"id": session_id},
        )
        return found.one()


def _form_markup(page: str) -> str:
    form = re.search(r'<form\s+id="history-edit".*?</form>', page, re.DOTALL)
    assert form is not None, "no edit form is open"
    return form[0]


def _fields(page: str) -> dict[str, str]:
    """The edit form's fields with the values it was rendered with, as a browser posts them."""
    form = _form_markup(page)
    inputs = re.findall(r'<input [^>]*?name="([^"]+)"[^>]*? value="([^"]*)"', form)
    selects = {
        name: "".join(re.findall(r'<option value="([^"]*)" selected>', options))
        for name, options in re.findall(r'<select name="([^"]+)".*?>(.*?)</select>', form, re.S)
    }
    return dict(inputs) | selects


def _form(client: TestClient, session_id: UUID) -> dict[str, str]:
    page = client.get(f"/history/{session_id}/edit")
    assert page.status_code == 200
    return _fields(page.text)


def _words(markup: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", markup)).split())


# --- AC 1: a changed grade is the session's gym's ----------------------------------------------


async def test_changed_grade_is_saved_as_the_sessions_gym_grade(
    db_session_factory: Factory,
) -> None:
    user, murall, session_id = await _at_murall(db_session_factory)
    other = await _venue(db_session_factory, user, "Avatar")
    client = _client(db_session_factory, user)
    form = _form(client, session_id)

    response = client.post(
        f"/history/{session_id}/edit",
        # A posted gym is ignored: the session keeps its own.
        data=form | {"activities.0.grade": "7", "athlete_venue_id": str(other.id)},
        headers=_HTMX,
    )

    assert response.status_code == 200
    assert response.headers["HX-Push-Url"] == f"/history/{session_id}"
    assert "2 \u00d7 7 (Murall)" in _words(response.text)
    assert "2 \u00d7 7" in _words(client.get("/history").text)
    stored = await _stored(db_session_factory, session_id)
    [changed, kept] = stored.payload["activities"]
    assert changed["grade"] == {"original": "7", "scale": "gym", "french": None, "ordinal": None}
    assert (changed["count"], changed["style"]) == (2, "flash")
    assert (kept["grade"]["original"], kept["attempts"]) == ("5", 3)
    assert kept["route"]["name"] == "Blue arete"
    assert stored.athlete_venue_id == murall.id


async def test_every_climb_of_a_long_session_is_saved(db_session_factory: Factory) -> None:
    """A payload has no maximum number of climbs, so the form's row limit never drops one."""
    user = await _user(db_session_factory)
    session_id = await _save(db_session_factory, user, *[_climb(1, "6A", "font")] * 60)
    client = _client(db_session_factory, user)
    typed = {"activities.50.count": "3", "activities.59.count": "4"}

    response = client.post(f"/history/{session_id}/edit", data=_form(client, session_id) | typed)

    assert response.status_code == 200
    climbs = (await _stored(db_session_factory, session_id)).payload["activities"]
    assert [climb["count"] for climb in climbs] == [1] * 50 + [3] + [1] * 8 + [4]


async def test_a_form_too_long_to_read_is_refused_and_unchanged(
    db_session_factory: Factory,
) -> None:
    user = await _user(db_session_factory)
    session_id = await _save(db_session_factory, user, *[_climb(1, "6A", "font")] * 334)
    before = await _stored(db_session_factory, session_id)
    client = _client(db_session_factory, user)
    typed = {"activities.0.count": "3"}

    response = client.post(f"/history/{session_id}/edit", data=_form(client, session_id) | typed)

    assert response.status_code == 400
    assert await _stored(db_session_factory, session_id) == before


# AC 3 (#983) / AC 1 (#985)
async def test_a_saved_climb_edit_keeps_the_drill(db_session_factory: Factory) -> None:
    user = await _user(db_session_factory)
    drill = {"type": "drill", "name": "Hangboard", "sets": 5, "work_s": 10}
    session_id = await _save(db_session_factory, user, drill, _climb(2, "6A", "font"))
    client = _client(db_session_factory, user)
    form = _form(client, session_id)
    assert {name.rpartition(".")[0] for name in form if name != "version"} == {
        "activities.0",
        "activities.1",
    }

    rejected = client.post(f"/history/{session_id}/edit", data=form | {"activities.1.count": "0"})
    assert 'aria-label="Boulder 1"' in rejected.text  # numbered among the climbs shown
    saved = client.post(f"/history/{session_id}/edit", data=form | {"activities.1.count": "3"})

    assert (rejected.status_code, saved.status_code) == (422, 200)
    assert "Enter a count of at least 1." in rejected.text
    [kept, climb] = (await _stored(db_session_factory, session_id)).payload["activities"]
    assert {name: kept[name] for name in drill} == drill
    assert (kept["rest_s"], climb["count"], climb["grade"]["original"]) == (None, 3, "6A")


# --- AC 2: an unchanged grade keeps its scale --------------------------------------------------


async def test_unchanged_grade_keeps_its_stored_scale(db_session_factory: Factory) -> None:
    """The gym grades by colour now, so its old "6" would no longer read as the gym's."""
    user, murall, session_id = await _at_murall(db_session_factory)
    await SqlAlchemyVenueRepository(db_session_factory).edit(
        user.id,
        murall.id,
        VenueDetails(
            name="Murall",
            disciplines=(Discipline.BOULDER,),
            boulder_grading=ColoursGrading(colours=("blue", "red")),
        ),
        when=_AT,
    )
    client = _client(db_session_factory, user)

    response = client.post(
        f"/history/{session_id}/edit",
        data=_form(client, session_id) | {"activities.0.count": "4", "activities.1.grade": "red"},
    )

    assert response.status_code == 200
    [counted, regraded] = (await _stored(db_session_factory, session_id)).payload["activities"]
    assert counted["count"] == 4
    assert (counted["grade"]["original"], counted["grade"]["scale"]) == ("6", "gym")
    assert (regraded["grade"]["original"], regraded["grade"]["scale"]) == ("red", "gym")


# --- AC 3: a rejected count --------------------------------------------------------------------


@pytest.mark.parametrize("typed", ["0", "", "two"], ids=["zero", "blank", "word"])
async def test_rejected_count_is_marked_and_nothing_saved(
    db_session_factory: Factory, typed: str
) -> None:
    user, _, session_id = await _at_murall(db_session_factory)
    before = await _stored(db_session_factory, session_id)
    client = _client(db_session_factory, user)
    form = _form(client, session_id) | {
        "activities.0.count": typed,
        "activities.0.grade": "7",
        "activities.1.style": "redpoint",
    }

    response = client.post(f"/history/{session_id}/edit", data=form, headers=_HTMX)

    assert response.status_code == 422
    assert _fields(response.text) == form
    marked = re.findall(r'<(?:input|select) [^>]*aria-invalid="true"[^>]*>', response.text)
    assert len(marked) == 1
    assert 'name="activities.0.count"' in marked[0]
    described = re.search(r'aria-describedby="([^"]+)"', marked[0])
    assert described is not None
    assert f'id="{described[1]}">Enter a count of at least 1.<' in response.text
    assert _CONFLICT not in response.text
    assert await _stored(db_session_factory, session_id) == before


# --- AC 4: changed since the form opened -------------------------------------------------------


async def test_stale_form_is_409_with_the_banner_and_unchanged(
    db_session_factory: Factory,
) -> None:
    user, _, session_id = await _at_murall(db_session_factory)
    client = _client(db_session_factory, user)
    form = _form(client, session_id)
    other_tab = client.post(f"/history/{session_id}/edit", data=form | {"activities.0.count": "3"})
    assert other_tab.status_code == 200
    before = await _stored(db_session_factory, session_id)
    typed = form | {"activities.0.grade": "8", "activities.1.count": "9"}

    response = client.post(f"/history/{session_id}/edit", data=typed, headers=_HTMX)

    assert response.status_code == 409
    markup = _form_markup(response.text)
    # What was typed stays, and so does the old version: saving again is refused too.
    assert _fields(response.text) == typed
    alert = re.search(r'<div role="alert".*?</a>', markup, re.DOTALL)
    assert alert is not None
    assert _CONFLICT in alert[0]
    assert "Reload session" in alert[0]
    assert f'hx-get="/history/{session_id}"' in alert[0]
    assert 'hx-status:409="swap:outerHTML"' in markup
    assert "HX-Push-Url" not in response.headers
    again = client.post(f"/history/{session_id}/edit", data=_fields(response.text))
    assert again.status_code == 409
    assert await _stored(db_session_factory, session_id) == before


async def test_form_without_a_version_stays_refused(db_session_factory: Factory) -> None:
    """Neither the 409 nor the 422 page hands a form without a version the current one."""
    user, _, session_id = await _at_murall(db_session_factory)
    before = await _stored(db_session_factory, session_id)
    client = _client(db_session_factory, user)
    form = _form(client, session_id)
    del form["version"]

    refused = client.post(f"/history/{session_id}/edit", data=form | {"activities.0.count": "3"})
    rejected = client.post(f"/history/{session_id}/edit", data=form | {"activities.0.count": "0"})

    assert (refused.status_code, rejected.status_code) == (409, 422)
    for page in (refused.text, rejected.text):
        assert _fields(page)["version"] == ""
    again = client.post(f"/history/{session_id}/edit", data=_fields(refused.text))
    assert again.status_code == 409
    assert await _stored(db_session_factory, session_id) == before


# --- AC 5: nobody else's session ---------------------------------------------------------------


async def test_another_athletes_climbing_edit_form_is_404(db_session_factory: Factory) -> None:
    _, _, theirs = await _at_murall(db_session_factory)
    stranger = await _user(db_session_factory)

    page = _client(db_session_factory, stranger).get(f"/history/{theirs}/edit")

    assert page.status_code == 404


async def test_another_athletes_climbing_session_is_404_and_unchanged(
    db_session_factory: Factory,
) -> None:
    owner, _, theirs = await _at_murall(db_session_factory)
    stranger = await _user(db_session_factory)
    before = await _stored(db_session_factory, theirs)
    form = _form(_client(db_session_factory, owner), theirs) | {"activities.0.count": "9"}

    response = _client(db_session_factory, stranger).post(f"/history/{theirs}/edit", data=form)

    assert response.status_code == 404
    assert await _stored(db_session_factory, theirs) == before


# --- AC 6: the form ----------------------------------------------------------------------------


async def test_edit_form_shows_the_mocks_fields_and_the_gym_as_text(
    db_session_factory: Factory,
) -> None:
    user, murall, session_id = await _at_murall(db_session_factory)

    page = _client(db_session_factory, user).get(f"/history/{session_id}/edit", headers=_HTMX)

    assert page.status_code == 200
    form = _form_markup(page.text)
    assert _fields(page.text) == {
        "version": _AT.isoformat(),
        "activities.0.count": "2",
        "activities.0.grade": "6",
        "activities.0.style": "flash",
        "activities.0.board": "",
        "activities.0.angle": "",
        "activities.1.count": "1",
        "activities.1.grade": "5",
        "activities.1.style": "",
        "activities.1.board": "",
        "activities.1.angle": "",
    }
    words = _words(form)
    assert words.startswith("Edit Fri 25 Dec Climbing · Murall")
    assert "Boulder · Blue arete" in words
    for label in ("Count", "Grade", "Style", "Board", r"Angle \(°\)"):
        assert len(re.findall(rf"<label[^>]*>\s*<span[^>]*>{label}</span>", form)) == 2
    assert str(murall.id) not in form
    assert 'role="alert"' not in form


async def test_edit_form_of_a_session_with_no_gym_names_none(db_session_factory: Factory) -> None:
    user = await _user(db_session_factory)
    session_id = await _save(db_session_factory, user, _climb(1, "6A", "font"))
    client = _client(db_session_factory, user)

    page = client.get(f"/history/{session_id}/edit")
    saved = client.post(
        f"/history/{session_id}/edit", data=_fields(page.text) | {"activities.0.grade": "7"}
    )

    assert "Climbing ·" not in _words(_form_markup(page.text))
    assert saved.status_code == 200
    [climb] = (await _stored(db_session_factory, session_id)).payload["activities"]
    assert (climb["grade"]["original"], climb["grade"]["scale"]) == ("7", None)


# --- Payloads of older releases, and ones that no longer read ----------------------------------


async def test_an_unreadable_climbing_session_offers_no_edit(db_session_factory: Factory) -> None:
    user = await _user(db_session_factory)
    broken = await _save(db_session_factory, user, {"bad": "row"})
    before = await _stored(db_session_factory, broken)
    client = _client(db_session_factory, user)

    opened = client.get(f"/history/{broken}").text
    edit = client.get(f"/history/{broken}/edit")
    saved = client.post(
        f"/history/{broken}/edit",
        data={"version": before.updated_at.isoformat(), "activities.0.count": "3"},
        headers=_HTMX,
    )

    assert f"/history/{broken}/edit" not in opened
    assert (edit.status_code, saved.status_code) == (404, 409)
    assert "This session can't be read." in html.unescape(saved.text)
    assert 'id="history-edit"' not in saved.text
    assert saved.headers["HX-Push-Url"] == f"/history/{broken}"
    assert await _stored(db_session_factory, broken) == before


# AC 5 (#982)
@pytest.mark.parametrize("version", [1, 2, 3])
async def test_an_older_session_opens_and_is_saved_as_version_4(
    db_session_factory: Factory, version: int
) -> None:
    """None of them has a `type`, and versions 1 and 2 had no board or angle: both open blank."""
    user = await _user(db_session_factory)
    murall = await _venue(db_session_factory, user)
    old = await _save(
        db_session_factory, user, _climb(1, "6A", "font"), venue=murall, version=version
    )
    client = _client(db_session_factory, user)
    form = _form(client, old)
    assert (form["activities.0.board"], form["activities.0.angle"]) == ("", "")

    response = client.post(f"/history/{old}/edit", data=form | {"activities.0.grade": "7"})

    assert response.status_code == 200
    stored = await _stored(db_session_factory, old)
    [climb] = stored.payload["activities"]
    assert climb["grade"]["scale"] == "gym"
    assert (climb["board"], climb["angle"]) == (None, None)
    assert stored.payload_version == 4


# --- The board and wall angle (#982) -----------------------------------------------------------


# AC 4 (#982)
@pytest.mark.parametrize("typed", ["steep", "110"])
async def test_rejected_angle_is_marked_and_nothing_saved(
    db_session_factory: Factory, typed: str
) -> None:
    user, _, session_id = await _at_murall(db_session_factory)
    before = await _stored(db_session_factory, session_id)
    client = _client(db_session_factory, user)
    form = _form(client, session_id) | {
        "activities.0.board": "MoonBoard",
        "activities.0.angle": typed,
    }

    response = client.post(f"/history/{session_id}/edit", data=form, headers=_HTMX)

    assert response.status_code == 422
    assert _fields(response.text) == form
    marked = re.findall(r'<(?:input|select) [^>]*aria-invalid="true"[^>]*>', response.text)
    assert len(marked) == 1
    assert 'name="activities.0.angle"' in marked[0]
    described = re.search(r'aria-describedby="([^"]+)"', marked[0])
    assert described is not None
    assert f'id="{described[1]}">Enter an angle between 0 and 90°.<' in response.text
    assert await _stored(db_session_factory, session_id) == before


async def test_a_climb_moved_to_a_board_loses_its_gym_scale(db_session_factory: Factory) -> None:
    user, _, session_id = await _at_murall(db_session_factory)
    client = _client(db_session_factory, user)
    typed = {"activities.0.board": "MoonBoard", "activities.0.angle": "40"}

    response = client.post(f"/history/{session_id}/edit", data=_form(client, session_id) | typed)

    assert response.status_code == 200
    [on_board, on_wall] = (await _stored(db_session_factory, session_id)).payload["activities"]
    assert (on_board["board"], on_board["angle"]) == ("MoonBoard", 40)
    assert (on_board["grade"]["original"], on_board["grade"]["scale"]) == ("6", None)
    assert on_wall["grade"]["scale"] == "gym"


# --- Climbing drills (#985) --------------------------------------------------------------------


_HANGBOARD: dict[str, Any] = {
    "type": "drill",
    "name": "Hangboard",
    "sets": 5,
    "reps": None,
    "work_s": 10,
    "rest_s": 180,
    "edge_mm": 20.0,
    "added_load_kg": None,
}


# AC 1 (#985)
async def test_editing_a_drill_saves_in_history(db_session_factory: Factory) -> None:
    user = await _user(db_session_factory)
    session_id = await _save(db_session_factory, user, _climb(2, "6A", "font"), _HANGBOARD)
    client = _client(db_session_factory, user)
    form = _form(client, session_id)
    assert form["activities.1.name"] == "Hangboard"
    assert form["activities.1.sets"] == "5"
    assert form["activities.1.edge_mm"] == "20"

    response = client.post(
        f"/history/{session_id}/edit",
        data=form | {"activities.1.sets": "6"},
        headers=_HTMX,
    )

    assert response.status_code == 200
    assert "6 sets" in _words(response.text)
    [climb, drill] = (await _stored(db_session_factory, session_id)).payload["activities"]
    assert (climb["count"], climb["grade"]["original"]) == (2, "6A")
    assert (drill["sets"], drill["edge_mm"]) == (6, 20.0)


# AC 1 (#985)
async def test_editing_a_drill_only_session_saves_in_history(db_session_factory: Factory) -> None:
    user = await _user(db_session_factory)
    session_id = await _save(db_session_factory, user, _HANGBOARD)
    client = _client(db_session_factory, user)
    form = _form(client, session_id)

    response = client.post(
        f"/history/{session_id}/edit",
        data=form | {"activities.0.sets": "6"},
        headers=_HTMX,
    )

    assert response.status_code == 200
    assert "6 sets" in _words(response.text)
    [drill] = (await _stored(db_session_factory, session_id)).payload["activities"]
    assert drill["sets"] == 6


# AC 2 (#985)
async def test_clearing_drill_edge_leaves_it_empty(db_session_factory: Factory) -> None:
    user = await _user(db_session_factory)
    session_id = await _save(db_session_factory, user, _HANGBOARD)
    client = _client(db_session_factory, user)
    form = _form(client, session_id)

    response = client.post(
        f"/history/{session_id}/edit",
        data=form | {"activities.0.edge_mm": ""},
        headers=_HTMX,
    )

    assert response.status_code == 200
    assert "mm edge" not in _words(response.text)
    [drill] = (await _stored(db_session_factory, session_id)).payload["activities"]
    assert drill["edge_mm"] is None
    assert _form(client, session_id)["activities.0.edge_mm"] == ""


# AC 3 (#985)
@pytest.mark.parametrize(
    ("field", "typed"),
    [
        ("sets", "-1"),
        ("edge_mm", "twenty"),
        ("added_load_kg", "-5"),
        ("name", " "),
    ],
    ids=["negative-sets", "non-numeric-edge", "negative-load", "blank-name"],
)
async def test_invalid_drill_input_returns_422_keeps_typed_values_and_writes_nothing(
    db_session_factory: Factory, field: str, typed: str
) -> None:
    user = await _user(db_session_factory)
    session_id = await _save(db_session_factory, user, _climb(2, "6A", "font"), _HANGBOARD)
    before = await _stored(db_session_factory, session_id)
    client = _client(db_session_factory, user)
    form = _form(client, session_id) | {
        "activities.0.count": "4",
        f"activities.1.{field}": typed,
    }

    response = client.post(f"/history/{session_id}/edit", data=form, headers=_HTMX)

    assert response.status_code == 422
    assert _fields(response.text) == form
    marked = re.findall(r'<(?:input|select) [^>]*aria-invalid="true"[^>]*>', response.text)
    assert len(marked) == 1
    assert f'name="activities.1.{field}"' in marked[0]
    described = re.search(r'aria-describedby="([^"]+)"', marked[0])
    assert described is not None
    assert f'id="{described[1]}"' in response.text
    assert await _stored(db_session_factory, session_id) == before
