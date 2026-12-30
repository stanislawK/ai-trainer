"""The History read model (ticket #515): newest first, the time of day in the athlete's
timezone, and a UTC fallback for an unknown zone; gym sessions and rides in one list, a ride
placed by its start when known (ticket #932). The athlete's edit of a saved session (ticket
#516): a rejected value names its field, an unreadable session is not editable, and neither
writes anything; a ride's edit is the same, and moves the session's length only when that was its
moving time (ticket #933). The athlete's delete of a saved session (ticket #518): it reaches the
deleter with the user's id, and an unknown session is not found."""

from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from uuid import UUID, uuid4

import pytest
from pydantic import JsonValue

from ai_trainer.application.session_history import (
    GymSessionDelete,
    GymSessionEdit,
    GymSessionHistory,
    RideSessionEdit,
    SessionEdit,
    SessionHistory,
)
from ai_trainer.domain.history import (
    HistoryRide,
    SessionChangedError,
    SessionEditError,
    SessionLength,
    SessionNotEditableError,
    StoredClimbingSession,
    StoredGymSession,
    StoredRideSession,
)
from ai_trainer.domain.sports.cycling.payload import Ride
from ai_trainer.domain.sports.gym.payload import Exercise
from ai_trainer.domain.training import SessionNotFoundError, SessionSpan


def _stored(
    day: date,
    first: datetime,
    exercises: tuple[Exercise, ...] = (),
    *,
    duration_min: int | None = None,
    rpe: int | None = None,
) -> StoredGymSession:
    return StoredGymSession(
        duration_min=duration_min,
        rpe=rpe,
        span=SessionSpan(id=uuid4(), occurred_on=day, first_logged_at=first, last_logged_at=first),
        updated_at=first,
        exercises=exercises,
        labels={},
    )


class FakeReader:
    def __init__(self, *sessions: StoredGymSession) -> None:
        self._sessions = sessions

    async def list_sessions(self, user_id: UUID) -> Sequence[StoredGymSession]:
        return self._sessions

    async def get_session(self, user_id: UUID, session_id: UUID) -> StoredGymSession | None:
        return next((s for s in self._sessions if s.span.id == session_id), None)


class FakeEditor:
    def __init__(self) -> None:
        self.saved: list[tuple[UUID, str, Mapping[str, JsonValue]]] = []
        self.versions: list[datetime] = []
        self.lengths: list[SessionLength | None] = []
        self.payload_versions: list[int | None] = []

    async def replace_activities(
        self,
        user_id: UUID,
        session_id: UUID,
        *,
        sport_id: str,
        payload: Mapping[str, JsonValue],
        expected_updated_at: datetime,
        length: SessionLength | None = None,
        payload_version: int | None = None,
    ) -> None:
        self.saved.append((session_id, sport_id, payload))
        self.versions.append(expected_updated_at)
        self.lengths.append(length)
        self.payload_versions.append(payload_version)


async def test_orders_newest_first_and_converts_to_user_timezone() -> None:
    old = _stored(date(2026, 10, 1), datetime(2026, 10, 1, 16, 30, tzinfo=UTC))
    morning = _stored(date(2026, 11, 3), datetime(2026, 11, 3, 6, 15, tzinfo=UTC))
    evening = _stored(date(2026, 11, 3), datetime(2026, 11, 3, 17, 40, tzinfo=UTC))
    history = GymSessionHistory(FakeReader(old, evening, morning))

    sessions = await history.list(uuid4(), "Europe/Warsaw")

    assert [s.id for s in sessions] == [evening.span.id, morning.span.id, old.span.id]
    assert [s.time.isoformat() for s in sessions] == ["18:40:00", "07:15:00", "18:30:00"]
    assert sessions[0].day == date(2026, 11, 3)


async def test_history_session_carries_duration_and_rpe() -> None:
    stored = _stored(
        date(2026, 11, 3), datetime(2026, 11, 3, 17, 40, tzinfo=UTC), duration_min=50, rpe=8
    )
    bare = _stored(date(2026, 11, 2), datetime(2026, 11, 2, 17, 40, tzinfo=UTC))
    history = GymSessionHistory(FakeReader(stored, bare))

    first, second = await history.list(uuid4(), "Europe/Warsaw")

    assert (first.duration_min, first.rpe) == (50, 8)
    assert (second.duration_min, second.rpe) == (None, None)


async def test_get_reads_one_session_in_user_timezone_and_none_for_unknown() -> None:
    stored = _stored(date(2026, 11, 3), datetime(2026, 11, 3, 17, 40, tzinfo=UTC))
    history = GymSessionHistory(FakeReader(stored))

    found = await history.get(uuid4(), stored.span.id, "Europe/Warsaw")

    assert found is not None
    assert (found.id, found.time.isoformat()) == (stored.span.id, "18:40:00")
    assert await history.get(uuid4(), uuid4(), "Europe/Warsaw") is None


async def test_unknown_timezone_falls_back_to_utc() -> None:
    stored = _stored(date(2026, 11, 3), datetime(2026, 11, 3, 17, 40, tzinfo=UTC))
    history = GymSessionHistory(FakeReader(stored))

    sessions = await history.list(uuid4(), "Not/AZone")

    assert sessions[0].time.isoformat() == "17:40:00"


# --- #932: rides in the same list ----------------------------------------------------------


def _ride(
    day: date,
    logged: datetime,
    *,
    started_at: datetime | None = None,
    moving: tuple[int | None, ...] = (45,),
    duration_min: int | None = None,
) -> StoredRideSession:
    return StoredRideSession(
        span=SessionSpan(
            id=uuid4(), occurred_on=day, first_logged_at=logged, last_logged_at=logged
        ),
        updated_at=logged,
        started_at=started_at,
        rides=tuple(Ride(moving_time_min=minutes) for minutes in moving),
        duration_min=duration_min,
        rpe=6,
    )


class FakeRides:
    def __init__(self, *sessions: StoredRideSession) -> None:
        self._sessions = sessions
        self.asked_for: list[UUID] = []

    async def list_sessions(self, user_id: UUID) -> Sequence[StoredRideSession]:
        self.asked_for.append(user_id)
        return self._sessions

    async def get_session(self, user_id: UUID, session_id: UUID) -> StoredRideSession | None:
        return next((s for s in self._sessions if s.span.id == session_id), None)


class _NoClimbing:
    async def list_sessions(self, user_id: UUID) -> Sequence[StoredClimbingSession]:
        return ()

    async def get_session(self, user_id: UUID, session_id: UUID) -> StoredClimbingSession | None:
        return None


async def test_lists_gym_and_rides_together_by_day_then_start() -> None:
    third, second = date(2026, 11, 3), date(2026, 11, 2)
    # Both were logged by one import on the 5th, so only their start says when they were ridden.
    imported = datetime(2026, 11, 5, 20, 0, tzinfo=UTC)
    morning = _ride(third, imported, started_at=datetime(2026, 11, 3, 7, 15, tzinfo=UTC))
    before = _ride(second, imported, started_at=datetime(2026, 11, 2, 7, 15, tzinfo=UTC))
    noon = _stored(third, datetime(2026, 11, 3, 11, 0, tzinfo=UTC))
    evening = _ride(third, datetime(2026, 11, 3, 17, 40, tzinfo=UTC))
    # Trained on the 2nd but logged after midnight: its day still places it below the 3rd.
    late = _stored(second, datetime(2026, 11, 3, 23, 30, tzinfo=UTC))
    rides, user_id = FakeRides(before, morning, evening), uuid4()
    history = SessionHistory(GymSessionHistory(FakeReader(late, noon)), rides, _NoClimbing())

    listed = await history.list(user_id, "Asia/Tokyo")

    assert [session.id for session in listed] == [
        stored.span.id for stored in (evening, noon, morning, late, before)
    ]
    assert [session.time.isoformat() for session in listed] == [
        "02:40:00", "20:00:00", "16:15:00", "08:30:00", "16:15:00",
    ]  # fmt: skip
    assert [session.sport_id for session in listed] == [
        "cycling",
        "gym",
        "cycling",
        "gym",
        "cycling",
    ]
    assert rides.asked_for == [user_id]


async def test_rides_with_the_same_start_keep_one_order_however_they_are_read() -> None:
    logged = datetime(2026, 11, 3, 17, 40, tzinfo=UTC)
    rides = [_ride(date(2026, 11, 3), logged) for _ in range(3)]
    gym = GymSessionHistory(FakeReader())

    one, other = [
        [
            s.id
            for s in await SessionHistory(gym, FakeRides(*read), _NoClimbing()).list(uuid4(), "UTC")
        ]
        for read in (rides, rides[::-1])
    ]

    assert one == other


async def test_a_session_logged_a_day_late_sorts_by_its_log_among_that_days_rides() -> None:
    """Only the log's moment is known for it, so gym order stays as it was before rides."""
    day = date(2026, 11, 3)
    evening = _ride(
        day,
        datetime(2026, 11, 5, 20, 0, tzinfo=UTC),
        started_at=datetime(2026, 11, 3, 17, 40, tzinfo=UTC),
    )
    noon = _stored(day, datetime(2026, 11, 3, 11, 0, tzinfo=UTC))
    next_morning = _stored(day, datetime(2026, 11, 4, 7, 0, tzinfo=UTC))
    gym = GymSessionHistory(FakeReader(noon, next_morning))

    listed = await SessionHistory(gym, FakeRides(evening), _NoClimbing()).list(
        uuid4(), "Europe/Warsaw"
    )

    assert [s.id for s in listed] == [s.span.id for s in (next_morning, evening, noon)]
    assert [s.time.isoformat() for s in listed] == ["08:00:00", "18:40:00", "12:00:00"]


@pytest.mark.parametrize(
    ("moving", "duration_min", "shown"),
    [
        ((45,), 45, None),
        ((45, 30), 75, None),
        ((45,), 60, 60),
        ((None,), 60, 60),
        ((45,), None, None),
    ],
    ids=["same", "same-total", "longer", "no-moving-time", "not-given"],
)
async def test_a_rides_session_length_counts_only_when_it_differs_from_the_moving_time(
    moving: tuple[int | None, ...], duration_min: int | None, shown: int | None
) -> None:
    logged = datetime(2026, 11, 3, 17, 40, tzinfo=UTC)
    stored = _ride(date(2026, 11, 3), logged, moving=moving, duration_min=duration_min)
    history = SessionHistory(GymSessionHistory(FakeReader()), FakeRides(stored), _NoClimbing())

    [listed] = await history.list(uuid4(), "Europe/Warsaw")

    assert isinstance(listed, HistoryRide)
    assert (listed.duration_min, listed.other_duration_min, listed.rpe) == (duration_min, shown, 6)


_BENCH = Exercise.model_validate(
    {
        "name_as_typed": "bench",
        "measure": "reps",
        "sets": [{"reps": 8, "load": {"original": "60 kg", "value": 60, "unit": "kg", "kg": 60}}],
    }
)
_FIRST = datetime(2026, 11, 5, 17, 40, tzinfo=UTC)
_TOKEN = _FIRST.isoformat()


async def test_edit_maps_validation_error_to_fields() -> None:
    stored = _stored(date(2026, 11, 5), _FIRST, (_BENCH,))
    editor = FakeEditor()

    with pytest.raises(SessionEditError) as raised:
        await GymSessionEdit(FakeReader(stored), editor).save(
            uuid4(), stored.span.id, {"activities": [{"sets": [{"reps": "0"}]}]}, version=_TOKEN
        )

    assert raised.value.fields == frozenset({"activities.0.sets.0.reps"})
    assert editor.saved == []


async def test_stored_row_invalid_is_not_editable() -> None:
    no_sets = Exercise.model_construct(name_as_typed="bench", measure="reps", sets=[])
    stored = _stored(date(2026, 11, 5), _FIRST, (no_sets,))
    editor = FakeEditor()

    with pytest.raises(SessionNotEditableError):
        await GymSessionEdit(FakeReader(stored), editor).save(
            uuid4(), stored.span.id, {}, version=_TOKEN
        )

    assert editor.saved == []


async def test_session_without_entries_is_not_editable() -> None:
    stored = _stored(date(2026, 11, 5), _FIRST)
    editor = FakeEditor()

    with pytest.raises(SessionNotEditableError):
        await GymSessionEdit(FakeReader(stored), editor).save(
            uuid4(), stored.span.id, {"activities": [{"sets": [{"reps": "8"}]}]}, version=_TOKEN
        )

    assert editor.saved == []


async def test_unknown_session_is_not_found() -> None:
    editor = FakeEditor()

    with pytest.raises(SessionNotFoundError):
        await GymSessionEdit(FakeReader(), editor).save(uuid4(), uuid4(), {}, version=_TOKEN)

    assert editor.saved == []


async def test_edit_ignores_a_posted_name_and_saves_the_gym_payload() -> None:
    stored = _stored(date(2026, 11, 5), _FIRST, (_BENCH,))
    editor = FakeEditor()

    await GymSessionEdit(FakeReader(stored), editor).save(
        uuid4(),
        stored.span.id,
        {"activities": [{"name": "squat", "sets": [{"src": "0", "reps": "8", "load": "65"}]}]},
        version=_TOKEN,
    )

    [(session_id, sport_id, payload)] = editor.saved
    assert (session_id, sport_id) == (stored.span.id, "gym")
    activities = payload["activities"]
    assert isinstance(activities, list)
    exercise = activities[0]
    assert isinstance(exercise, dict)
    assert exercise["name_as_typed"] == "bench"
    sets = exercise["sets"]
    assert isinstance(sets, list)
    first = sets[0]
    assert isinstance(first, dict)
    load = first["load"]
    assert isinstance(load, dict)
    assert load["kg"] == 65


async def test_edit_without_activities_saves_the_session_as_it_is() -> None:
    stored = _stored(date(2026, 11, 5), _FIRST, (_BENCH,))
    editor = FakeEditor()

    await GymSessionEdit(FakeReader(stored), editor).save(
        uuid4(), stored.span.id, {}, version=_TOKEN
    )

    [(_, _, payload)] = editor.saved
    assert payload == {"sport": "gym", "activities": [_BENCH.model_dump(mode="json")]}


async def test_edit_passes_the_rendered_version_to_the_editor() -> None:
    stored = _stored(date(2026, 11, 5), _FIRST, (_BENCH,))
    editor = FakeEditor()

    await GymSessionEdit(FakeReader(stored), editor).save(
        uuid4(), stored.span.id, {}, version=_TOKEN
    )

    assert editor.versions == [_FIRST]


@pytest.mark.parametrize(
    "version",
    [None, "", "not a time", "2026-11-05T17:40:00"],
    ids=["missing", "blank", "unparseable", "naive"],
)
async def test_missing_or_unreadable_version_is_changed(version: str | None) -> None:
    stored = _stored(date(2026, 11, 5), _FIRST, (_BENCH,))
    editor = FakeEditor()

    with pytest.raises(SessionChangedError):
        await GymSessionEdit(FakeReader(stored), editor).save(
            uuid4(), stored.span.id, {}, version=version
        )

    assert editor.saved == []


# --- #933: the athlete's edit of a saved ride -----------------------------------------------


def _saved_ride(
    *, moving: tuple[int | None, ...] = (45,), duration_min: int | None = None
) -> StoredRideSession:
    return _ride(date(2026, 11, 5), _FIRST, moving=moving, duration_min=duration_min)


async def test_ride_edit_names_every_rejected_field() -> None:
    stored, editor = _saved_ride(moving=(45, 30)), FakeEditor()
    rows: list[JsonValue] = [{"distance": "100000"}, {"moving_time_min": "0", "elevation": "-1"}]

    with pytest.raises(SessionEditError) as raised:
        await RideSessionEdit(FakeRides(stored), editor).save(
            uuid4(), stored.span.id, {"activities": rows}, version=_TOKEN
        )

    assert raised.value.fields == frozenset(
        {"activities.0.distance", "activities.1.moving_time_min", "activities.1.elevation"}
    )
    assert editor.saved == []


async def test_unreadable_ride_is_not_editable() -> None:
    stored, editor = _saved_ride(moving=()), FakeEditor()

    with pytest.raises(SessionNotEditableError):
        await RideSessionEdit(FakeRides(stored), editor).save(
            uuid4(), stored.span.id, {}, version=_TOKEN
        )

    assert editor.saved == []


async def test_ride_edit_without_a_version_is_changed() -> None:
    stored, editor = _saved_ride(), FakeEditor()

    with pytest.raises(SessionChangedError):
        await RideSessionEdit(FakeRides(stored), editor).save(
            uuid4(), stored.span.id, {}, version=None
        )

    assert editor.saved == []


@pytest.mark.parametrize(
    ("moving", "duration_min", "typed", "length"),
    [
        ((45,), 45, ["50"], SessionLength(duration_min=50)),
        ((45, 30), 75, ["60"], SessionLength(duration_min=90)),
        ((45,), 60, ["50"], None),
        ((45,), None, ["50"], None),
        ((45,), 45, [""], SessionLength(duration_min=None)),
        ((700, 700), 1400, ["740"], SessionLength(duration_min=1440)),
        ((700, 700), 1400, ["741"], SessionLength(duration_min=None)),
    ],
    ids=["follows", "follows-total", "stated", "not-given", "cleared", "longest", "over-a-day"],
)
async def test_ride_edit_moves_the_length_only_when_it_was_the_moving_time(
    moving: tuple[int | None, ...],
    duration_min: int | None,
    typed: list[str],
    length: SessionLength | None,
) -> None:
    stored, editor = _saved_ride(moving=moving, duration_min=duration_min), FakeEditor()

    await RideSessionEdit(FakeRides(stored), editor).save(
        uuid4(),
        stored.span.id,
        {"activities": [{"moving_time_min": minutes} for minutes in typed]},
        version=_TOKEN,
    )

    assert editor.lengths == [length]
    assert editor.versions == [_FIRST]


async def test_edit_reaches_the_sport_that_knows_the_session() -> None:
    gym = _stored(date(2026, 11, 5), _FIRST, (_BENCH,))
    ride, unknown = _saved_ride(), uuid4()
    editor = FakeEditor()
    editing = SessionEdit(
        GymSessionEdit(FakeReader(gym), editor), RideSessionEdit(FakeRides(ride), editor)
    )

    for session_id in (gym.span.id, ride.span.id):
        await editing.save(uuid4(), session_id, {}, version=_TOKEN)
    with pytest.raises(SessionNotFoundError):
        await editing.save(uuid4(), unknown, {}, version=_TOKEN)

    assert [(saved, sport) for saved, sport, _ in editor.saved] == [
        (gym.span.id, "gym"),
        (ride.span.id, "cycling"),
    ]
    assert editor.lengths == [None, None]


# --- #518: the athlete's delete of a saved session -----------------------------------------


class FakeDeleter:
    def __init__(self, *known: UUID) -> None:
        self.known = set(known)
        self.deleted: list[tuple[UUID, UUID]] = []

    async def delete(self, user_id: UUID, session_id: UUID) -> None:
        if session_id not in self.known:
            raise SessionNotFoundError(session_id)
        self.known.discard(session_id)
        self.deleted.append((user_id, session_id))


async def test_delete_passes_the_user_and_session_to_the_deleter() -> None:
    user_id, session_id = uuid4(), uuid4()
    deleter = FakeDeleter(session_id)

    await GymSessionDelete(deleter).delete(user_id, session_id)

    assert deleter.deleted == [(user_id, session_id)]


async def test_delete_of_an_unknown_session_is_not_found() -> None:
    deleter = FakeDeleter()

    with pytest.raises(SessionNotFoundError):
        await GymSessionDelete(deleter).delete(uuid4(), uuid4())

    assert deleter.deleted == []
