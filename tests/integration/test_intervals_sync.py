"""Importing completed rides from Intervals.icu as drafts (B52, ADR-0040, #855) through
`create_app` and real PostgreSQL, against the in-process fake of Intervals.icu that the OAuth
tests use. What the real one answers stays unproven until the OAuth app is approved."""

import asyncio
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import RowMapping, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine

import tests.integration.test_intervals_oauth as oauth
from ai_trainer.adapters.db import build_session_factory
from ai_trainer.adapters.ride_import_repository import SqlAlchemyRideImportRepository
from ai_trainer.adapters.training_session_repository import SqlAlchemyTrainingSessionRepository
from ai_trainer.application.csrf import generate_csrf_token
from ai_trainer.application.ports.conversation import FixedReply, TemplateRef
from ai_trainer.application.ports.cycling_platform import RideImport, RideImports
from ai_trainer.domain.sports.cycling.imports import PlatformRide, ride_to_draft
from ai_trainer.web.csrf import CSRF_HEADER_NAME
from tests.activity_support import STORES
from tests.integration.test_intervals_oauth import (
    ACCESS_TOKEN,
    ACTIVITIES_URL,
    CSRF_SECRET,
    DISCONNECT,
    REVOKE_URL,
    SYNC,
    TOKEN_RESPONSE,
    AddAthlete,
    Athlete,
    FakeIntervals,
    _browser,
    _connect,
    _post,
    _rows,
    _sign_in,
)

engine = oauth.engine
add_athlete = oauth.add_athlete

RIDE: dict[str, Any] = {
    "id": "i101",
    "type": "VirtualRide",
    "start_date_local": "2026-12-20T18:05:00",
    "start_date": "2026-12-20T17:05:00Z",
    "moving_time": 3620,
    "distance": 30512.4,
    "icu_average_watts": 187,
    "icu_weighted_avg_watts": 203,
    "average_heartrate": 148,
    "icu_training_load": 71,
}
SECOND: dict[str, Any] = RIDE | {
    "id": "i102",
    "type": "Ride",
    "start_date_local": "2026-12-22T08:00:00",
    "start_date": "2026-12-22T07:00:00Z",
}


def _answers(*activities: object) -> Callable[[httpx2.Request], httpx2.Response]:
    return lambda _: httpx2.Response(200, json=list(activities))


def _sync(client: TestClient, athlete: Athlete) -> dict[str, int]:
    response = _post(client, SYNC, athlete)
    assert response.status_code == 200
    counts: dict[str, int] = response.json()
    return counts


def _counts(imported: int, already_imported: int = 0, skipped: int = 0) -> dict[str, int]:
    return {"imported": imported, "already_imported": already_imported, "skipped": skipped}


async def _table(engine: AsyncEngine, table: str, athlete: Athlete) -> Sequence[RowMapping]:
    async with engine.connect() as connection:
        result = await connection.execute(
            text(f"SELECT * FROM {table} WHERE user_id = :id"), {"id": athlete.user_id}
        )
        return result.mappings().all()


async def _drafts(engine: AsyncEngine, athlete: Athlete) -> list[RowMapping]:
    rows = await _table(engine, "session_drafts", athlete)
    return sorted(rows, key=lambda row: row["created_at"])


def _external_id(draft: RowMapping) -> str:
    (ride,) = draft["draft"]["payload"]["activities"]
    return str(ride["external_activity_id"])


async def _assert_nothing_written(engine: AsyncEngine, athlete: Athlete) -> None:
    for table in ("conversations", "chat_messages", "session_drafts", "training_sessions"):
        assert await _table(engine, table, athlete) == [], table


# AC1


async def test_sync_creates_one_pending_draft_per_new_ride_with_its_measures(
    add_athlete: AddAthlete, engine: AsyncEngine
) -> None:
    athlete = await add_athlete()
    # Newest first, as Intervals.icu lists them.
    intervals = FakeIntervals(activities=_answers(SECOND, RIDE))

    with _browser(intervals, athlete) as client:
        _connect(client)
        assert _sync(client, athlete) == _counts(2)

    first, second = await _drafts(engine, athlete)
    assert (_external_id(first), _external_id(second)) == ("i101", "i102")
    assert {first["status"], second["status"]} == {"pending"}
    assert first["sport_id"] == "cycling"
    assert (first["session_id"], first["extends_session_id"]) == (None, None)
    assert (first["template_id"], first["template_version"]) == ("rides_imported", 1)
    assert first["draft"]["occurred_on"] == "2026-12-20"
    assert first["draft"]["date_source"] == "stated"
    assert first["draft"]["started_at"] == "2026-12-20T17:05:00Z"
    assert first["draft"]["duration_min"] == 60
    (ride,) = first["draft"]["payload"]["activities"]
    assert ride["moving_time_min"] == 60
    assert ride["distance"]["km"] == 30.51
    assert (ride["avg_watts"], ride["weighted_watts"]) == (187, 203)
    assert (ride["avg_hr"], ride["training_load"]) == (148, 71)
    assert ride["external_provider"] == "intervals_icu"
    assert await _table(engine, "training_sessions", athlete) == []


async def test_a_missing_measure_stays_empty(add_athlete: AddAthlete, engine: AsyncEngine) -> None:
    athlete = await add_athlete()
    bare = {key: RIDE[key] for key in ("id", "type", "start_date_local", "moving_time")}
    intervals = FakeIntervals(activities=_answers(bare | {"average_heartrate": None}))

    with _browser(intervals, athlete) as client:
        _connect(client)
        assert _sync(client, athlete) == _counts(1)

    (draft,) = await _drafts(engine, athlete)
    assert draft["draft"]["started_at"] is None
    (ride,) = draft["draft"]["payload"]["activities"]
    assert ride["moving_time_min"] == 60
    for measure in ("distance", "elevation", "avg_watts", "weighted_watts", "avg_hr"):
        assert ride[measure] is None, measure
    assert (ride["training_load"], ride["intensity"], ride["zones"]) == (None, None, [])


async def test_imported_drafts_show_as_cards_in_the_chat(
    add_athlete: AddAthlete, engine: AsyncEngine
) -> None:
    athlete = await add_athlete()
    intervals = FakeIntervals(activities=_answers(SECOND, RIDE))

    with _browser(intervals, athlete) as client:
        _connect(client)
        _sync(client, athlete)
        (conversation,) = await _table(engine, "conversations", athlete)
        page = client.get(f"/c/{conversation['id']}")
        # The newest conversation, so the chat opens on it.
        home = client.get("/")

    assert conversation["title"] == "Import rides from Intervals.icu"
    assert page.status_code == 200
    drafts = await _drafts(engine, athlete)
    for html in (page.text, home.text):
        for draft in drafts:
            assert f"/drafts/{draft['id']}/confirm" in html
    assert "30.5 km" in page.text
    assert "187 W" in page.text


async def test_an_imported_draft_offers_no_sport_switch(
    add_athlete: AddAthlete, engine: AsyncEngine
) -> None:
    """The switch re-reads the log's text (B23), and an import has none."""
    athlete = await add_athlete()
    async with engine.begin() as connection:
        await connection.execute(
            text(
                "INSERT INTO user_sports (user_id, sport_id) VALUES (:id, 'cycling'), (:id, 'gym')"
            ),
            {"id": athlete.user_id},
        )
    intervals = FakeIntervals(activities=_answers(RIDE))

    with _browser(intervals, athlete) as client:
        _connect(client)
        _sync(client, athlete)
        (draft,) = await _drafts(engine, athlete)
        page = client.get(f"/c/{draft['conversation_id']}")
        path = f"/drafts/{draft['id']}/sport"
        token = generate_csrf_token(athlete.session_id, CSRF_SECRET.encode())
        switched = client.post(path, data={"sport_id": "gym"}, headers={CSRF_HEADER_NAME: token})

    assert f"/drafts/{draft['id']}/confirm" in page.text
    assert path not in page.text
    assert switched.status_code == 422
    (unchanged,) = await _drafts(engine, athlete)
    assert unchanged["sport_id"] == "cycling"


async def test_confirming_an_imported_draft_saves_the_ride_with_its_external_id(
    add_athlete: AddAthlete, engine: AsyncEngine
) -> None:
    athlete = await add_athlete()
    intervals = FakeIntervals(activities=_answers(SECOND, RIDE))

    with _browser(intervals, athlete) as client:
        _connect(client)
        _sync(client, athlete)
        for draft in await _drafts(engine, athlete):
            assert _post(client, f"/drafts/{draft['id']}/confirm", athlete).status_code == 200

    sessions = await _table(engine, "training_sessions", athlete)
    assert {row["occurred_on"] for row in sessions} == {date(2026, 12, 20), date(2026, 12, 22)}
    rides = {
        row["external_activity_id"]: row for row in await _table(engine, "cycling_rides", athlete)
    }
    assert set(rides) == {"i101", "i102"}
    assert rides["i101"]["external_provider"] == "intervals_icu"
    assert (rides["i101"]["avg_watts"], rides["i101"]["moving_time_min"]) == (187, 60)


async def test_an_imported_ride_is_never_the_session_a_typed_log_joins(
    add_athlete: AddAthlete, engine: AsyncEngine
) -> None:
    """Its log line carries the time of the sync, so it would pass for a ride logged just now."""
    athlete = await add_athlete()
    sessions = SqlAlchemyTrainingSessionRepository(build_session_factory(engine), stores=STORES)

    with _browser(FakeIntervals(activities=_answers(SECOND, RIDE)), athlete) as client:
        _connect(client)
        _sync(client, athlete)
        for draft in await _drafts(engine, athlete):
            assert _post(client, f"/drafts/{draft['id']}/confirm", athlete).status_code == 200
    assert len(await _table(engine, "training_sessions", athlete)) == 2
    assert await sessions.latest_in_sport(athlete.user_id, "cycling") is None

    # A typed ride stays the latest, even with imports logged after it.
    async with engine.begin() as connection:
        typed = await connection.scalar(
            text(
                "UPDATE training_session_sources SET raw_text = 'rode 30 km',"
                " logged_at = logged_at - interval '1 hour' WHERE id ="
                " (SELECT id FROM training_session_sources WHERE user_id = :id LIMIT 1)"
                " RETURNING session_id"
            ),
            {"id": athlete.user_id},
        )
    latest = await sessions.latest_in_sport(athlete.user_id, "cycling")
    assert latest is not None
    assert latest.id == typed


# AC2


async def test_syncing_again_imports_nothing_while_drafts_are_pending(
    add_athlete: AddAthlete, engine: AsyncEngine
) -> None:
    athlete = await add_athlete()
    # The same ride twice in one answer is still one ride.
    intervals = FakeIntervals(activities=_answers(RIDE, RIDE))

    with _browser(intervals, athlete) as client:
        _connect(client)
        assert _sync(client, athlete) == _counts(1, already_imported=1)
        assert _sync(client, athlete) == _counts(0, already_imported=2)
        intervals.activities = _answers(SECOND, RIDE)
        assert _sync(client, athlete) == _counts(1, already_imported=1)

    assert [_external_id(row) for row in await _drafts(engine, athlete)] == ["i101", "i102"]
    # A sync with nothing new starts no conversation.
    assert len(await _table(engine, "conversations", athlete)) == 2


async def test_syncing_again_imports_nothing_once_rides_are_confirmed(
    add_athlete: AddAthlete, engine: AsyncEngine
) -> None:
    athlete = await add_athlete()
    intervals = FakeIntervals(activities=_answers(RIDE))

    with _browser(intervals, athlete) as client:
        _connect(client)
        _sync(client, athlete)
        (draft,) = await _drafts(engine, athlete)
        assert _post(client, f"/drafts/{draft['id']}/confirm", athlete).status_code == 200
        assert _sync(client, athlete) == _counts(0, already_imported=1)
        # The saved ride alone counts, once its conversation is purged (B26).
        async with engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM conversations WHERE user_id = :id"), {"id": athlete.user_id}
            )
        assert _sync(client, athlete) == _counts(0, already_imported=1)

    assert await _drafts(engine, athlete) == []
    assert len(await _table(engine, "cycling_rides", athlete)) == 1


async def test_a_discarded_ride_is_not_imported_again(
    add_athlete: AddAthlete, engine: AsyncEngine
) -> None:
    athlete = await add_athlete()
    intervals = FakeIntervals(activities=_answers(RIDE))

    with _browser(intervals, athlete) as client:
        _connect(client)
        _sync(client, athlete)
        (draft,) = await _drafts(engine, athlete)
        assert _post(client, f"/drafts/{draft['id']}/discard", athlete).status_code == 200
        assert _sync(client, athlete) == _counts(0, already_imported=1)

    assert [row["status"] for row in await _drafts(engine, athlete)] == ["discarded"]


async def test_an_undone_ride_can_be_imported_again(
    add_athlete: AddAthlete, engine: AsyncEngine
) -> None:
    athlete = await add_athlete()
    intervals = FakeIntervals(activities=_answers(RIDE))

    with _browser(intervals, athlete) as client:
        _connect(client)
        _sync(client, athlete)
        (draft,) = await _drafts(engine, athlete)
        for action in ("confirm", "undo"):
            assert _post(client, f"/drafts/{draft['id']}/{action}", athlete).status_code == 200
        assert _sync(client, athlete) == _counts(1)

    drafts = await _drafts(engine, athlete)
    assert [row["status"] for row in drafts] == ["confirmed", "pending"]
    assert [row["session_deleted_at"] for row in drafts] == [None, None]


async def _delete_in_history(client: TestClient, engine: AsyncEngine, athlete: Athlete) -> None:
    (session,) = await _table(engine, "training_sessions", athlete)
    token = generate_csrf_token(athlete.session_id, CSRF_SECRET.encode())
    response = client.delete(f"/history/{session['id']}", headers={CSRF_HEADER_NAME: token})
    assert response.status_code == 200


async def test_a_deleted_ride_is_not_imported_again(
    add_athlete: AddAthlete, engine: AsyncEngine
) -> None:
    athlete = await add_athlete()
    intervals = FakeIntervals(activities=_answers(RIDE))

    with _browser(intervals, athlete) as client:
        _connect(client)
        _sync(client, athlete)
        (draft,) = await _drafts(engine, athlete)
        assert _post(client, f"/drafts/{draft['id']}/confirm", athlete).status_code == 200
        await _delete_in_history(client, engine, athlete)
        assert _sync(client, athlete) == _counts(0, already_imported=1)

    assert [row["status"] for row in await _drafts(engine, athlete)] == ["confirmed"]
    # The delete is still a hard one (ADR-0022): only the draft remembers it.
    for table in ("training_sessions", "cycling_rides"):
        assert await _table(engine, table, athlete) == [], table


async def test_a_ride_undone_then_imported_again_and_deleted_stays_gone(
    add_athlete: AddAthlete, engine: AsyncEngine
) -> None:
    athlete = await add_athlete()
    intervals = FakeIntervals(activities=_answers(RIDE))

    with _browser(intervals, athlete) as client:
        _connect(client)
        _sync(client, athlete)
        (undone,) = await _drafts(engine, athlete)
        for action in ("confirm", "undo"):
            assert _post(client, f"/drafts/{undone['id']}/{action}", athlete).status_code == 200
        assert _sync(client, athlete) == _counts(1)
        _, again = await _drafts(engine, athlete)
        assert _post(client, f"/drafts/{again['id']}/confirm", athlete).status_code == 200
        await _delete_in_history(client, engine, athlete)
        assert _sync(client, athlete) == _counts(0, already_imported=1)

    assert len(await _drafts(engine, athlete)) == 2


async def test_a_ride_deleted_by_one_athlete_still_imports_for_another(
    add_athlete: AddAthlete, engine: AsyncEngine
) -> None:
    deleting, other = await add_athlete(), await add_athlete()
    intervals = FakeIntervals(activities=_answers(RIDE))

    with _browser(intervals, deleting) as client:
        # The other athlete undid the same external ride, so they can still import it.
        for athlete in (deleting, other):
            _sign_in(client, athlete)
            _connect(client)
            assert _sync(client, athlete) == _counts(1)
            (draft,) = await _drafts(engine, athlete)
            assert _post(client, f"/drafts/{draft['id']}/confirm", athlete).status_code == 200
        (undone,) = await _drafts(engine, other)
        assert _post(client, f"/drafts/{undone['id']}/undo", other).status_code == 200
        _sign_in(client, deleting)
        await _delete_in_history(client, engine, deleting)
        assert _sync(client, deleting) == _counts(0, already_imported=1)
        _sign_in(client, other)
        assert _sync(client, other) == _counts(1)

    assert [row["status"] for row in await _drafts(engine, other)] == ["confirmed", "pending"]


def _imports(*external_ids: str, timezone: str = "UTC") -> RideImports:
    rides = [
        PlatformRide(
            provider="intervals_icu",
            external_id=external_id,
            occurred_on=date(2026, 12, 20),
            moving_time_s=3600,
        )
        for external_id in external_ids
    ]
    drafts = [ride_to_draft(ride, timezone) for ride in rides]
    return RideImports(
        provider="intervals_icu",
        sport_id="cycling",
        payload_version=2,
        rides=[
            RideImport(external_id=ride.external_id, draft=draft)
            for ride, draft in zip(rides, drafts, strict=True)
            if draft is not None
        ],
        request="Import rides from Intervals.icu",
        reply=FixedReply(text="Here.", template=TemplateRef("rides_imported", 1)),
    )


async def test_two_syncs_at_once_import_each_ride_once(
    add_athlete: AddAthlete, engine: AsyncEngine
) -> None:
    """Both wait on the athlete's row, held here until each has started, so neither can read
    before the other writes unless the import takes no lock."""
    athlete = await add_athlete()
    repository = SqlAlchemyRideImportRepository(build_session_factory(engine))
    now = datetime(2026, 12, 24, 9, 0, tzinfo=UTC)

    async with asyncio.TaskGroup() as group, engine.begin() as blocker:
        await blocker.execute(
            text("SELECT id FROM users WHERE id = :id FOR UPDATE"), {"id": athlete.user_id}
        )
        tasks = [
            group.create_task(repository.add_new(athlete.user_id, _imports("i1", "i2"), now=now))
            for _ in range(2)
        ]
        await asyncio.sleep(0.2)
        assert not any(task.done() for task in tasks)

    assert sorted(task.result() for task in tasks) == [0, 2]
    assert len(await _drafts(engine, athlete)) == 2
    assert len(await _table(engine, "conversations", athlete)) == 1


# AC3


async def test_non_cycling_activities_and_strava_stubs_are_skipped_and_counted(
    add_athlete: AddAthlete, engine: AsyncEngine
) -> None:
    athlete = await add_athlete()
    run = RIDE | {"id": "i201", "type": "Run"}
    stub = {
        "id": "9001",
        "icu_athlete_id": "i7",
        "start_date_local": "2026-12-21T10:00:00",
        "source": "STRAVA",
        "_note": "STRAVA activities are not available via the API",
    }
    odd = [
        RIDE | {"id": " "},
        RIDE | {"id": "i\u0000"},
        RIDE | {"start_date_local": "soon"},
        RIDE | {"type": ["Ride"]},
        7,
    ]
    intervals = FakeIntervals(activities=_answers(run, stub, *odd, RIDE))

    with _browser(intervals, athlete) as client:
        _connect(client)
        assert _sync(client, athlete) == _counts(1, skipped=7)
        intervals.activities = _answers(run, stub)
        assert _sync(client, athlete) == _counts(0, skipped=2)

    assert [_external_id(row) for row in await _drafts(engine, athlete)] == ["i101"]


async def test_every_cycling_type_is_imported(add_athlete: AddAthlete) -> None:
    athlete = await add_athlete()
    types = (
        *("Ride", "VirtualRide", "GravelRide", "MountainBikeRide", "TrackRide", "Cyclocross"),
        *("EBikeRide", "EMountainBikeRide", "Handcycle", "Velomobile"),
    )
    rides = [RIDE | {"id": f"i{number}", "type": kind} for number, kind in enumerate(types)]

    with _browser(FakeIntervals(activities=_answers(*rides)), athlete) as client:
        _connect(client)
        assert _sync(client, athlete) == _counts(len(types))


async def test_a_ride_without_duration_or_distance_is_skipped(
    add_athlete: AddAthlete, engine: AsyncEngine
) -> None:
    athlete = await add_athlete()
    neither = {key: value for key, value in RIDE.items() if key not in ("moving_time", "distance")}
    intervals = FakeIntervals(
        activities=_answers(neither, neither | {"id": "i3", "moving_time": 0, "distance": 0})
    )

    with _browser(intervals, athlete) as client:
        _connect(client)
        assert _sync(client, athlete) == _counts(0, skipped=2)

    await _assert_nothing_written(engine, athlete)


# AC4


async def test_sync_uses_only_the_callers_token_and_writes_only_their_drafts(
    add_athlete: AddAthlete, engine: AsyncEngine
) -> None:
    caller, other = await add_athlete(), await add_athlete()
    intervals = FakeIntervals(activities=_answers(RIDE))

    with _browser(intervals, other) as client:
        intervals.answer = lambda: httpx2.Response(
            200, json=TOKEN_RESPONSE | {"access_token": "others-token"}
        )
        _connect(client)
        _sign_in(client, caller)
        # The other athlete's connection is no use to the caller.
        assert _post(client, SYNC, caller).status_code == 409
        intervals.answer = lambda: httpx2.Response(200, json=TOKEN_RESPONSE)
        _connect(client)
        before = await _rows(engine, other)
        assert _sync(client, caller) == _counts(1)

    (listing,) = [r for r in intervals.requests if str(r.url).startswith(ACTIVITIES_URL)]
    assert listing.headers["authorization"] == f"Bearer {ACCESS_TOKEN}"
    assert len(await _drafts(engine, caller)) == 1
    await _assert_nothing_written(engine, other)
    assert await _rows(engine, other) == before


async def test_the_same_external_ride_imports_for_two_athletes(
    add_athlete: AddAthlete, engine: AsyncEngine
) -> None:
    """One athlete's saved ride and their pending draft both leave the other's import alone."""
    first, second = await add_athlete(), await add_athlete()
    intervals = FakeIntervals(activities=_answers(SECOND, RIDE))

    with _browser(intervals, first) as client:
        for athlete in (first, second):
            _sign_in(client, athlete)
            _connect(client)
            assert _sync(client, athlete) == _counts(2)
            saved, _ = await _drafts(engine, athlete)
            assert _post(client, f"/drafts/{saved['id']}/confirm", athlete).status_code == 200

    for athlete in (first, second):
        assert len(await _table(engine, "cycling_rides", athlete)) == 1


# AC5


@pytest.mark.parametrize("status", [401, 403])
async def test_a_refused_token_asks_to_reconnect_and_writes_nothing(
    add_athlete: AddAthlete, engine: AsyncEngine, status: int
) -> None:
    athlete = await add_athlete()
    intervals = FakeIntervals(activities=lambda _: httpx2.Response(status, text=ACCESS_TOKEN))

    with _browser(intervals, athlete) as client:
        _connect(client)
        response = _post(client, SYNC, athlete)

    assert (response.status_code, response.json()) == (409, {"detail": "reconnect"})
    await _assert_nothing_written(engine, athlete)


def _raises(error: Exception) -> Callable[[httpx2.Request], httpx2.Response]:
    def answer(_: httpx2.Request) -> httpx2.Response:
        raise error

    return answer


@pytest.mark.parametrize(
    ("answer", "retry_after"),
    [
        (_raises(httpx2.ReadTimeout("slow")), None),
        (_raises(httpx2.ConnectError("refused")), None),
        (lambda _: httpx2.Response(429, headers={"Retry-After": "120"}), "120"),
        (lambda _: httpx2.Response(429, headers={"Retry-After": "<b>soon</b>"}), None),
        (lambda _: httpx2.Response(500, text="oops"), None),
        (lambda _: httpx2.Response(302, headers={"Location": "https://example.com"}), None),
        (lambda _: httpx2.Response(200, text="<html>not json</html>"), None),
        (lambda _: httpx2.Response(200, json={"error": "no list"}), None),
        (lambda _: httpx2.Response(200, content=b" " * (10 * 1024 * 1024 + 1)), None),
    ],
    ids=[
        "timeout",
        "transport",
        "429",
        "429-odd-header",
        "5xx",
        "redirect",
        "not-json",
        "no-list",
        "oversized",
    ],
)
async def test_an_upstream_failure_asks_to_retry_and_writes_nothing(
    add_athlete: AddAthlete,
    engine: AsyncEngine,
    answer: Callable[[httpx2.Request], httpx2.Response],
    retry_after: str | None,
) -> None:
    athlete = await add_athlete()
    intervals = FakeIntervals(activities=answer)

    with _browser(intervals, athlete) as client:
        _connect(client)
        response = _post(client, SYNC, athlete)

    assert (response.status_code, response.json()) == (503, {"detail": "retry"})
    assert response.headers.get("retry-after") == retry_after
    await _assert_nothing_written(engine, athlete)


async def test_sync_without_a_connection_asks_to_connect(
    add_athlete: AddAthlete, engine: AsyncEngine
) -> None:
    athlete = await add_athlete()
    intervals = FakeIntervals()

    with _browser(intervals, athlete) as client:
        response = _post(client, SYNC, athlete)

    assert (response.status_code, response.json()) == (409, {"detail": "connect"})
    assert intervals.requests == []
    await _assert_nothing_written(engine, athlete)


async def test_a_failed_write_leaves_no_partial_drafts(
    add_athlete: AddAthlete, engine: AsyncEngine
) -> None:
    athlete = await add_athlete()
    repository = SqlAlchemyRideImportRepository(build_session_factory(engine))
    good, bad = _imports("i1"), _imports("i2", timezone="UTC\u0000")  # no NUL fits in JSONB
    both = RideImports(
        provider=good.provider,
        sport_id=good.sport_id,
        payload_version=good.payload_version,
        rides=[*good.rides, *bad.rides],
        request=good.request,
        reply=good.reply,
    )

    with pytest.raises(DBAPIError):
        await repository.add_new(
            athlete.user_id, both, now=datetime(2026, 12, 24, 9, 0, tzinfo=UTC)
        )

    await _assert_nothing_written(engine, athlete)


# AC6


async def test_disconnect_revokes_the_grant_with_the_athletes_token(
    add_athlete: AddAthlete, engine: AsyncEngine
) -> None:
    athlete = await add_athlete()
    intervals = FakeIntervals()

    with _browser(intervals, athlete) as client:
        _connect(client)
        assert _post(client, DISCONNECT, athlete).status_code == 303
        # With nothing connected, there is nothing to revoke.
        assert _post(client, DISCONNECT, athlete).status_code == 303

    (revoke,) = [request for request in intervals.requests if request.method == "DELETE"]
    assert str(revoke.url) == REVOKE_URL
    assert revoke.headers["authorization"] == f"Bearer {ACCESS_TOKEN}"
    assert await _rows(engine, athlete) == []


def _revoke_times_out() -> httpx2.Response:
    raise httpx2.ReadTimeout("slow")


@pytest.mark.parametrize(
    "revoke",
    [lambda: httpx2.Response(401), lambda: httpx2.Response(500), _revoke_times_out],
    ids=["401", "500", "timeout"],
)
async def test_disconnect_deletes_the_row_when_the_revoke_fails(
    add_athlete: AddAthlete, engine: AsyncEngine, revoke: Callable[[], httpx2.Response]
) -> None:
    athlete = await add_athlete()
    intervals = FakeIntervals(revoke=revoke)

    with _browser(intervals, athlete) as client:
        _connect(client)
        assert _post(client, DISCONNECT, athlete).status_code == 303

    assert [request.method for request in intervals.requests] == ["POST", "DELETE"]
    assert await _rows(engine, athlete) == []
