"""Saved rides in History on PostgreSQL (PRD 0015 B4, F3, ADR-0022, ADR-0032, ticket #932): gym
sessions and rides share one list, an open ride shows only the measures it has, a ride saved
before `cycling_rides` still shows, deleting one takes its rows, and neither the edit form nor
another athlete's ride is found."""

import html
import json
import logging
import re
from collections.abc import Callable
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.domain.sports.cycling.imports import PlatformRide, ride_to_draft
from ai_trainer.domain.sports.cycling.normalize import normalize_distance, normalize_elevation
from ai_trainer.domain.sports.cycling.payload import CyclingPayload
from ai_trainer.domain.training import RIDES_IMPORTED_LOG, SessionDraft
from ai_trainer.domain.users import User
from ai_trainer.web.icons import render_icon
from tests.integration.test_cycling_activity_store import _logged_ride, _ride_count_for_user, _rides
from tests.integration.test_history_route import _client, _session
from tests.integration.test_session_continuity_repository import _Athlete, _athlete, _draft

type Factory = Callable[[], AsyncSession]

_HTMX = {"HX-Request": "true"}
_KM_62 = normalize_distance("62 km", 62, "km").model_dump(mode="json")
_UP_640 = normalize_elevation("640 m", 640, "m").model_dump(mode="json")
_TYPED = {"distance": _KM_62, "moving_time_min": 135, "elevation": _UP_640}


async def _rider(factory: Factory, name: str) -> tuple[_Athlete, User]:
    athlete = await _athlete(factory, f"history-rides-{name}")
    user = await SqlAlchemyUsersRepository(factory).get(athlete.user_id)
    assert user is not None
    return athlete, user


async def _save(
    athlete: _Athlete, at: datetime, *rides: dict[str, Any], log: str = "a ride", **envelope: Any
) -> UUID:
    """A confirmed ride log sent at `at`, on that UTC day unless `occurred_on` says otherwise."""
    payload = CyclingPayload.model_validate({"activities": list(rides)})
    draft = _draft(payload.model_dump(mode="json"), **{"occurred_on": at.date(), **envelope})
    return await _confirm(athlete, at, draft, log)


async def _confirm(athlete: _Athlete, at: datetime, draft: SessionDraft, log: str) -> UUID:
    confirmed = await _logged_ride(athlete, log, draft, at=at)
    assert confirmed.session_id is not None
    return confirmed.session_id


async def _import(athlete: _Athlete, at: datetime, started_at: datetime) -> UUID:
    ride = PlatformRide(
        provider="intervals_icu",
        external_id="i932",
        occurred_on=started_at.date(),
        started_at=started_at,
        moving_time_s=6300,
        distance_m=48300,
        avg_watts=178,
        weighted_watts=195,
        avg_hr=139,
        training_load=84.5,
    )
    draft = ride_to_draft(ride, "Europe/Warsaw")
    assert draft is not None
    return await _confirm(athlete, at, draft, RIDES_IMPORTED_LOG)


def _words(markup: str) -> str:
    """What the athlete reads: the markup without its tags, on one line."""
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", markup)).split())


def _card(page: str, session_id: UUID) -> str:
    found = re.search(rf'<a\s+href="/history/{session_id}".*?</a>', page, re.DOTALL)
    assert found is not None, "the session has no card"
    return found[0]


def _opened(page: str) -> str:
    found = re.search(r'<section\s+id="history-session".*?</section>', page, re.DOTALL)
    assert found is not None, "no session is open"
    return found[0]


def _tiles(section: str) -> list[str]:
    tiles = re.findall(r"<div data-tile.*?</div>", section, re.DOTALL)
    return [_words(tile) for tile in tiles]


# --- AC 1: one list, by day, then start time -------------------------------------------------


async def test_gym_sessions_and_rides_share_one_list(db_session_factory: Factory) -> None:
    athlete, user = await _rider(db_session_factory, "list")
    squat: list[tuple[int | None, Decimal | None, str | None]] = [(5, Decimal("100"), "100 kg")]
    gym = [
        await _session(db_session_factory, user, at.date(), at, {"squat": squat})
        for at in (
            datetime(2026, 11, 3, 11, 0, tzinfo=UTC),
            datetime(2026, 11, 1, 11, 0, tzinfo=UTC),
        )
    ]
    evening = await _save(athlete, datetime(2026, 11, 3, 17, 40, tzinfo=UTC), _TYPED)
    # Imported last of all, but ridden in the morning of the 3rd.
    morning = await _import(
        athlete,
        datetime(2026, 11, 5, 20, 0, tzinfo=UTC),
        datetime(2026, 11, 3, 7, 15, tzinfo=UTC),
    )

    page = _client(db_session_factory, user).get("/history").text

    listed = [UUID(found) for found in re.findall(r'<a\s+href="/history/([0-9a-f-]{36})"', page)]
    assert listed == [evening, gym[0], morning, gym[1]]
    ride, lifted = _card(page, evening), _card(page, gym[0])
    assert _words(ride) == "Tue 3 Nov 18:40 · Ride 62 km · 2 h 15 min · 640 m climbing"
    assert render_icon("bike", "size-3.5") in ride
    assert _words(lifted).startswith("Tue 3 Nov 12:00 · Gym · 1 exercise Squat")
    assert render_icon("dumbbell", "size-3.5") in lifted
    assert "08:15 · Ride" in _words(_card(page, morning))


# --- AC 2: only the measures it has, and an import's source ----------------------------------


async def test_open_ride_shows_only_the_measures_it_has(db_session_factory: Factory) -> None:
    athlete, user = await _rider(db_session_factory, "measures")
    typed = await _save(athlete, datetime(2026, 11, 3, 8, 15, tzinfo=UTC), _TYPED, duration_min=135)
    timed = await _save(
        athlete,
        datetime(2026, 11, 2, 16, 30, tzinfo=UTC),
        {"moving_time_min": 45},
        duration_min=60,
        rpe=6,
    )
    client = _client(db_session_factory, user)

    full = _opened(client.get(f"/history/{typed}").text)
    alone = _opened(client.get(f"/history/{timed}").text)

    assert "Tue 3 Nov 09:15 · Ride" in _words(full)
    assert _tiles(full) == ["62 km Distance", "2 h 15 min Moving", "640 m Climbing"]
    # The session's length says the same as the moving time, so it isn't repeated.
    assert "data-session-meta" not in full
    assert "Ride 1" not in full
    assert "Typed:" not in full
    assert _tiles(alone) == ["45 min Moving"]
    assert "60 min RPE 6" in _words(alone)
    for section in (full, alone):
        assert "—" not in section
        assert "Imported" not in section


async def test_open_imported_ride_names_its_source_and_its_card_does_not(
    db_session_factory: Factory,
) -> None:
    athlete, user = await _rider(db_session_factory, "imported")
    imported = await _import(
        athlete,
        datetime(2026, 11, 5, 20, 0, tzinfo=UTC),
        datetime(2026, 11, 3, 9, 12, tzinfo=UTC),
    )

    page = _client(db_session_factory, user).get(f"/history/{imported}").text

    section = _opened(page)
    assert "10:12 · Ride" in _words(section)
    assert _tiles(section) == [
        "48.3 km Distance",
        "1 h 45 min Moving",
        "178 W Avg power",
        "195 W Weighted",
        "139 bpm Avg HR",
        "84.5 Load",
    ]
    assert "Imported from Intervals.icu" in section
    assert _words(_card(page, imported)) == "Tue 3 Nov 10:12 · Ride 48.3 km · 1 h 45 min"


async def test_two_rides_are_headed_and_typed_miles_and_zones_are_noted(
    db_session_factory: Factory,
) -> None:
    athlete, user = await _rider(db_session_factory, "two")
    miles = normalize_distance("40 mi", 40, "mi").model_dump(mode="json")
    both = await _save(
        athlete,
        datetime(2026, 11, 3, 8, 5, tzinfo=UTC),
        {
            "distance": miles,
            "moving_time_min": 150,
            "zones": [{"zone": 2, "minutes": 70}, {"zone": 4, "minutes": 12}],
        },
        {"distance": normalize_distance("18 km", 18, "km").model_dump(mode="json")},
        rpe=7,
    )

    page = _client(db_session_factory, user).get(f"/history/{both}").text

    section = _words(_opened(page))
    assert section.index("Ride 1") < section.index("64.4 km") < section.index("Ride 2")
    assert "Typed: 40 mi · Z2 1 h 10 min, Z4 12 min Ride 2 18 km Distance" in section
    assert "RPE 7" in section
    assert _words(_card(page, both)).endswith("· Ride 64.4 km · 2 h 30 min 18 km")


# --- AC 3: deleting a ride takes its rows ----------------------------------------------------


async def test_deleting_a_ride_removes_it_and_its_cycling_rides_rows(
    db_session_factory: Factory,
) -> None:
    athlete, user = await _rider(db_session_factory, "delete")
    deleted = await _save(athlete, datetime(2026, 11, 3, 8, 0, tzinfo=UTC), _TYPED)
    kept = await _save(athlete, datetime(2026, 11, 1, 8, 0, tzinfo=UTC), {"moving_time_min": 45})
    client = _client(db_session_factory, user)
    opened = client.get(f"/history/{deleted}").text
    assert f'hx-delete="/history/{deleted}"' in opened
    assert 'data-history-delete="history-delete"' in _opened(opened)

    response = client.delete(f"/history/{deleted}", headers=_HTMX)

    assert response.status_code == 200
    assert f"/history/{deleted}" not in response.text
    _card(response.text, kept)
    assert client.get(f"/history/{deleted}").status_code == 404
    assert await _rides(db_session_factory, deleted) == []
    assert await _ride_count_for_user(db_session_factory, user.id) == 1


# --- AC 4: a ride from before `cycling_rides` ------------------------------------------------


async def _store(factory: Factory, session_id: UUID, payload: object, version: int) -> None:
    """The session as an older release left it: this payload, and no `cycling_rides` rows."""
    async with factory() as db:
        await db.execute(
            text("DELETE FROM cycling_rides WHERE training_session_id = :id"), {"id": session_id}
        )
        await db.execute(
            text(
                "UPDATE training_sessions SET payload = CAST(:payload AS jsonb),"
                " payload_version = :version WHERE id = :id"
            ),
            {"id": session_id, "payload": json.dumps(payload), "version": version},
        )
        await db.commit()


async def test_a_version_1_ride_with_no_rows_still_shows(db_session_factory: Factory) -> None:
    athlete, user = await _rider(db_session_factory, "v1")
    old = await _save(athlete, datetime(2026, 11, 3, 8, 0, tzinfo=UTC), {"moving_time_min": 1})
    await _store(
        db_session_factory, old, {"sport": "cycling", "activities": [{**_TYPED, "zones": []}]}, 1
    )

    page = _client(db_session_factory, user).get(f"/history/{old}").text

    assert "62 km · 2 h 15 min · 640 m climbing" in _words(_card(page, old))
    assert _tiles(_opened(page)) == ["62 km Distance", "2 h 15 min Moving", "640 m Climbing"]


@pytest.mark.parametrize(
    ("payload", "version"),
    [({"sport": "cycling", "activities": []}, 2), ({"activities": [_TYPED]}, 99)],
    ids=["invalid", "unknown-version"],
)
async def test_an_unreadable_ride_does_not_break_the_page(
    db_session_factory: Factory,
    caplog: pytest.LogCaptureFixture,
    payload: object,
    version: int,
) -> None:
    athlete, user = await _rider(db_session_factory, "unreadable")
    broken = await _save(athlete, datetime(2026, 11, 3, 8, 0, tzinfo=UTC), _TYPED)
    fine = await _save(athlete, datetime(2026, 11, 1, 8, 0, tzinfo=UTC), {"moving_time_min": 45})
    await _store(db_session_factory, broken, payload, version)
    client = _client(db_session_factory, user)

    with caplog.at_level(logging.WARNING, logger="ai_trainer"):
        page = client.get(f"/history/{broken}").text

    assert _words(_card(page, broken)) == "Tue 3 Nov 09:00 · Ride"
    assert _words(_card(page, fine)).endswith("45 min")
    assert _tiles(_opened(page)) == []
    assert "no longer reads" in caplog.text
    assert str(broken) in caplog.text
    assert str(user.id) not in caplog.text
    # The ID is random, so it can hold a "62" of its own.
    logged = " ".join(record.getMessage() for record in caplog.records)
    assert "62" not in logged.replace(str(broken), "")
    assert client.delete(f"/history/{broken}", headers=_HTMX).status_code == 200


# --- AC 5: no edit form yet, and nobody else's ride ------------------------------------------


async def _stored(factory: Factory, session_id: UUID) -> Any:
    async with factory() as db:
        return (
            await db.execute(
                text("SELECT payload, updated_at FROM training_sessions WHERE id = :id"),
                {"id": session_id},
            )
        ).one_or_none()


async def test_a_ride_has_no_edit_form(db_session_factory: Factory) -> None:
    athlete, user = await _rider(db_session_factory, "edit")
    ride = await _save(athlete, datetime(2026, 11, 3, 8, 0, tzinfo=UTC), _TYPED)
    before = await _stored(db_session_factory, ride)
    form = {"version": before.updated_at.isoformat(), "activities.0.moving_time_min": "10"}
    client = _client(db_session_factory, user)

    opened = client.get(f"/history/{ride}")
    edit = client.get(f"/history/{ride}/edit")
    saved = client.post(f"/history/{ride}/edit", data=form)

    assert opened.status_code == 200
    assert f"/history/{ride}/edit" not in opened.text
    assert (edit.status_code, saved.status_code) == (404, 404)
    assert await _stored(db_session_factory, ride) == before


async def test_another_athletes_ride_is_not_found(db_session_factory: Factory) -> None:
    owner, owning = await _rider(db_session_factory, "owner")
    _, stranger = await _rider(db_session_factory, "stranger")
    theirs = await _save(owner, datetime(2026, 11, 3, 8, 0, tzinfo=UTC), _TYPED)
    before = await _stored(db_session_factory, theirs)
    client = _client(db_session_factory, stranger)

    assert "No sessions yet" in client.get("/history").text
    assert client.get(f"/history/{theirs}").status_code == 404
    assert client.get(f"/history/{theirs}/edit").status_code == 404
    form = {"version": before.updated_at.isoformat()}
    assert client.post(f"/history/{theirs}/edit", data=form).status_code == 404
    assert client.delete(f"/history/{theirs}", headers=_HTMX).status_code == 404

    assert await _stored(db_session_factory, theirs) == before
    assert len(await _rides(db_session_factory, theirs)) == 1
    _card(_client(db_session_factory, owning).get("/history").text, theirs)


async def test_a_climbing_session_stays_unlisted(db_session_factory: Factory) -> None:
    athlete, user = await _rider(db_session_factory, "climbing")
    at = datetime(2026, 11, 3, 8, 0, tzinfo=UTC)
    climb = {"kind": "lead", "count": 1, "grade": {"original": "6a", "scale": "french"}}
    draft = _draft({"sport": "climbing", "activities": [climb]}, occurred_on=date(2026, 11, 3))
    confirmed = await athlete.confirmed(await athlete.draft("6a", at, draft))
    client = _client(db_session_factory, user)

    assert "No sessions yet" in client.get("/history").text
    assert client.get(f"/history/{confirmed.session_id}").status_code == 404
