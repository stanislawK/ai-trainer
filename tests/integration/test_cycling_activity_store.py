"""Confirmed cycling sessions in `cycling_rides` (ADR-0032, ADR-0040, ticket #851): confirm
writes typed rows while dual-writing `training_sessions.payload` (ADR-0024), undo removes the
log's rows (single-log cascade and merged multi-log withdraw), edit updates rows, user deletion
cascades (G7), and external ride deduplication is enforced per `(user_id, external_provider,
external_activity_id)`."""

import json
import logging
from collections.abc import Callable
from datetime import timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.chat_repository import SqlAlchemyChatRepository
from ai_trainer.adapters.training_session_editor import SqlAlchemySessionEditor
from ai_trainer.application.ports.activities import EditedActivities, LoggedActivities
from ai_trainer.domain.chat import ChatRole
from ai_trainer.domain.history import SessionChangedError
from ai_trainer.domain.sports.cycling.payload import CYCLING_PAYLOAD_VERSION, CyclingPayload
from ai_trainer.domain.training import SessionDraft, StoredDraft
from tests.activity_support import STORES
from tests.integration.test_session_continuity_repository import (
    _START,
    _Athlete,
    _athlete,
    _Clock,
    _draft,
    _session,
    _session_count,
)

_LATER = _START + timedelta(minutes=10)


def _cycling_draft(*rides: dict[str, Any]) -> SessionDraft:
    payload = CyclingPayload.model_validate({"sport": "cycling", "activities": list(rides)})
    return _draft(payload.model_dump(mode="json"))


async def _create_cycling_draft(
    athlete: _Athlete,
    log: str,
    draft: SessionDraft,
    *,
    at: Any = _START,
    extends: UUID | None = None,
) -> StoredDraft:
    message = await SqlAlchemyChatRepository(athlete.factory).add(
        athlete.user_id, athlete.conversation_id, ChatRole.USER, log, at
    )
    return await athlete.drafts.add(
        athlete.user_id,
        athlete.conversation_id,
        message.id,
        "cycling",
        draft,
        payload_version=CYCLING_PAYLOAD_VERSION,
        created_at=at,
        extends_session_id=extends,
    )


async def _logged_ride(
    athlete: _Athlete,
    log: str,
    draft: SessionDraft,
    *,
    at: Any = _START,
    extends: UUID | None = None,
) -> StoredDraft:
    created = await _create_cycling_draft(athlete, log, draft, at=at, extends=extends)
    return await athlete.confirmed(created, at=at)


async def _rides(factory: Callable[[], AsyncSession], session_id: UUID | None) -> list[Any]:
    async with factory() as db:
        rows = await db.execute(
            text(
                "SELECT r.position, r.user_id, r.training_session_id, r.source_id,"
                " r.distance_km, r.distance_original, r.moving_time_min,"
                " r.elevation_m, r.elevation_original, r.avg_watts, r.weighted_watts,"
                " r.avg_hr, r.training_load, r.intensity, r.zones,"
                " r.external_provider, r.external_activity_id, src.raw_text"
                " FROM cycling_rides r"
                " LEFT JOIN training_session_sources src ON src.id = r.source_id"
                " WHERE r.training_session_id = :id"
                " ORDER BY r.position"
            ),
            {"id": session_id},
        )
        return [tuple(row) for row in rows.all()]


async def _ride_count_for_user(factory: Callable[[], AsyncSession], user_id: UUID) -> int:
    async with factory() as db:
        count = await db.scalar(
            text("SELECT count(*) FROM cycling_rides WHERE user_id = :id"), {"id": user_id}
        )
        return int(count or 0)


# --- AC 1: Confirming a cycling draft writes one cycling_rides row ---------------------------


async def test_confirming_cycling_draft_writes_cycling_ride_row(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    athlete = await _athlete(db_session_factory, "cycling-confirm")
    ride = {
        "distance": {"original": "62 km", "value": 62.0, "unit": "km", "km": 62.0},
        "moving_time_min": 135,
        "elevation": {"original": "800 m", "value": 800.0, "unit": "m", "m": 800},
        "zones": [{"zone": 2, "minutes": 90}, {"zone": 4, "minutes": 20}],
        "avg_watts": 215,
        "weighted_watts": 232,
        "avg_hr": 152,
        "training_load": 118.5,
        "intensity": 0.845,
        "external_provider": "intervals_icu",
        "external_activity_id": "i1001",
    }

    confirmed = await _logged_ride(athlete, "62 km, 800 m climbing", _cycling_draft(ride))
    assert confirmed.session_id is not None

    rows = await _rides(db_session_factory, confirmed.session_id)
    assert len(rows) == 1
    (
        position,
        user_id,
        session_id,
        source_id,
        distance_km,
        distance_original,
        moving_time_min,
        elevation_m,
        elevation_original,
        avg_watts,
        weighted_watts,
        avg_hr,
        training_load,
        intensity,
        zones,
        external_provider,
        external_activity_id,
        raw_text,
    ) = rows[0]
    assert (position, user_id, session_id) == (1, athlete.user_id, confirmed.session_id)
    assert source_id is not None
    assert (distance_km, distance_original) == (Decimal("62.00"), "62 km")
    assert moving_time_min == 135
    assert (elevation_m, elevation_original) == (800, "800 m")
    assert (avg_watts, weighted_watts, avg_hr) == (215, 232, 152)
    assert (training_load, intensity) == (Decimal("118.5"), Decimal("0.845"))
    assert zones == [{"zone": 2, "minutes": 90}, {"zone": 4, "minutes": 20}]
    assert (external_provider, external_activity_id) == ("intervals_icu", "i1001")
    assert raw_text == "62 km, 800 m climbing"

    # Dual-write: training_sessions.payload and payload_version are preserved (ADR-0024).
    stored_session = await _session(db_session_factory, confirmed.session_id)
    async with db_session_factory() as db:
        stored_version = await db.scalar(
            text("SELECT payload_version FROM training_sessions WHERE id = :id"),
            {"id": confirmed.session_id},
        )
    assert stored_version == CYCLING_PAYLOAD_VERSION
    assert CyclingPayload.model_validate(stored_session.payload).activities[0].avg_watts == 215

    # Appending a second log to the same session writes position=2 with NULLs for missing measures.
    added = await _logged_ride(
        athlete,
        "plus 30 min cooldown",
        _cycling_draft({"moving_time_min": 30}),
        at=_LATER,
        extends=confirmed.session_id,
    )
    assert added.session_id == confirmed.session_id
    rows_after = await _rides(db_session_factory, confirmed.session_id)
    assert len(rows_after) == 2
    assert rows_after[1][0] == 2
    assert rows_after[1][4:15] == (None, None, 30, None, None, None, None, None, None, None, [])
    assert rows_after[1][15:17] == (None, None)
    stored_after_append = await _session(db_session_factory, confirmed.session_id)
    assert [
        r.moving_time_min
        for r in CyclingPayload.model_validate(stored_after_append.payload).activities
    ] == [135, 30]


# --- AC 1 (tenancy): User scoping across store operations ------------------------------------


async def test_cycling_activity_store_enforces_user_scoping(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    alice = await _athlete(db_session_factory, "cycling-alice")
    bob = await _athlete(db_session_factory, "cycling-bob")

    alice_confirmed = await _logged_ride(
        alice, "Alice 50 km", _cycling_draft({"moving_time_min": 90})
    )
    bob_confirmed = await _logged_ride(bob, "Bob 40 km", _cycling_draft({"moving_time_min": 75}))
    assert alice_confirmed.session_id is not None
    assert bob_confirmed.session_id is not None

    store = STORES("cycling")
    async with db_session_factory() as db:
        # Alice cannot read Bob's sessions via recent() or digests().
        alice_recent = await store.recent(
            db, alice.user_id, [alice_confirmed.session_id, bob_confirmed.session_id]
        )
        assert len(alice_recent) == 1
        assert CyclingPayload.model_validate(alice_recent[0]).activities[0].moving_time_min == 90
        assert await store.digests(db, alice.user_id, [bob_confirmed.session_id]) == {}

        # Alice cannot withdraw Bob's rows.
        bob_rows = await _rides(db_session_factory, bob_confirmed.session_id)
        bob_source_id = bob_rows[0][3]
        assert (
            await store.ask(
                db,
                alice.user_id,
                LoggedActivities(
                    session_id=bob_confirmed.session_id,
                    source_id=bob_source_id,
                    session_payload=None,
                    addition={"sport": "cycling", "activities": [{"moving_time_min": 75}]},
                ),
            )
            is None
        )
        await store.withdraw(
            db,
            alice.user_id,
            LoggedActivities(
                session_id=bob_confirmed.session_id,
                source_id=bob_source_id,
                session_payload={
                    "sport": "cycling",
                    "activities": [{"moving_time_min": 75}, {"moving_time_min": 30}],
                },
                addition={"sport": "cycling", "activities": [{"moving_time_min": 75}]},
            ),
        )
        await db.commit()

    # Bob's row is completely untouched.
    assert await _ride_count_for_user(db_session_factory, bob.user_id) == 1

    # Alice cannot add to or replace Bob's session (composite FK blocks cross-user writes).
    async with db_session_factory() as db:
        with pytest.raises(IntegrityError):
            await store.add(
                db,
                alice.user_id,
                LoggedActivities(
                    session_id=bob_confirmed.session_id,
                    source_id=bob_source_id,
                    session_payload=None,
                    addition={"sport": "cycling", "activities": [{"moving_time_min": 20}]},
                ),
            )
        await db.rollback()

    async with db_session_factory() as db:
        with pytest.raises(IntegrityError):
            await store.replace(
                db,
                alice.user_id,
                EditedActivities(
                    session_id=bob_confirmed.session_id,
                    session_payload={"sport": "cycling", "activities": [{"moving_time_min": 75}]},
                    payload={"sport": "cycling", "activities": [{"moving_time_min": 99}]},
                ),
            )
        await db.rollback()

    bob_rows_after = await _rides(db_session_factory, bob_confirmed.session_id)
    assert len(bob_rows_after) == 1
    assert bob_rows_after[0][6] == 75


# --- AC 2: Undoing a confirmed cycling session removes its cycling_rides row -----------------


async def test_undoing_confirmed_cycling_session_removes_cycling_ride_row(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    athlete = await _athlete(db_session_factory, "cycling-undo-single")
    confirmed = await _logged_ride(athlete, "45 km loop", _cycling_draft({"moving_time_min": 85}))
    assert confirmed.session_id is not None
    assert await _ride_count_for_user(db_session_factory, athlete.user_id) == 1

    await athlete.drafts.undo(athlete.user_id, confirmed.id, undone_at=_LATER)

    assert await _ride_count_for_user(db_session_factory, athlete.user_id) == 0
    assert await _session_count(db_session_factory, athlete.user_id) == 0


async def test_undoing_merged_cycling_log_withdraws_only_its_rows(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    athlete = await _athlete(db_session_factory, "cycling-undo-merged")
    first = await _logged_ride(athlete, "Morning 50 km", _cycling_draft({"moving_time_min": 100}))
    second = await _logged_ride(
        athlete,
        "Afternoon 20 km spin",
        _cycling_draft({"moving_time_min": 45}),
        at=_LATER,
        extends=first.session_id,
    )
    assert first.session_id is not None
    assert len(await _rides(db_session_factory, first.session_id)) == 2

    await athlete.drafts.undo(athlete.user_id, second.id, undone_at=_LATER + timedelta(minutes=1))

    remaining = await _rides(db_session_factory, first.session_id)
    assert len(remaining) == 1
    assert remaining[0][6] == 100
    stored = await _session(db_session_factory, first.session_id)
    assert [
        r.moving_time_min for r in CyclingPayload.model_validate(stored.payload).activities
    ] == [100]


# --- Edit (replace) --------------------------------------------------------------------------


async def test_editing_cycling_session_updates_cycling_rides_and_checks_row_count(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    athlete = await _athlete(db_session_factory, "cycling-edit")
    confirmed = await _logged_ride(
        athlete,
        "60 km with power",
        _cycling_draft(
            {
                "distance": {"original": "60 km", "value": 60.0, "unit": "km", "km": 60.0},
                "moving_time_min": 120,
                "avg_watts": 200,
                "external_provider": "intervals_icu",
                "external_activity_id": "i2001",
            }
        ),
    )
    assert confirmed.session_id is not None
    stored = await _session(db_session_factory, confirmed.session_id)

    editor = SqlAlchemySessionEditor(db_session_factory, stores=STORES, clock=_Clock())
    edited_payload = CyclingPayload.model_validate(
        {
            "sport": "cycling",
            "activities": [
                {
                    "distance": {"original": "65 km", "value": 65.0, "unit": "km", "km": 65.0},
                    "moving_time_min": 125,
                    "elevation": {"original": "500 m", "value": 500.0, "unit": "m", "m": 500},
                    "zones": [{"zone": 3, "minutes": 30}],
                    "avg_watts": 200,
                    "external_provider": "intervals_icu",
                    "external_activity_id": "i2001",
                }
            ],
        }
    ).model_dump(mode="json")

    await editor.replace_activities(
        athlete.user_id,
        confirmed.session_id,
        sport_id="cycling",
        payload=edited_payload,
        expected_updated_at=stored.updated_at,
    )

    rows = await _rides(db_session_factory, confirmed.session_id)
    assert len(rows) == 1
    assert rows[0][4:10] == (Decimal("65.00"), "65 km", 125, 500, "500 m", 200)
    assert rows[0][14] == [{"zone": 3, "minutes": 30}]
    assert rows[0][15:17] == ("intervals_icu", "i2001")

    # Mismatched ride count raises SessionChangedError.
    two_rides_payload = CyclingPayload.model_validate(
        {"sport": "cycling", "activities": [{"moving_time_min": 60}, {"moving_time_min": 30}]}
    ).model_dump(mode="json")
    stored_after = await _session(db_session_factory, confirmed.session_id)
    with pytest.raises(SessionChangedError):
        await editor.replace_activities(
            athlete.user_id,
            confirmed.session_id,
            sport_id="cycling",
            payload=two_rides_payload,
            expected_updated_at=stored_after.updated_at,
        )

    # Editing a legacy session that has no cycling_rides rows yet inserts them.
    async with db_session_factory() as db:
        await db.execute(
            text("DELETE FROM cycling_rides WHERE training_session_id = :id"),
            {"id": confirmed.session_id},
        )
        await db.commit()

    store = STORES("cycling")
    async with db_session_factory() as db:
        await store.replace(
            db,
            athlete.user_id,
            EditedActivities(
                session_id=confirmed.session_id,
                session_payload=stored_after.payload,
                payload=edited_payload,
            ),
        )
        await db.commit()

    legacy_rows = await _rides(db_session_factory, confirmed.session_id)
    assert len(legacy_rows) == 1
    assert legacy_rows[0][3] is None  # source_id is NULL on legacy backfill
    assert legacy_rows[0][4:10] == (Decimal("65.00"), "65 km", 125, 500, "500 m", 200)
    assert legacy_rows[0][15:17] == ("intervals_icu", "i2001")
    stored_legacy = await _session(db_session_factory, confirmed.session_id)
    assert CyclingPayload.model_validate(stored_legacy.payload).activities[0].moving_time_min == 125


async def test_extending_legacy_session_backfills_and_stays_editable(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    """Extending a pre-table cycling session (0 rows in cycling_rides) backfills its legacy
    payload ride at position=1 with source_id=None before appending position=2."""
    athlete = await _athlete(db_session_factory, "cycling-legacy-extend")
    first = await _logged_ride(athlete, "Legacy 50 km", _cycling_draft({"moving_time_min": 100}))
    assert first.session_id is not None

    # Simulate a pre-deploy session: payload exists, cycling_rides has 0 rows.
    async with db_session_factory() as db:
        await db.execute(
            text("DELETE FROM cycling_rides WHERE training_session_id = :id"),
            {"id": first.session_id},
        )
        await db.commit()

    await _logged_ride(
        athlete,
        "Added 25 min spin",
        _cycling_draft({"moving_time_min": 25}),
        at=_LATER,
        extends=first.session_id,
    )
    rows = await _rides(db_session_factory, first.session_id)
    assert [(r[0], r[3] is None, r[6]) for r in rows] == [(1, True, 100), (2, False, 25)]

    # Subsequent edit succeeds because cycling_rides matches payload length (2 == 2).
    stored = await _session(db_session_factory, first.session_id)
    editor = SqlAlchemySessionEditor(db_session_factory, stores=STORES, clock=_Clock())
    edited = CyclingPayload.model_validate(
        {"sport": "cycling", "activities": [{"moving_time_min": 105}, {"moving_time_min": 30}]}
    ).model_dump(mode="json")
    await editor.replace_activities(
        athlete.user_id,
        first.session_id,
        sport_id="cycling",
        payload=edited,
        expected_updated_at=stored.updated_at,
    )
    rows_after = await _rides(db_session_factory, first.session_id)
    assert [r[6] for r in rows_after] == [105, 30]


async def test_undo_after_edit_keeps_cycling_rides_and_payload_in_sync(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    """Undoing a log after replace() edited its ride removes the edited ride from both
    cycling_rides and training_sessions.payload and packs remaining positions to 1..N."""
    athlete = await _athlete(db_session_factory, "cycling-edit-undo")
    first = await _logged_ride(athlete, "Morning 50 km", _cycling_draft({"moving_time_min": 100}))
    second = await _logged_ride(
        athlete,
        "Afternoon 20 km",
        _cycling_draft({"moving_time_min": 40}),
        at=_LATER,
        extends=first.session_id,
    )
    assert first.session_id is not None

    stored = await _session(db_session_factory, first.session_id)
    editor = SqlAlchemySessionEditor(db_session_factory, stores=STORES, clock=_Clock())
    edited = CyclingPayload.model_validate(
        {"sport": "cycling", "activities": [{"moving_time_min": 105}, {"moving_time_min": 55}]}
    ).model_dump(mode="json")
    await editor.replace_activities(
        athlete.user_id,
        first.session_id,
        sport_id="cycling",
        payload=edited,
        expected_updated_at=stored.updated_at,
    )

    # Undo the first (edited) log: position 2 packs to position 1, payload keeps only 55 min.
    await athlete.drafts.undo(athlete.user_id, first.id, undone_at=_LATER + timedelta(minutes=1))
    remaining = await _rides(db_session_factory, first.session_id)
    assert [(r[0], r[6]) for r in remaining] == [(1, 55)]
    stored_after = await _session(db_session_factory, first.session_id)
    assert [
        r.moving_time_min for r in CyclingPayload.model_validate(stored_after.payload).activities
    ] == [55]

    # Mixed legacy (source_id IS NULL, pos 1) + post-deploy (source_id IS NOT NULL, pos 2)
    # with identical ride metrics: undoing the legacy log removes pos 1 and keeps pos 2.
    legacy = await _logged_ride(
        athlete,
        "Pre-deploy 30 min",
        _cycling_draft({"moving_time_min": 30}),
        at=_LATER + timedelta(minutes=2),
    )
    assert legacy.session_id is not None
    async with db_session_factory() as db:
        await db.execute(
            text("DELETE FROM cycling_rides WHERE training_session_id = :id"),
            {"id": legacy.session_id},
        )
        await db.commit()
    post_deploy = await _logged_ride(
        athlete,
        "Post-deploy 30 min",
        _cycling_draft({"moving_time_min": 30}),
        at=_LATER + timedelta(minutes=3),
        extends=legacy.session_id,
    )
    await athlete.drafts.undo(athlete.user_id, legacy.id, undone_at=_LATER + timedelta(minutes=4))
    remaining_mixed = await _rides(db_session_factory, legacy.session_id)
    assert [(r[0], r[3] is not None, r[6]) for r in remaining_mixed] == [(1, True, 30)]
    stored_mixed = await _session(db_session_factory, legacy.session_id)
    assert [
        r.moving_time_min for r in CyclingPayload.model_validate(stored_mixed.payload).activities
    ] == [30]
    assert second.id != post_deploy.id


# --- AC 4: Deleting a user cascades and removes all their cycling_rides rows (G7) ------------


async def test_deleting_user_cascades_cycling_rides(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    alice = await _athlete(db_session_factory, "cycling-cascade-alice")
    bob = await _athlete(db_session_factory, "cycling-cascade-bob")

    await _logged_ride(alice, "Alice 55 km", _cycling_draft({"moving_time_min": 110}))
    await _logged_ride(bob, "Bob 42 km", _cycling_draft({"moving_time_min": 80}))
    assert await _ride_count_for_user(db_session_factory, alice.user_id) == 1
    assert await _ride_count_for_user(db_session_factory, bob.user_id) == 1

    async with db_session_factory() as db:
        await db.execute(text("DELETE FROM users WHERE id = :id"), {"id": alice.user_id})
        await db.commit()

    assert await _ride_count_for_user(db_session_factory, alice.user_id) == 0
    assert await _ride_count_for_user(db_session_factory, bob.user_id) == 1


# --- AC 5: External activity uniqueness is per user; NULLs allowed ---------------------------


async def test_external_activity_uniqueness_is_per_user(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    alice = await _athlete(db_session_factory, "cycling-uniq-alice")
    bob = await _athlete(db_session_factory, "cycling-uniq-bob")

    external_ride = {
        "moving_time_min": 95,
        "external_provider": "intervals_icu",
        "external_activity_id": "i999888",
    }
    await _logged_ride(alice, "Imported ride 1", _cycling_draft(external_ride))

    # Same user, same (external_provider, external_activity_id) -> uniqueness violation.
    dup_draft = await _create_cycling_draft(
        alice, "Duplicate import", _cycling_draft(external_ride), at=_LATER
    )
    with pytest.raises(IntegrityError):
        await alice.confirmed(dup_draft, at=_LATER)

    # Different user, same (external_provider, external_activity_id) -> allowed.
    bob_confirmed = await _logged_ride(bob, "Bob same external ID", _cycling_draft(external_ride))
    assert bob_confirmed.session_id is not None
    assert await _ride_count_for_user(db_session_factory, bob.user_id) == 1

    # Same user, multiple manual rides with NULL external fields -> allowed.
    await _logged_ride(alice, "Manual ride 1", _cycling_draft({"moving_time_min": 45}), at=_LATER)
    await _logged_ride(
        alice,
        "Manual ride 2",
        _cycling_draft({"moving_time_min": 50}),
        at=_LATER + timedelta(minutes=5),
    )
    assert await _ride_count_for_user(db_session_factory, alice.user_id) == 3
    assert CYCLING_PAYLOAD_VERSION == 2


# --- #941: digests() from training_sessions.payload ------------------------------------------


async def test_digests_skips_unreadable_payload_and_logs_without_values(
    db_session_factory: Callable[[], AsyncSession],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """AC 4: Unreadable cycling payload is omitted from digests and logged without athlete data."""
    athlete = await _athlete(db_session_factory, "cycling-digest-bad-payload")
    valid = await _logged_ride(
        athlete,
        "Valid 40 km",
        _cycling_draft(
            {"distance": {"original": "40 km", "value": 40.0, "unit": "km", "km": 40.0}}
        ),
    )
    bad = await _logged_ride(
        athlete,
        "Will corrupt",
        _cycling_draft({"moving_time_min": 30}),
        at=_LATER,
    )
    assert valid.session_id is not None
    assert bad.session_id is not None

    secret_marker = "ATHLETE_SECRET_VALUE_941"
    bad_payload = json.dumps(
        {
            "sport": "cycling",
            "activities": [{"moving_time_min": -77, "external_provider": secret_marker}],
        }
    )
    async with db_session_factory() as db:
        await db.execute(
            text("UPDATE training_sessions SET payload = CAST(:payload AS jsonb) WHERE id = :id"),
            {"id": bad.session_id, "payload": bad_payload},
        )
        await db.commit()

    store = STORES("cycling")
    with caplog.at_level(logging.WARNING, logger="ai_trainer.adapters.cycling_activity_store"):
        async with db_session_factory() as db:
            assert await store.digests(db, athlete.user_id, []) == {}
            found = await store.digests(db, athlete.user_id, [valid.session_id, bad.session_id])

    assert list(found.keys()) == [valid.session_id]
    assert bad.session_id not in found
    assert len(caplog.records) == 1
    message = caplog.records[0].getMessage()
    assert str(bad.session_id) in message
    assert secret_marker not in message
    assert "-77" not in message


async def test_digests_excludes_other_users_sessions(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    """AC 5: digests() returns only the caller's own cycling sessions."""
    alice = await _athlete(db_session_factory, "cycling-digest-alice")
    bob = await _athlete(db_session_factory, "cycling-digest-bob")
    alice_ride = await _logged_ride(alice, "Alice 50 km", _cycling_draft({"moving_time_min": 90}))
    bob_ride = await _logged_ride(bob, "Bob 40 km", _cycling_draft({"moving_time_min": 75}))
    assert alice_ride.session_id is not None
    assert bob_ride.session_id is not None

    store = STORES("cycling")
    async with db_session_factory() as db:
        found = await store.digests(db, alice.user_id, [alice_ride.session_id, bob_ride.session_id])

    assert list(found.keys()) == [alice_ride.session_id]
    assert bob_ride.session_id not in found
