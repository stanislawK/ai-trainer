"""A confirmed gym log in the gym's own tables (ADR-0032, ticket #376): its entries and sets
are written in the confirm's transaction with the source row they came from, the session's
payload is `{}`, an added log appends after the session's entries and its undo takes only its
own, and nothing reaches another user's rows. Climbing and cycling keep their payload."""

import json
from collections.abc import Callable
from datetime import timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.exercise_repository import SqlAlchemyExerciseRepository
from ai_trainer.adapters.gym_backfill import SqlAlchemyGymBackfillStore
from ai_trainer.adapters.gym_session_reader import SqlAlchemyGymSessionReader
from ai_trainer.adapters.session_draft_repository import SqlAlchemySessionDraftRepository
from ai_trainer.adapters.training_session_repository import SqlAlchemyTrainingSessionRepository
from ai_trainer.application.drafts import edit_draft
from ai_trainer.application.gym_backfill import backfill_gym_sessions
from ai_trainer.domain.exercises import MAX_EXERCISE_NAME, ExerciseMeasure
from ai_trainer.domain.sports.base import extend_payload, withdraw_payload
from ai_trainer.domain.sports.climbing.payload import ClimbingPayload
from ai_trainer.domain.sports.cycling.payload import CyclingPayload
from ai_trainer.domain.sports.gym.extraction import GymExtraction
from ai_trainer.domain.sports.gym.machines import UnknownMachineError
from ai_trainer.domain.sports.gym.payload import GymPayload
from ai_trainer.domain.sports.gym.rows import recent_exercises
from ai_trainer.domain.sports.registry import default_sport_registry
from ai_trainer.domain.training import DraftNotFoundError, SessionDraft, StoredDraft
from ai_trainer.main import build_activity_stores
from ai_trainer.web.drafts import form_changes
from tests.activity_support import STORES
from tests.integration.test_session_continuity_repository import (
    _START,
    _Athlete,
    _athlete,
    _climb,
    _draft,
    _session,
    _session_count,
)

_LATER = _START + timedelta(minutes=5)


def _id(session_id: UUID | None) -> UUID:
    """A confirmed draft's session."""
    assert session_id is not None
    return session_id


def _gym(*activities: dict[str, Any]) -> SessionDraft:
    """A gym draft as its extraction writes it: code converts the load to kg."""
    payload = GymExtraction.model_validate(
        {"occurred_on": "2026-10-02", "date_source": "assumed_today", "activities": activities}
    ).to_payload()
    return _draft(payload.model_dump(mode="json"))


def _lift(name: str, sets: int, reps: int, original: str, value: float) -> dict[str, Any]:
    return {
        "name": name,
        "sets": sets,
        "reps": reps,
        "load": {"original": original, "value": value, "unit": "kg"},
    }


async def _logged(
    athlete: _Athlete,
    log: str,
    draft: SessionDraft,
    *,
    at: Any = _START,
    extends: UUID | None = None,
) -> StoredDraft:
    return await athlete.confirmed(
        await athlete.draft(log, at, draft, sport_id="gym", extends=extends)
    )


async def _entries(factory: Callable[[], AsyncSession], session_id: UUID | None) -> list[Any]:
    async with factory() as db:
        rows = await db.execute(
            text(
                "SELECT e.position, e.name_as_typed, e.measure, e.rir, e.per_side, e.implements,"
                " e.exercise_id, e.note, src.raw_text"
                " FROM gym_exercise_entries e"
                " JOIN training_session_sources src ON src.id = e.source_id"
                " WHERE e.session_id = :id ORDER BY e.position"
            ),
            {"id": session_id},
        )
        return [tuple(row) for row in rows.all()]


async def _sets(factory: Callable[[], AsyncSession], session_id: UUID | None) -> list[Any]:
    async with factory() as db:
        rows = await db.execute(
            text(
                "SELECT e.name_as_typed, s.set_no, s.reps, s.load_kg, s.load_original,"
                " s.duration_s, s.distance_m, s.band_id, s.band_label"
                " FROM gym_sets s JOIN gym_exercise_entries e ON e.id = s.entry_id"
                " WHERE e.session_id = :id ORDER BY e.position, s.set_no"
            ),
            {"id": session_id},
        )
        return [tuple(row) for row in rows.all()]


async def _gym_row_count(factory: Callable[[], AsyncSession], user_id: UUID) -> tuple[int, int]:
    async with factory() as db:
        entries = await db.scalar(
            text("SELECT count(*) FROM gym_exercise_entries WHERE user_id = :id"), {"id": user_id}
        )
        sets = await db.scalar(
            text("SELECT count(*) FROM gym_sets WHERE user_id = :id"), {"id": user_id}
        )
        return entries or 0, sets or 0


# --- AC: three sets of 8 at 45 kg, payload `{}` --------------------------------------------


async def test_confirming_bench_press_stores_three_sets_of_eight_at_45_kg_and_an_empty_payload(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    athlete = await _athlete(db_session_factory, "gym-bench")

    confirmed = await _logged(
        athlete, "Bench press 45kg 8 x3", _gym(_lift("Bench press", 3, 8, "45kg", 45))
    )

    assert (await _session(db_session_factory, confirmed.session_id)).payload == {}
    assert await _sets(db_session_factory, confirmed.session_id) == [
        ("Bench press", n, 8, Decimal("45.00"), "45kg", None, None, None, None) for n in (1, 2, 3)
    ]
    assert await _entries(db_session_factory, confirmed.session_id) == [
        (1, "Bench press", "load_reps", None, False, None, None, None, "Bench press 45kg 8 x3")
    ]


# --- AC: a value the message didn't give is NULL -------------------------------------------


async def test_a_gym_log_without_load_reps_or_rir_stores_null(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    athlete = await _athlete(db_session_factory, "gym-null")

    confirmed = await _logged(athlete, "4 sets of pull-ups", _gym({"name": "pull-ups", "sets": 4}))

    assert await _sets(db_session_factory, confirmed.session_id) == [
        ("pull-ups", n, None, None, None, None, None, None, None) for n in (1, 2, 3, 4)
    ]
    assert await _entries(db_session_factory, confirmed.session_id) == [
        (1, "pull-ups", "reps", None, False, None, None, None, "4 sets of pull-ups")
    ]


# --- AC: an added log appends after the session's entries ----------------------------------


async def test_a_log_added_to_a_gym_session_appends_its_entries_after_the_existing_ones(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    athlete = await _athlete(db_session_factory, "gym-append")
    first = await _logged(
        athlete,
        "Squat 100kg 5x5, RDL 80kg 3x8",
        _gym(_lift("Squat", 5, 5, "100kg", 100), _lift("RDL", 3, 8, "80kg", 80)),
    )

    added = await _logged(
        athlete,
        "then dips 3x10",
        _gym({"name": "Dips", "sets": 3, "reps": 10}),
        at=_LATER,
        extends=first.session_id,
    )

    assert added.session_id == first.session_id
    assert await _session_count(db_session_factory, athlete.user_id) == 1
    assert (await _session(db_session_factory, first.session_id)).payload == {}
    assert [
        (position, name, log)
        for position, name, *_, log in await _entries(db_session_factory, first.session_id)
    ] == [
        (1, "Squat", "Squat 100kg 5x5, RDL 80kg 3x8"),
        (2, "RDL", "Squat 100kg 5x5, RDL 80kg 3x8"),
        (3, "Dips", "then dips 3x10"),
    ]


async def test_a_log_added_to_a_session_from_before_the_tables_keeps_its_payload(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    """Owner-chosen at #376's plan gate (D4): the old v1 payload stays as it is (ADR-0022
    invariant 4) and the added log's rows start at 1; #377 backfills the earlier activities."""
    athlete = await _athlete(db_session_factory, "gym-pre-table")
    first = await _logged(athlete, "Squat 100kg 5x5", _gym(_lift("Squat", 5, 5, "100kg", 100)))
    v1 = await _from_before_the_tables(db_session_factory, first)

    await _logged(
        athlete,
        "then dips 3x10",
        _gym({"name": "Dips", "sets": 3, "reps": 10}),
        at=_LATER,
        extends=first.session_id,
    )

    assert (await _session(db_session_factory, first.session_id)).payload == v1
    assert [
        (position, name)
        for position, name, *_ in await _entries(db_session_factory, first.session_id)
    ] == [(1, "Dips")]


async def test_undoing_a_log_from_before_the_tables_takes_it_out_of_the_old_payload(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    """Found by #376's code review: with no rows to delete, the log's exercises leave the v1
    payload as before #376, so #377's backfill doesn't bring them back."""
    athlete = await _athlete(db_session_factory, "gym-pre-table-undo")
    first = await _logged(athlete, "Squat 100kg 5x5", _gym(_lift("Squat", 5, 5, "100kg", 100)))
    added = await _logged(
        athlete,
        "then dips 3x10",
        _gym({"name": "Dips", "sets": 3, "reps": 10}),
        at=_LATER,
        extends=first.session_id,
    )
    await _from_before_the_tables(db_session_factory, first, added)

    await athlete.drafts.undo(athlete.user_id, added.id, undone_at=_LATER)

    assert (await _session(db_session_factory, first.session_id)).payload == {
        "sport": "gym",
        "activities": first.draft.payload["activities"],
    }


async def test_undoing_the_last_old_log_of_a_session_with_rows_leaves_an_empty_payload(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    athlete = await _athlete(db_session_factory, "gym-pre-table-last")
    first = await _logged(athlete, "Squat 100kg 5x5", _gym(_lift("Squat", 5, 5, "100kg", 100)))
    await _from_before_the_tables(db_session_factory, first)
    await _logged(
        athlete,
        "then dips 3x10",
        _gym({"name": "Dips", "sets": 3, "reps": 10}),
        at=_LATER,
        extends=first.session_id,
    )

    await athlete.drafts.undo(athlete.user_id, first.id, undone_at=_LATER)

    assert (await _session(db_session_factory, first.session_id)).payload == {}
    assert [name for _, name, *_ in await _entries(db_session_factory, first.session_id)] == [
        "Dips"
    ]


def _activities_of(log: StoredDraft) -> list[Any]:
    activities = log.draft.payload["activities"]
    assert isinstance(activities, list)
    return activities


async def _from_before_the_tables(
    factory: Callable[[], AsyncSession], *logs: StoredDraft
) -> dict[str, Any]:
    """The logs' session as confirms before #376 left it: a v1 payload holding their
    activities, and no rows."""
    session_id = logs[0].session_id
    v1 = {
        "sport": "gym",
        "activities": [activity for log in logs for activity in _activities_of(log)],
    }
    async with factory() as db:
        await db.execute(
            text("DELETE FROM gym_exercise_entries WHERE session_id = :id"), {"id": session_id}
        )
        await db.execute(
            text("UPDATE training_sessions SET payload = CAST(:payload AS jsonb) WHERE id = :id"),
            {"payload": json.dumps(v1), "id": session_id},
        )
        await db.commit()
    return v1


# --- AC: undo takes only its own entries; the last undo removes the session ----------------


async def test_undoing_an_added_gym_log_removes_only_its_entries(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    athlete = await _athlete(db_session_factory, "gym-undo-added")
    first = await _logged(athlete, "Squat 100kg 5x5", _gym(_lift("Squat", 5, 5, "100kg", 100)))
    # The same exercise again: only this log's entry goes, by its source, not by its name.
    added = await _logged(
        athlete,
        "and squat 100kg 5x5 again",
        _gym(_lift("Squat", 5, 5, "100kg", 100)),
        at=_LATER,
        extends=first.session_id,
    )

    undone = await athlete.drafts.undo(athlete.user_id, added.id, undone_at=_LATER)

    assert undone.session_id is None
    assert [
        (position, name, log)
        for position, name, *_, log in await _entries(db_session_factory, first.session_id)
    ] == [(1, "Squat", "Squat 100kg 5x5")]
    assert await _gym_row_count(db_session_factory, athlete.user_id) == (1, 5)
    assert (await _session(db_session_factory, first.session_id)).payload == {}


async def test_undoing_the_last_gym_log_removes_the_session_and_its_rows(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    athlete = await _athlete(db_session_factory, "gym-undo-last")
    first = await _logged(athlete, "Squat 100kg 5x5", _gym(_lift("Squat", 5, 5, "100kg", 100)))
    added = await _logged(
        athlete,
        "then dips 3x10",
        _gym({"name": "Dips", "sets": 3, "reps": 10}),
        at=_LATER,
        extends=first.session_id,
    )
    await athlete.drafts.undo(athlete.user_id, added.id, undone_at=_LATER)

    await athlete.drafts.undo(athlete.user_id, first.id, undone_at=_LATER)

    assert await _session(db_session_factory, first.session_id) is None
    assert await _gym_row_count(db_session_factory, athlete.user_id) == (0, 0)


async def test_undo_of_a_log_added_before_the_backfill_removes_only_its_entries_latest_first(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    """ADR-0032: a backfilled row has no source, so the undo takes the log's activities out by
    name as typed, the latest match first, as `withdraw_payload` does; the other logs' stay."""
    athlete = await _athlete(db_session_factory, "gym-backfilled-undo")
    first = await _logged(
        athlete,
        "Squat 100kg 5x5, dips 3x10",
        _gym(_lift("Squat", 5, 5, "100kg", 100), {"name": "Dips", "sets": 3, "reps": 10}),
    )
    added = await _logged(
        athlete,
        "and dips 3x10 again",
        _gym({"name": "Dips", "sets": 3, "reps": 10}),
        at=_LATER,
        extends=first.session_id,
    )
    await _from_before_the_tables(db_session_factory, first, added)
    await backfill_gym_sessions(store=SqlAlchemyGymBackfillStore(db_session_factory))

    await athlete.drafts.undo(athlete.user_id, added.id, undone_at=_LATER)

    async with db_session_factory() as db:
        rows = await db.execute(
            text(
                "SELECT position, name_as_typed, source_id FROM gym_exercise_entries"
                " WHERE session_id = :id ORDER BY position"
            ),
            {"id": first.session_id},
        )
        assert [tuple(row) for row in rows.all()] == [(1, "Squat", None), (2, "Dips", None)]
    assert await _gym_row_count(db_session_factory, athlete.user_id) == (2, 8)
    assert [
        activity.name_as_typed
        for activity in GymPayload.model_validate(
            (await _session(db_session_factory, first.session_id)).payload
        ).activities
    ] == ["Squat", "Dips"]


# --- AC: climbing and cycling as before ----------------------------------------------------


_PAYLOAD_TYPES: dict[str, type[BaseModel]] = {
    "climbing": ClimbingPayload,
    "cycling": CyclingPayload,
}


def _ride(km: int) -> dict[str, Any]:
    distance = {"original": f"{km} km", "value": km, "unit": "km", "km": km}
    return {"sport": "cycling", "activities": [{"distance": distance}]}


@pytest.mark.parametrize(
    ("sport_id", "first", "second"),
    [("climbing", _climb("6b"), _climb("6c")), ("cycling", _ride(40), _ride(12))],
    ids=["climbing", "cycling"],
)
async def test_climbing_and_cycling_still_keep_their_activities_in_the_payload(
    db_session_factory: Callable[[], AsyncSession],
    sport_id: str,
    first: dict[str, Any],
    second: dict[str, Any],
) -> None:
    athlete = await _athlete(db_session_factory, f"payload-{sport_id}")
    logged = await athlete.confirmed(
        await athlete.draft("first", _START, _draft(first), sport_id=sport_id)
    )
    alone = (await _session(db_session_factory, logged.session_id)).payload
    added = await athlete.confirmed(
        await athlete.draft(
            "second", _LATER, _draft(second), sport_id=sport_id, extends=logged.session_id
        )
    )
    both = (await _session(db_session_factory, logged.session_id)).payload

    await athlete.drafts.undo(athlete.user_id, added.id, undone_at=_LATER)
    after_undo = (await _session(db_session_factory, logged.session_id)).payload
    await athlete.drafts.undo(athlete.user_id, logged.id, undone_at=_LATER)

    # As before #376: an addition and its undo go through the sport's payload model (#165);
    # climbing also rereads grades against the session's gym on confirm (#974).
    payload_type = _PAYLOAD_TYPES[sport_id]
    expected_first = (
        payload_type.model_validate(first).model_dump(mode="json")
        if sport_id == "climbing"
        else first
    )
    assert alone == expected_first
    assert both == extend_payload(payload_type, first, second).model_dump(mode="json")
    assert after_undo == withdraw_payload(payload_type, both, second).model_dump(mode="json")
    assert await _session(db_session_factory, logged.session_id) is None
    assert await _gym_row_count(db_session_factory, athlete.user_id) == (0, 0)


# --- the extraction's recent exercises read the rows ---------------------------------------


async def test_the_extractions_recent_exercises_read_the_rows(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    athlete = await _athlete(db_session_factory, "gym-recent")
    await _logged(
        athlete,
        "Deadlift 315 lb 3x5, pull-ups",
        _gym(
            {
                "name": "Deadlift",
                "sets": 3,
                "reps": 5,
                "load": {"original": "315 lb", "value": 315, "unit": "lb"},
            },
            {"name": "pull-ups", "sets": 3},
        ),
    )
    sessions = SqlAlchemyTrainingSessionRepository(db_session_factory, stores=STORES)

    payloads = await sessions.recent_payloads(athlete.user_id, "gym", 5)

    assert recent_exercises(payloads) == ("Deadlift (lb)", "pull-ups")


# --- AC: another user's rows are unreachable -----------------------------------------------


async def test_recent_gym_exercises_read_only_the_users_rows(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    owner = await _athlete(db_session_factory, "gym-recent-owner")
    stranger = await _athlete(db_session_factory, "gym-recent-stranger")
    theirs = await _logged(owner, "Squat 100kg 5x5", _gym(_lift("Squat", 5, 5, "100kg", 100)))
    sessions = SqlAlchemyTrainingSessionRepository(db_session_factory, stores=STORES)

    assert await sessions.recent_payloads(stranger.user_id, "gym", 5) == []
    async with db_session_factory() as db:
        assert await STORES("gym").recent(db, stranger.user_id, [_id(theirs.session_id)]) == [
            {"activities": []}
        ]


async def test_undoing_another_users_gym_log_changes_none_of_their_rows(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    owner = await _athlete(db_session_factory, "gym-undo-owner")
    stranger = await _athlete(db_session_factory, "gym-undo-stranger")
    theirs = await _logged(owner, "Squat 100kg 5x5", _gym(_lift("Squat", 5, 5, "100kg", 100)))

    with pytest.raises(DraftNotFoundError):
        await stranger.drafts.undo(stranger.user_id, theirs.id, undone_at=_LATER)

    assert await _gym_row_count(db_session_factory, owner.user_id) == (1, 5)


_STRANGERS_ENTRY = text(
    "INSERT INTO gym_exercise_entries"
    " (id, user_id, session_id, source_id, position, name_as_typed, measure)"
    " VALUES (:id, :user_id, :session_id, :source_id, 99, 'Squat', 'reps')"
)
_SET = text(
    "INSERT INTO gym_sets (id, user_id, entry_id, set_no, band_id)"
    " VALUES (:id, :user_id, :entry_id, 9, :band_id)"
)


async def _source_of(factory: Callable[[], AsyncSession], session_id: UUID | None) -> UUID:
    async with factory() as db:
        source_id = await db.scalar(
            text("SELECT id FROM training_session_sources WHERE session_id = :id"),
            {"id": session_id},
        )
        assert isinstance(source_id, UUID)
        return source_id


@pytest.mark.parametrize("reference", ["session", "source", "entry", "band"])
async def test_gym_rows_cannot_reference_another_users_session_source_entry_or_band(
    db_session_factory: Callable[[], AsyncSession], reference: str
) -> None:
    owner = await _athlete(db_session_factory, f"gym-fk-owner-{reference}")
    stranger = await _athlete(db_session_factory, f"gym-fk-stranger-{reference}")
    theirs = await _logged(owner, "Squat 100kg 5x5", _gym(_lift("Squat", 5, 5, "100kg", 100)))
    mine = await _logged(stranger, "Dips 3x10", _gym({"name": "Dips", "sets": 3, "reps": 10}))
    their_source = await _source_of(db_session_factory, theirs.session_id)
    my_source = await _source_of(db_session_factory, mine.session_id)
    async with db_session_factory() as db:
        their_entry = await db.scalar(
            text("SELECT id FROM gym_exercise_entries WHERE session_id = :id"),
            {"id": theirs.session_id},
        )
        their_band = uuid4()
        await db.execute(
            text("INSERT INTO athlete_bands (id, user_id, label) VALUES (:id, :user_id, 'red')"),
            {"id": their_band, "user_id": owner.user_id},
        )
        await db.commit()

        my_entry = await db.scalar(
            text("SELECT id FROM gym_exercise_entries WHERE session_id = :id"),
            {"id": mine.session_id},
        )
    # The stranger's own row, with one reference pointing at the owner's.
    entry = {
        "id": uuid4(),
        "user_id": stranger.user_id,
        "session_id": theirs.session_id if reference == "session" else mine.session_id,
        "source_id": their_source if reference == "source" else my_source,
    }
    gym_set = {
        "id": uuid4(),
        "user_id": stranger.user_id,
        "entry_id": their_entry if reference == "entry" else my_entry,
        "band_id": their_band if reference == "band" else None,
    }
    statement, params = (
        (_STRANGERS_ENTRY, entry) if reference in ("session", "source") else (_SET, gym_set)
    )

    async with db_session_factory() as db:
        with pytest.raises(IntegrityError):
            await db.execute(statement, params)


# --- #395: measures and bands (B38, B39) ----------------------------------------------------


def _band(label: str) -> dict[str, Any]:
    return {"name": "rows", "sets": 3, "reps": 10, "band": label}


async def _bands(factory: Callable[[], AsyncSession], user_id: UUID) -> list[Any]:
    async with factory() as db:
        rows = await db.execute(
            text("SELECT id, label, rank FROM athlete_bands WHERE user_id = :id ORDER BY label"),
            {"id": user_id},
        )
        return [tuple(row) for row in rows.all()]


async def test_plank_stores_measure_time_and_three_sets_of_45_s(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    athlete = await _athlete(db_session_factory, "gym-plank")

    confirmed = await _logged(
        athlete,
        "plank 3x45s",
        _gym({"name": "plank", "sets": 3, "duration": {"value": 45, "unit": "s"}}),
    )

    assert await _entries(db_session_factory, confirmed.session_id) == [
        (1, "plank", "time", None, False, None, None, None, "plank 3x45s")
    ]
    assert await _sets(db_session_factory, confirmed.session_id) == [
        ("plank", n, None, None, None, 45, None, None, None) for n in (1, 2, 3)
    ]


async def test_a_distance_in_km_stores_metres(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    athlete = await _athlete(db_session_factory, "gym-distance")

    confirmed = await _logged(
        athlete,
        "wiosla 1,5 km",
        _gym({"name": "wiosla", "distance": {"value": 1.5, "unit": "km"}}),
    )

    assert await _entries(db_session_factory, confirmed.session_id) == [
        (1, "wiosla", "distance", None, False, None, None, None, "wiosla 1,5 km")
    ]
    assert await _sets(db_session_factory, confirmed.session_id) == [
        ("wiosla", 1, None, None, None, None, Decimal("1500.0"), None, None)
    ]


async def test_each_side_stores_per_side(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    athlete = await _athlete(db_session_factory, "gym-side")

    confirmed = await _logged(
        athlete,
        "lunges 12 each side",
        _gym({"name": "lunges", "reps": 12, "per_side": True}),
    )

    assert await _entries(db_session_factory, confirmed.session_id) == [
        (1, "lunges", "reps", None, True, None, None, None, "lunges 12 each side")
    ]
    assert await _sets(db_session_factory, confirmed.session_id) == [
        ("lunges", 1, 12, None, None, None, None, None, None)
    ]


async def test_two_dumbbells_store_implements_2_and_6_kg(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    athlete = await _athlete(db_session_factory, "gym-implements")

    confirmed = await _logged(
        athlete,
        "curls two dumbbells 6 kg each",
        _gym(
            {
                "name": "curls",
                "implements": 2,
                "load": {"original": "6 kg", "value": 6, "unit": "kg"},
            }
        ),
    )

    assert await _entries(db_session_factory, confirmed.session_id) == [
        (1, "curls", "load_reps", None, False, 2, None, None, "curls two dumbbells 6 kg each")
    ]
    assert await _sets(db_session_factory, confirmed.session_id) == [
        ("curls", 1, None, Decimal("6.00"), "6 kg", None, None, None, None)
    ]


async def test_red_band_stores_label_and_is_the_first_band_at_rank_1(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    athlete = await _athlete(db_session_factory, "gym-band")

    confirmed = await _logged(athlete, "red band rows 3x10", _gym(_band("red")))

    ((band_id, label, rank),) = await _bands(db_session_factory, athlete.user_id)
    assert (label, rank) == ("red", 1)
    assert await _entries(db_session_factory, confirmed.session_id) == [
        (1, "rows", "band_reps", None, False, None, None, None, "red band rows 3x10")
    ]
    assert await _sets(db_session_factory, confirmed.session_id) == [
        ("rows", n, 10, None, None, None, None, band_id, "red") for n in (1, 2, 3)
    ]


async def test_known_band_keeps_its_rank_and_label(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    athlete = await _athlete(db_session_factory, "gym-known-band")
    await _logged(athlete, "red band rows 3x10", _gym(_band("Czerwona")))
    async with db_session_factory() as db:
        await db.execute(
            text("UPDATE athlete_bands SET rank = 1 WHERE user_id = :id"),
            {"id": athlete.user_id},
        )
        await db.commit()

    confirmed = await _logged(athlete, "czerwona guma 3x10", _gym(_band(" czerwona ")), at=_LATER)

    ((band_id, label, rank),) = await _bands(db_session_factory, athlete.user_id)
    assert (label, rank) == ("Czerwona", 1)
    assert (await _sets(db_session_factory, confirmed.session_id))[-1][-2:] == (
        band_id,
        "czerwona",
    )


async def test_two_bands_in_one_log_are_two_bands(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    athlete = await _athlete(db_session_factory, "gym-two-bands")

    await _logged(athlete, "bands", _gym(_band("red"), _band("black")))

    assert [row[1:] for row in await _bands(db_session_factory, athlete.user_id)] == [
        ("black", None),
        ("red", 1),
    ]


async def test_same_colour_for_another_athlete_is_their_own_band(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    athlete = await _athlete(db_session_factory, "gym-band-a")
    other = await _athlete(db_session_factory, "gym-band-b")

    await _logged(athlete, "red band rows 3x10", _gym(_band("red")))
    confirmed = await _logged(other, "red band rows 3x10", _gym(_band("red")))

    ((own_id, _, _),) = await _bands(db_session_factory, athlete.user_id)
    ((other_id, _, _),) = await _bands(db_session_factory, other.user_id)
    assert own_id != other_id
    assert (await _sets(db_session_factory, confirmed.session_id))[0][-2] == other_id


async def test_four_sets_without_reps_store_four_empty_sets(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    athlete = await _athlete(db_session_factory, "gym-four-sets")

    confirmed = await _logged(athlete, "4 sets rows", _gym({"name": "rows", "sets": 4}))

    assert await _sets(db_session_factory, confirmed.session_id) == [
        ("rows", n, None, None, None, None, None, None, None) for n in (1, 2, 3, 4)
    ]


async def test_v1_draft_confirms_to_the_same_rows(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    athlete = await _athlete(db_session_factory, "gym-v1")
    v1: dict[str, Any] = {
        "sport": "gym",
        "activities": [
            {
                "name": "Bench press",
                "sets": 2,
                "reps": 8,
                "load": {"original": "45kg", "value": 45, "unit": "kg", "kg": 45},
                "rir": 1,
            },
            {"name": "dips", "sets": None, "reps": 12, "load": None, "rir": None},
        ],
    }

    confirmed = await _logged(athlete, "v1 log", _draft(v1))

    assert await _entries(db_session_factory, confirmed.session_id) == [
        (1, "Bench press", "load_reps", 1, False, None, None, None, "v1 log"),
        (2, "dips", "reps", None, False, None, None, None, "v1 log"),
    ]
    assert await _sets(db_session_factory, confirmed.session_id) == [
        ("Bench press", 1, 8, Decimal("45.00"), "45kg", None, None, None, None),
        ("Bench press", 2, 8, Decimal("45.00"), "45kg", None, None, None, None),
        ("dips", 1, 12, None, None, None, None, None, None),
    ]


async def test_undoing_a_log_keeps_the_band_it_added(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    athlete = await _athlete(db_session_factory, "gym-band-undo")
    confirmed = await _logged(athlete, "red band rows 3x10", _gym(_band("red")))

    await athlete.drafts.undo(athlete.user_id, confirmed.id, undone_at=_LATER)

    assert [row[1:] for row in await _bands(db_session_factory, athlete.user_id)] == [("red", 1)]


async def test_two_spellings_of_one_band_in_a_log_are_one_band(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    athlete = await _athlete(db_session_factory, "gym-band-spellings")

    confirmed = await _logged(athlete, "bands", _gym(_band("Red"), _band("red")))

    ((band_id, _, rank),) = await _bands(db_session_factory, athlete.user_id)
    assert rank == 1
    rows = await _sets(db_session_factory, confirmed.session_id)
    assert {row[-2] for row in rows} == {band_id}
    assert {row[-1] for row in rows} == {"Red", "red"}


def _settled(exercise_id: UUID, *names: str) -> SessionDraft:
    """A gym draft whose exercises the athlete settled as `exercise_id` on its card."""
    payload = GymPayload.model_validate(
        _gym(*[_lift(name, 3, 8, "60kg", 60) for name in names]).payload
    )
    for exercise in payload.activities:
        exercise.exercise_id = exercise_id
    return _draft(payload.model_dump(mode="json"))


async def _custom(athlete: _Athlete, factory: Callable[[], AsyncSession], name: str) -> UUID:
    created = await SqlAlchemyExerciseRepository(factory).create_custom(
        athlete.user_id, sport_id="gym", name=name, default_measure=ExerciseMeasure.LOAD_REPS
    )
    return created.id


async def _linked(factory: Callable[[], AsyncSession], user_id: UUID) -> dict[str, UUID | None]:
    async with factory() as db:
        rows = await db.execute(
            text("SELECT name_as_typed, exercise_id FROM gym_exercise_entries WHERE user_id = :id"),
            {"id": user_id},
        )
        return {name: exercise_id for name, exercise_id in rows}


async def test_settling_a_typed_only_name_links_its_earlier_entries(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    athlete = await _athlete(db_session_factory, "gym-link")
    exercise_id = await _custom(athlete, db_session_factory, "Bench")
    await _logged(
        athlete,
        "old log",
        _gym(_lift("Bench  PRESS", 3, 8, "50kg", 50), _lift("row", 3, 8, "40kg", 40)),
    )

    await _logged(athlete, "new log", _settled(exercise_id, "bench press"), at=_LATER)

    assert await _linked(db_session_factory, athlete.user_id) == {
        "Bench  PRESS": exercise_id,
        "bench press": exercise_id,
        "row": None,
    }


async def test_settling_a_name_never_links_another_athletes_entries(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    athlete = await _athlete(db_session_factory, "gym-link-owner")
    other = await _athlete(db_session_factory, "gym-link-other")
    exercise_id = await _custom(athlete, db_session_factory, "Bench")
    await _logged(other, "their log", _gym(_lift("bench press", 3, 8, "50kg", 50)))

    await _logged(athlete, "new log", _settled(exercise_id, "bench press"))

    assert await _linked(db_session_factory, other.user_id) == {"bench press": None}
    assert await SqlAlchemyExerciseRepository(db_session_factory).user_aliases(other.user_id) == []


async def test_a_typed_only_entry_whose_name_has_an_alias_is_linked_at_confirm(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    """A rename on the edit form asks nothing, so a known name still finds its exercise."""
    athlete = await _athlete(db_session_factory, "gym-link-rename")
    exercise_id = await _custom(athlete, db_session_factory, "Bench")
    await SqlAlchemyExerciseRepository(db_session_factory).add_user_alias(
        athlete.user_id, exercise_id, "bench press"
    )

    await _logged(athlete, "renamed", _gym(_lift("Bench Press", 3, 8, "50kg", 50)))

    assert await _linked(db_session_factory, athlete.user_id) == {"Bench Press": exercise_id}


async def test_a_name_past_the_alias_limit_is_stored_typed_only(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    athlete = await _athlete(db_session_factory, "gym-long-name")
    name = "x" * (MAX_EXERCISE_NAME + 1)
    payload = GymPayload.model_validate(_gym(_lift(name, 3, 8, "50kg", 50)).payload)
    payload.activities[0].keep_name = True

    await _logged(athlete, "long", _draft(payload.model_dump(mode="json")))

    assert await _linked(db_session_factory, athlete.user_id) == {name: None}
    assert (
        await SqlAlchemyExerciseRepository(db_session_factory).user_aliases(athlete.user_id) == []
    )


# --- #398: the edit form's set-by-set shape reaches the rows -------------------------------


def _set_form(exercise: int, sets: list[dict[str, str]]) -> dict[str, str]:
    """What the edit form posts for each set of one exercise, every field of every row."""
    blank = {"reps": "", "load": "", "duration": "", "distance": "", "band": ""}
    return {
        f"activities.{exercise}.sets.{number}.{field}": value
        for number, values in enumerate(sets)
        for field, value in {**blank, **values}.items()
    }


async def test_confirming_a_pyramid_with_one_set_edited_changes_only_that_sets_row(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    athlete = await _athlete(db_session_factory, "gym-edit-pyramid")
    pyramid = [
        {"reps": reps, "load": {"original": f"{kg}", "value": kg, "unit": "kg", "kg": kg}}
        for reps, kg in ((10, 60), (8, 70), (6, 80))
    ]
    draft = await athlete.draft(
        "bench 10 @ 60, 8 @ 70, 6 @ 80",
        _START,
        _draft(
            {
                "sport": "gym",
                "activities": [{"name_as_typed": "bench", "measure": "load_reps", "sets": pyramid}],
            }
        ),
        sport_id="gym",
    )
    posted = {
        "activities.0.name": "bench",
        "activities.0.rir": "",
        **_set_form(
            0,
            [
                {"reps": "10", "load": "60"},
                {"reps": "7", "load": "72.5"},
                {"reps": "6", "load": "80"},
            ],
        ),
    }

    await edit_draft(
        athlete.user_id,
        draft.id,
        form_changes(posted.items()),
        drafts=athlete.drafts,
        sports=default_sport_registry(),
    )
    confirmed = await athlete.confirmed(draft)

    assert await _sets(db_session_factory, confirmed.session_id) == [
        ("bench", 1, 10, Decimal("60.00"), "60", None, None, None, None),
        ("bench", 2, 7, Decimal("72.50"), "72.5 kg", None, None, None, None),
        ("bench", 3, 6, Decimal("80.00"), "80", None, None, None, None),
    ]


async def test_confirming_a_cleared_value_stores_null(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    athlete = await _athlete(db_session_factory, "gym-edit-clear")
    plank = {
        "name_as_typed": "plank",
        "measure": "time",
        "sets": [{"duration_s": 45}, {"duration_s": 45}],
    }
    draft = await athlete.draft(
        "plank 2x45s", _START, _draft({"sport": "gym", "activities": [plank]}), sport_id="gym"
    )
    posted = {
        "activities.0.name": "plank",
        **_set_form(0, [{"duration": "45"}, {}]),
    }

    await edit_draft(
        athlete.user_id,
        draft.id,
        form_changes(posted.items()),
        drafts=athlete.drafts,
        sports=default_sport_registry(),
    )
    confirmed = await athlete.confirmed(draft)

    assert await _sets(db_session_factory, confirmed.session_id) == [
        ("plank", 1, None, None, None, 45, None, None, None),
        ("plank", 2, None, None, None, None, None, None, None),
    ]


# --- AC #630: a machine's incline, level and watts ------------------------------------------


async def _settings(factory: Callable[[], AsyncSession], session_id: UUID | None) -> list[Any]:
    async with factory() as db:
        rows = await db.execute(
            text(
                "SELECT e.name_as_typed, s.set_no, s.duration_s, s.incline_pct, s.machine_level,"
                " s.watts FROM gym_sets s JOIN gym_exercise_entries e ON e.id = s.entry_id"
                " WHERE e.session_id = :id ORDER BY e.position, s.set_no"
            ),
            {"id": session_id},
        )
        return [tuple(row) for row in rows.all()]


async def test_confirm_writes_machine_settings_to_gym_sets(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    """Incline 5 entered on a treadmill set reaches `gym_sets` on confirm (B44, #630)."""
    athlete = await _athlete(db_session_factory, "gym-incline")
    treadmill = {"name_as_typed": "treadmill", "measure": "time", "sets": [{"duration_s": 1200}]}
    draft = await athlete.draft(
        "treadmill 20 min", _START, _draft({"sport": "gym", "activities": [treadmill]}),
        sport_id="gym",
    )  # fmt: skip
    posted = {
        "activities.0.name": "treadmill",
        **_set_form(0, [{"duration": "1200", "incline": "5"}]),
    }

    await edit_draft(
        athlete.user_id,
        draft.id,
        form_changes(posted.items()),
        drafts=athlete.drafts,
        sports=default_sport_registry(),
    )
    confirmed = await athlete.confirmed(draft)

    assert await _settings(db_session_factory, confirmed.session_id) == [
        ("treadmill", 1, 1200, Decimal("5.0"), None, None)
    ]


async def test_level_and_watts_round_trip_through_confirm_and_read(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    athlete = await _athlete(db_session_factory, "gym-watts")
    bike = {
        "name_as_typed": "bike",
        "measure": "time",
        "sets": [{"duration_s": 1800, "watts": 150, "machine_level": 6, "incline_pct": -2.5}],
    }

    confirmed = await _logged(
        athlete, "bike 30 min", _draft({"sport": "gym", "activities": [bike]})
    )
    stored = await SqlAlchemyGymSessionReader(db_session_factory).get_session(
        athlete.user_id, _id(confirmed.session_id)
    )

    assert await _settings(db_session_factory, confirmed.session_id) == [
        ("bike", 1, 1800, Decimal("-2.5"), 6, 150)
    ]
    assert stored is not None
    (gym_set,) = stored.exercises[0].sets
    assert (gym_set.watts, gym_set.machine_level, gym_set.incline_pct) == (150, 6, -2.5)


async def test_a_v5_draft_confirms_with_null_machine_settings(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    """A draft written before machine settings (v5, no such keys) confirms to the rows it gave
    before, with every setting NULL."""
    athlete = await _athlete(db_session_factory, "gym-v5")
    v5 = {
        "sport": "gym",
        "activities": [
            {
                "exercise_id": None,
                "keep_name": False,
                "jev_pick": False,
                "candidate_scores": {},
                "name_as_typed": "treadmill",
                "measure": "time",
                "per_side": False,
                "implements": None,
                "rir": None,
                "sets": [
                    {
                        "reps": None,
                        "load": None,
                        "duration_s": 1200,
                        "distance_m": None,
                        "band_label": None,
                    }
                ],
            }
        ],
    }

    confirmed = await _logged(athlete, "v5 log", _draft(v5))

    assert await _entries(db_session_factory, confirmed.session_id) == [
        (1, "treadmill", "time", None, False, None, None, None, "v5 log")
    ]
    assert await _settings(db_session_factory, confirmed.session_id) == [
        ("treadmill", 1, 1200, None, None, None)
    ]


# --- #632: circuits (B43, ADR-0032 #618 and #632 amendments) --------------------------------


def circuit_draft(*activities: dict[str, Any]) -> SessionDraft:
    return _draft({"sport": "gym", "activities": list(activities)})


def in_circuit(name: str, circuit: int, *reps: int) -> dict[str, Any]:
    """One exercise of a circuit, one set per round."""
    return {
        "name_as_typed": name,
        "measure": "reps",
        "circuit": circuit,
        "rounds": len(reps),
        "sets": [{"reps": n} for n in reps],
    }


async def _circuits(factory: Callable[[], AsyncSession], session_id: UUID | None) -> list[Any]:
    async with factory() as db:
        rows = await db.execute(
            text(
                "SELECT e.position, e.name_as_typed, e.circuit, e.rounds, count(s.id)"
                " FROM gym_exercise_entries e JOIN gym_sets s ON s.entry_id = e.id"
                " WHERE e.session_id = :id GROUP BY e.id ORDER BY e.position"
            ),
            {"id": session_id},
        )
        return [tuple(row) for row in rows.all()]


async def test_a_circuit_saves_its_circuit_rounds_and_one_set_per_round(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    athlete = await _athlete(db_session_factory, "gym-circuit")

    confirmed = await _logged(
        athlete,
        "3 rounds: 10 burpees, 15 squats",
        circuit_draft(in_circuit("burpees", 1, 10, 10, 10), in_circuit("squats", 1, 15, 15, 15)),
    )

    assert await _circuits(db_session_factory, confirmed.session_id) == [
        (1, "burpees", 1, 3, 3),
        (2, "squats", 1, 3, 3),
    ]
    stored = await SqlAlchemyGymSessionReader(db_session_factory).get_session(
        athlete.user_id, _id(confirmed.session_id)
    )
    assert stored is not None
    assert [(e.circuit, e.rounds, len(e.sets)) for e in stored.exercises] == [(1, 3, 3)] * 2


async def test_plain_entry_saves_with_no_circuit(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    """An entry outside any circuit saves as before, beside a circuit, with both columns NULL."""
    athlete = await _athlete(db_session_factory, "gym-plain")
    plank = {"name_as_typed": "plank", "measure": "time", "sets": [{"duration_s": 45}] * 2}

    confirmed = await _logged(
        athlete, "plank, then 2 rounds", circuit_draft(plank, in_circuit("burpees", 1, 10, 8))
    )

    assert await _circuits(db_session_factory, confirmed.session_id) == [
        (1, "plank", None, None, 2),
        (2, "burpees", 1, 2, 2),
    ]


async def test_added_log_renumbers_circuits_after_session_max(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    """Each log numbers its circuits from 1; one added to a session (B16) takes numbers after
    the session's highest, so two logs' circuits never merge."""
    athlete = await _athlete(db_session_factory, "gym-circuit-add")
    first = await _logged(
        athlete,
        "2 rounds burpees, squats",
        circuit_draft(in_circuit("burpees", 1, 10, 10), in_circuit("squats", 1, 15, 15)),
    )

    await _logged(
        athlete,
        "then 3 rounds rows, then 2 rounds of lunges",
        circuit_draft(in_circuit("row", 1, 5, 5, 5), in_circuit("lunges", 2, 8, 8)),
        at=_LATER,
        extends=first.session_id,
    )

    assert await _circuits(db_session_factory, first.session_id) == [
        (1, "burpees", 1, 2, 2),
        (2, "squats", 1, 2, 2),
        (3, "row", 2, 3, 3),
        (4, "lunges", 3, 2, 2),
    ]


async def test_a_v6_draft_confirms_with_no_circuit(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    """A draft written before circuits (v6, no such keys) confirms to the rows it gave before."""
    athlete = await _athlete(db_session_factory, "gym-v6-circuit")
    v6 = {
        "sport": "gym",
        "activities": [
            {
                "exercise_id": None,
                "keep_name": False,
                "jev_pick": False,
                "candidate_scores": {},
                "name_as_typed": "squat",
                "measure": "reps",
                "per_side": False,
                "implements": None,
                "rir": None,
                "sets": [{"reps": 10, "load": None, "duration_s": None, "distance_m": None}],
            }
        ],
    }

    confirmed = await _logged(athlete, "v6 log", _draft(v6))

    assert await _entries(db_session_factory, confirmed.session_id) == [
        (1, "squat", "reps", None, False, None, None, None, "v6 log")
    ]
    assert await _circuits(db_session_factory, confirmed.session_id) == [
        (1, "squat", None, None, 1)
    ]


# --- The athlete's machines on confirm (ADR-0037, ticket #676) ------------------------------

_USED_AT = _START + timedelta(days=3)
_LEG_PRESS = {"label": "Leg press", "kind": "leg press", "brand": "Technogym", "model": None}


class _UsedClock:
    def now(self) -> Any:
        return _USED_AT


def _on_machine(name: str, **machine: Any) -> dict[str, Any]:
    return {
        "name_as_typed": name,
        "measure": "load_reps",
        "sets": [
            {"reps": 10, "load": {"original": "100kg", "value": 100, "unit": "kg", "kg": 100}}
        ],
        **machine,
    }


def _machine_draft(*activities: dict[str, Any]) -> SessionDraft:
    return _draft(GymPayload.model_validate({"activities": activities}).model_dump(mode="json"))


async def _machine_athlete(factory: Callable[[], AsyncSession], sub: str) -> _Athlete:
    """An athlete whose confirms read a frozen clock for `last_used_at` (ADR-0014)."""
    athlete = await _athlete(factory, sub)
    athlete.drafts = SqlAlchemySessionDraftRepository(
        factory, stores=build_activity_stores(default_sport_registry(), clock=_UsedClock())
    )
    return athlete


async def _machines(factory: Callable[[], AsyncSession], user_id: UUID) -> list[Any]:
    async with factory() as db:
        rows = await db.execute(
            text(
                "SELECT id, label, kind, brand, model, description, last_used_at, updated_at"
                " FROM athlete_machines WHERE user_id = :id ORDER BY created_at, label"
            ),
            {"id": user_id},
        )
        return [tuple(row) for row in rows.all()]


async def _links(factory: Callable[[], AsyncSession], user_id: UUID) -> list[Any]:
    async with factory() as db:
        rows = await db.execute(
            text(
                "SELECT name_as_typed, athlete_machine_id FROM gym_exercise_entries"
                " WHERE user_id = :id ORDER BY position"
            ),
            {"id": user_id},
        )
        return [tuple(row) for row in rows.all()]


async def _own_machine(
    factory: Callable[[], AsyncSession], user_id: UUID, label: str = "Leg press"
) -> UUID:
    machine_id = uuid4()
    async with factory() as db:
        await db.execute(
            text(
                "INSERT INTO athlete_machines (id, user_id, label, kind, created_at, updated_at)"
                " VALUES (:id, :user_id, :label, 'leg press', :at, :at)"
            ),
            {"id": machine_id, "user_id": user_id, "label": label, "at": _START},
        )
        await db.commit()
    return machine_id


async def test_add_machine_new_creates_one_machine_and_links_entry(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    athlete = await _machine_athlete(db_session_factory, "gym-machine-new")
    machine = {**_LEG_PRESS, "description": "A seated leg press with a weight stack."}

    await _logged(
        athlete, "leg press 100kg 10", _machine_draft(_on_machine("leg press", machine_new=machine))
    )

    ((machine_id, *stored),) = await _machines(db_session_factory, athlete.user_id)
    assert stored == [
        "Leg press",
        "leg press",
        "Technogym",
        None,
        "A seated leg press with a weight stack.",
        _USED_AT,
        _USED_AT,
    ]
    assert await _links(db_session_factory, athlete.user_id) == [("leg press", machine_id)]


async def test_add_same_machine_new_twice_creates_one_machine(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    """Leg press then calf raise on the same new machine: one machine, linked to both; an
    exercise with no machine stays unlinked."""
    athlete = await _machine_athlete(db_session_factory, "gym-machine-twice")

    await _logged(
        athlete,
        "leg press, calf raise on it, then squats",
        _machine_draft(
            _on_machine("leg press", machine_new=_LEG_PRESS),
            _on_machine("calf raise", machine_new=_LEG_PRESS),
            _on_machine("squat"),
        ),
    )

    ((machine_id, *_),) = await _machines(db_session_factory, athlete.user_id)
    assert await _links(db_session_factory, athlete.user_id) == [
        ("leg press", machine_id),
        ("calf raise", machine_id),
        ("squat", None),
    ]


async def test_add_machine_new_clashing_label_gets_suffix(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    """A label already the athlete's, whatever its case, takes the first free suffix; another
    athlete's labels don't count."""
    athlete = await _machine_athlete(db_session_factory, "gym-machine-clash")
    other = await _athlete(db_session_factory, "gym-machine-clash-other")
    await _own_machine(db_session_factory, athlete.user_id, "leg PRESS")
    await _own_machine(db_session_factory, athlete.user_id, "Leg press 2")
    await _own_machine(db_session_factory, other.user_id, "Leg press 3")

    await _logged(
        athlete,
        "leg press 100kg 10",
        _machine_draft(
            _on_machine("leg press", machine_new=_LEG_PRESS),
            _on_machine("hack squat", machine_new={**_LEG_PRESS, "kind": "hack squat"}),
        ),
    )

    labels = [label for _, label, *_ in await _machines(db_session_factory, athlete.user_id)]
    assert sorted(labels) == ["Leg press 2", "Leg press 3", "Leg press 4", "leg PRESS"]


async def test_add_machine_id_links_entry_and_marks_last_used(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    athlete = await _machine_athlete(db_session_factory, "gym-machine-id")
    machine_id = await _own_machine(db_session_factory, athlete.user_id)

    await _logged(
        athlete,
        "leg press 100kg 10",
        _machine_draft(_on_machine("leg press", machine_id=str(machine_id))),
    )

    assert await _links(db_session_factory, athlete.user_id) == [("leg press", machine_id)]
    ((_, *_, last_used_at, updated_at),) = await _machines(db_session_factory, athlete.user_id)
    assert (last_used_at, updated_at) == (_USED_AT, _USED_AT)


async def test_add_other_users_machine_id_is_refused(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    """Another athlete's machine, or one that doesn't exist, refuses the confirm before any write:
    no entry, set or machine, and the other athlete's machine is untouched."""
    athlete = await _machine_athlete(db_session_factory, "gym-machine-tenancy")
    other = await _athlete(db_session_factory, "gym-machine-tenancy-other")
    theirs = await _own_machine(db_session_factory, other.user_id)

    for machine_id in (theirs, uuid4()):
        draft = await athlete.draft(
            "leg press 100kg 10",
            _START,
            _machine_draft(
                _on_machine("leg press", machine_new=_LEG_PRESS),
                _on_machine("calf raise", machine_id=str(machine_id)),
            ),
            sport_id="gym",
        )
        with pytest.raises(UnknownMachineError):
            await athlete.confirmed(draft)

    assert await _gym_row_count(db_session_factory, athlete.user_id) == (0, 0)
    assert await _machines(db_session_factory, athlete.user_id) == []
    ((_, *_, last_used_at, updated_at),) = await _machines(db_session_factory, other.user_id)
    assert (last_used_at, updated_at) == (None, _START)


# --- #665: each session's exercises, as `query_sessions` lists them -----------------------


async def _digests(
    factory: Callable[[], AsyncSession], user_id: UUID, *session_ids: UUID | None
) -> dict[UUID, Any]:
    async with factory() as db:
        found = await STORES("gym").digests(db, user_id, [_id(s) for s in session_ids])
    return {session_id: (d.lines, d.truncated) for session_id, d in found.items()}


async def test_digests_list_each_entry_with_its_last_set(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    athlete = await _athlete(db_session_factory, "gym-digest-last-set")
    logged = await _logged(
        athlete,
        "Bench 60kg 8, 80kg 5, row 3x8",
        _gym(
            _lift("Bench press", 1, 8, "60kg", 60),
            _lift("Bench press", 1, 5, "80kg", 80),
            {"name": "Row", "sets": 3, "reps": 8},
        ),
    )

    assert await _digests(db_session_factory, athlete.user_id, logged.session_id) == {
        logged.session_id: (
            ("Bench press: last set 80 kg \N{MULTIPLICATION SIGN} 5", "Row: last set 8 reps"),
            False,
        )
    }


async def test_digests_show_a_machine_set_by_its_settings(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    """A set holding only a level and watts is not "no numbers logged" (#665 code review)."""
    athlete = await _athlete(db_session_factory, "gym-digest-machine")
    bike = {
        "name_as_typed": "bike",
        "measure": "time",
        "sets": [{"watts": 150, "machine_level": 6, "incline_pct": -2.5}],
    }
    logged = await _logged(
        athlete, "bike level 6 150 W", _draft({"sport": "gym", "activities": [bike]})
    )

    found = await _digests(db_session_factory, athlete.user_id, logged.session_id)

    assert found[_id(logged.session_id)][0] == ("bike: last set incline -2.5%, level 6, 150 W",)


async def test_digests_keep_typed_names_apart(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    athlete = await _athlete(db_session_factory, "gym-digest-typed-names")
    logged = await _logged(
        athlete,
        "Incline bench 60kg 3x8, bench 80kg 3x5",
        _gym(_lift("Incline bench", 3, 8, "60kg", 60), _lift("Bench press", 3, 5, "80kg", 80)),
    )

    found = await _digests(db_session_factory, athlete.user_id, logged.session_id)

    assert found[_id(logged.session_id)][0] == (
        "Incline bench: last set 60 kg \N{MULTIPLICATION SIGN} 8",
        "Bench press: last set 80 kg \N{MULTIPLICATION SIGN} 5",
    )


async def test_digests_cap_at_eight_lines(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    athlete = await _athlete(db_session_factory, "gym-digest-cap")
    names = [f"Exercise {n}" for n in range(1, 10)]
    logged = await _logged(
        athlete, "nine exercises", _gym(*(_lift(name, 1, 5, "20kg", 20) for name in names))
    )

    found = await _digests(db_session_factory, athlete.user_id, logged.session_id)

    assert found[_id(logged.session_id)] == (
        tuple(f"{name}: last set 20 kg \N{MULTIPLICATION SIGN} 5" for name in names[:8]),
        True,
    )


async def test_digests_read_only_own_entries(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    owner = await _athlete(db_session_factory, "gym-digest-owner")
    stranger = await _athlete(db_session_factory, "gym-digest-stranger")
    theirs = await _logged(owner, "Squat 100kg 5x5", _gym(_lift("Squat", 5, 5, "100kg", 100)))
    mine = await _logged(stranger, "Row 3x8", _gym({"name": "Row", "sets": 3, "reps": 8}))

    found = await _digests(db_session_factory, stranger.user_id, theirs.session_id, mine.session_id)

    assert found == {mine.session_id: (("Row: last set 8 reps",), False)}
