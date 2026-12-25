"""`GET` and `POST /history/{id}/edit` for a saved ride on PostgreSQL (PRD 0015 B4, F3, ADR-0022,
ADR-0032, ticket #933): the athlete's edit changes the ride's distance, moving time and climbing
in the payload and in `cycling_rides`, and keeps what was typed, zones, imported metrics and
source. A rejected value is marked, and a stale form, an unreadable ride or another athlete's
writes nothing."""

import re
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from ai_trainer.domain.sports.cycling.normalize import normalize_distance
from tests.integration.test_cycling_activity_store import _rides
from tests.integration.test_history_rides_route import (
    _HTMX,
    _TYPED,
    Factory,
    _card,
    _import,
    _opened,
    _rider,
    _save,
    _store,
    _stored,
    _tiles,
    _words,
)
from tests.integration.test_history_route import _client

_AT = datetime(2026, 11, 3, 8, 15, tzinfo=UTC)
_ZONES = [{"zone": 2, "minutes": 70}]


def _form(client: TestClient, session_id: UUID) -> dict[str, str]:
    """The edit form's fields with the values it was rendered with, as a browser posts them."""
    page = client.get(f"/history/{session_id}/edit")
    assert page.status_code == 200
    return _fields(page.text)


def _fields(page: str) -> dict[str, str]:
    form = re.search(r'<form\s+id="history-edit".*?</form>', page, re.DOTALL)
    assert form is not None, "no edit form is open"
    return dict(re.findall(r'<input [^>]*?name="([^"]+)"[^>]*? value="([^"]*)"', form[0]))


async def _duration(factory: Factory, session_id: UUID) -> int | None:
    async with factory() as db:
        found: int | None = await db.scalar(
            text("SELECT duration_min FROM training_sessions WHERE id = :id"), {"id": session_id}
        )
        return found


def _ride(stored: Any, index: int = 0) -> dict[str, Any]:
    ride: dict[str, Any] = stored.payload["activities"][index]
    return ride


# --- AC 1: a saved change shows in the ride's view and in the list ---------------------------


async def test_session_view_offers_edit(db_session_factory: Factory) -> None:
    athlete, user = await _rider(db_session_factory, "offer")
    ride = await _save(athlete, _AT, _TYPED)

    section = _opened(_client(db_session_factory, user).get(f"/history/{ride}").text)

    assert f'hx-get="/history/{ride}/edit"' in section
    assert "Edit" in _words(section)


async def test_saved_change_shows_in_the_view_and_the_list(db_session_factory: Factory) -> None:
    athlete, user = await _rider(db_session_factory, "save")
    ride = await _save(athlete, _AT, _TYPED, {"moving_time_min": 30})
    client = _client(db_session_factory, user)
    form = _form(client, ride)
    assert {key: value for key, value in form.items() if key != "version"} == {
        "activities.0.distance": "62",
        "activities.0.moving_time_min": "135",
        "activities.0.elevation": "640",
        "activities.1.distance": "",
        "activities.1.moving_time_min": "30",
        "activities.1.elevation": "",
    }

    response = client.post(
        f"/history/{ride}/edit",
        data=form
        | {
            "activities.0.distance": "58.5",
            "activities.0.moving_time_min": "125",
            "activities.0.elevation": "",
            "activities.1.elevation": "90",
        },
        headers=_HTMX,
    )

    assert response.status_code == 200
    assert response.headers["HX-Push-Url"] == f"/history/{ride}"
    for page in (response.text, client.get(f"/history/{ride}").text):
        assert _tiles(_opened(page)) == [
            "58.5 km Distance", "2 h 5 min Moving", "30 min Moving", "90 m Climbing",
        ]  # fmt: skip
        assert _words(_card(page, ride)).endswith("Ride 58.5 km · 2 h 5 min 30 min · 90 m climbing")
    rows = await _rides(db_session_factory, ride)
    assert [row[4:9] for row in rows] == [
        (Decimal("58.50"), "58.5 km", 125, None, None),
        (None, None, 30, 90, "90 m"),
    ]


# --- AC 2: miles left untouched --------------------------------------------------------------


async def test_untouched_miles_keep_what_was_typed(db_session_factory: Factory) -> None:
    athlete, user = await _rider(db_session_factory, "miles")
    miles = normalize_distance("40 mi", 40, "mi").model_dump(mode="json")
    ride = await _save(athlete, _AT, {"distance": miles, "moving_time_min": 150})
    client = _client(db_session_factory, user)
    form = _form(client, ride)
    assert form["activities.0.distance"] == "64.37"

    response = client.post(
        f"/history/{ride}/edit", data=form | {"activities.0.moving_time_min": "140"}
    )

    assert response.status_code == 200
    assert "Typed: 40 mi" in _opened(response.text)
    saved = _ride(await _stored(db_session_factory, ride))
    assert (saved["distance"], saved["moving_time_min"]) == (miles, 140)
    [row] = await _rides(db_session_factory, ride)
    assert row[4:7] == (Decimal("64.37"), "40 mi", 140)


# --- AC 3: zones, imported metrics and source stay -------------------------------------------


async def test_imported_ride_keeps_its_metrics_and_source(db_session_factory: Factory) -> None:
    athlete, user = await _rider(db_session_factory, "metrics")
    imported = await _import(athlete, _AT, _AT)
    zoned = await _save(athlete, _AT, {**_TYPED, "zones": _ZONES})
    client = _client(db_session_factory, user)
    before = _ride(await _stored(db_session_factory, imported))
    [row_before] = await _rides(db_session_factory, imported)

    for ride in (imported, zoned):
        response = client.post(
            f"/history/{ride}/edit",
            data=_form(client, ride) | {"activities.0.distance": "50"},
        )
        assert response.status_code == 200

    after = _ride(await _stored(db_session_factory, imported))
    distance = {"original": "50 km", "value": 50.0, "unit": "km", "km": 50.0}
    assert after == {**before, "distance": distance}
    assert (after["avg_watts"], after["avg_hr"], after["training_load"]) == (178, 139, 84.5)
    assert after["external_activity_id"] == "i932"
    [row] = await _rides(db_session_factory, imported)
    assert row[4:6] == (Decimal("50.00"), "50 km")
    assert row[:4] + row[6:] == row_before[:4] + row_before[6:]
    assert _ride(await _stored(db_session_factory, zoned))["zones"] == _ZONES
    [zoned_row] = await _rides(db_session_factory, zoned)
    assert zoned_row[14] == _ZONES


async def test_imported_rides_length_follows_its_moving_time(db_session_factory: Factory) -> None:
    athlete, user = await _rider(db_session_factory, "length")
    imported = await _import(athlete, _AT, _AT)
    stated = await _save(athlete, _AT, {"moving_time_min": 45}, duration_min=60)
    client = _client(db_session_factory, user)
    assert await _duration(db_session_factory, imported) == 105

    pages = [
        client.post(
            f"/history/{ride}/edit",
            data=_form(client, ride) | {"activities.0.moving_time_min": "95"},
        ).text
        for ride in (imported, stated)
    ]

    assert await _duration(db_session_factory, imported) == 95
    assert "data-session-meta" not in _opened(pages[0])
    assert "105" not in _words(_opened(pages[0]))
    assert await _duration(db_session_factory, stated) == 60


# --- AC 4: a ride from before `cycling_rides` ------------------------------------------------


async def test_a_version_1_ride_with_no_rows_can_be_edited(db_session_factory: Factory) -> None:
    athlete, user = await _rider(db_session_factory, "v1")
    old = await _save(athlete, _AT, {"moving_time_min": 1})
    payload = {"sport": "cycling", "activities": [{**_TYPED, "zones": _ZONES}]}
    await _store(db_session_factory, old, payload, 1)
    client = _client(db_session_factory, user)

    response = client.post(
        f"/history/{old}/edit", data=_form(client, old) | {"activities.0.elevation": "700"}
    )

    assert response.status_code == 200
    section = _opened(client.get(f"/history/{old}").text)
    assert _tiles(section) == ["62 km Distance", "2 h 15 min Moving", "700 m Climbing"]
    [row] = await _rides(db_session_factory, old)
    assert row[4:9] == (Decimal("62.00"), "62 km", 135, 700, "700 m")
    assert row[14] == _ZONES


# --- AC 5: a rejected value ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("field", "typed", "hint"),
    [
        ("distance", "0", "Enter a distance in km above 0."),
        ("distance", "100000", "Enter a distance in km above 0."),
        ("moving_time_min", "1441", "Enter minutes from 1 to 1440."),
        ("elevation", "-1", "Enter metres, 0 or more."),
        ("elevation", "2147483648", "Enter metres, 0 or more."),
    ],
    ids=["no-distance", "too-far", "too-long", "below-zero", "too-high"],
)
async def test_rejected_value_is_marked_and_nothing_saved(
    db_session_factory: Factory, field: str, typed: str, hint: str
) -> None:
    athlete, user = await _rider(db_session_factory, f"reject-{field}-{typed}")
    ride = await _save(athlete, _AT, _TYPED)
    before = await _stored(db_session_factory, ride)
    rows = await _rides(db_session_factory, ride)
    client = _client(db_session_factory, user)
    form = _form(client, ride) | {f"activities.0.{field}": typed}

    response = client.post(f"/history/{ride}/edit", data=form, headers=_HTMX)

    assert response.status_code == 422
    assert _fields(response.text) == form
    marked = re.findall(r'<input [^>]*aria-invalid="true"[^>]*>', response.text)
    assert len(marked) == 1
    assert f'name="activities.0.{field}"' in marked[0]
    described = re.search(r'aria-describedby="([^"]+)"', marked[0])
    assert described is not None
    assert f'id="{described[1]}">{hint}<' in response.text
    assert await _stored(db_session_factory, ride) == before
    assert await _rides(db_session_factory, ride) == rows


# --- AC 6: changed in another tab ------------------------------------------------------------


async def test_stale_form_is_409_and_unchanged(db_session_factory: Factory) -> None:
    athlete, user = await _rider(db_session_factory, "stale")
    ride = await _save(athlete, _AT, _TYPED, duration_min=135)
    client = _client(db_session_factory, user)
    form = _form(client, ride)
    other_tab = client.post(
        f"/history/{ride}/edit", data=form | {"activities.0.moving_time_min": "120"}
    )
    assert other_tab.status_code == 200
    before = await _stored(db_session_factory, ride)

    response = client.post(f"/history/{ride}/edit", data=form | {"activities.0.distance": "10"})

    assert response.status_code == 409
    assert await _stored(db_session_factory, ride) == before
    assert await _duration(db_session_factory, ride) == 120
    [row] = await _rides(db_session_factory, ride)
    assert row[4:7] == (Decimal("62.00"), "62 km", 120)


async def test_an_unreadable_ride_offers_no_edit(db_session_factory: Factory) -> None:
    athlete, user = await _rider(db_session_factory, "unreadable-edit")
    broken = await _save(athlete, _AT, _TYPED)
    await _store(db_session_factory, broken, {"sport": "cycling", "activities": []}, 2)
    before = await _stored(db_session_factory, broken)
    client = _client(db_session_factory, user)

    opened = client.get(f"/history/{broken}").text
    edit = client.get(f"/history/{broken}/edit")
    form = {"version": before.updated_at.isoformat(), "activities.0.distance": "10"}
    saved = client.post(f"/history/{broken}/edit", data=form)

    assert f"/history/{broken}/edit" not in opened
    assert (edit.status_code, saved.status_code) == (404, 409)
    assert await _stored(db_session_factory, broken) == before


# --- AC 7: nobody else's ride ----------------------------------------------------------------


async def test_another_athletes_ride_is_404_and_unchanged(db_session_factory: Factory) -> None:
    owner, owning = await _rider(db_session_factory, "edit-owner")
    _, stranger = await _rider(db_session_factory, "edit-stranger")
    theirs = await _save(owner, _AT, _TYPED)
    before = await _stored(db_session_factory, theirs)
    rows = await _rides(db_session_factory, theirs)
    form = _form(_client(db_session_factory, owning), theirs) | {"activities.0.distance": "10"}
    client = _client(db_session_factory, stranger)

    assert client.get(f"/history/{theirs}/edit").status_code == 404
    assert client.post(f"/history/{theirs}/edit", data=form).status_code == 404

    assert await _stored(db_session_factory, theirs) == before
    assert await _rides(db_session_factory, theirs) == rows
