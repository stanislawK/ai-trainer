"""`ExerciseProgress` (PRD 0011 M2g, B37, B40, ticket #517) with fakes: the chart's points and the
table's rows, the typed-only path, and every way the answer is `None`."""

from collections.abc import Sequence
from datetime import UTC, date, datetime
from uuid import UUID, uuid4

from ai_trainer.application.exercise_progress import ExerciseProgress
from ai_trainer.application.session_history import GymSessionHistory
from ai_trainer.application.training_history import MAX_ENTRIES, ExerciseTrainingHistory
from ai_trainer.domain.exercises import (
    Exercise as CatalogueExercise,
)
from ai_trainer.domain.exercises import (
    ExerciseEntry,
    ExerciseLabel,
    ExerciseMeasure,
    LoggedName,
    LoggedSet,
)
from ai_trainer.domain.history import StoredGymSession
from ai_trainer.domain.sports.gym.payload import Exercise, GymSet
from ai_trainer.domain.training import SessionSpan
from tests.mcp_support import EmptyExercises

_USER = uuid4()
_SQUAT = uuid4()


class _Reader:
    def __init__(self, *sessions: StoredGymSession) -> None:
        self._sessions = sessions

    async def list_sessions(self, user_id: UUID) -> Sequence[StoredGymSession]:
        return self._sessions

    async def get_session(self, user_id: UUID, session_id: UUID) -> StoredGymSession | None:
        return next((s for s in self._sessions if s.span.id == session_id), None)


class _Exercises(EmptyExercises):
    def __init__(self, *, known: bool = True) -> None:
        self._known = known

    async def get(self, user_id: UUID, exercise_id: UUID) -> CatalogueExercise | None:
        if not self._known:
            return None
        return CatalogueExercise(
            id=exercise_id,
            sport_id="gym",
            owner_user_id=None,
            name="Back Squat",
            default_measure=ExerciseMeasure.LOAD_REPS,
        )


class _History:
    def __init__(self, entries: Sequence[ExerciseEntry], *, over: int = 0) -> None:
        self._entries = entries
        self._over = over
        self.asked: list[tuple[str, int]] = []

    async def entries(
        self, user_id: UUID, exercise_id: UUID, *, limit: int
    ) -> Sequence[ExerciseEntry]:
        self.asked.append(("linked", limit))
        return [*self._entries, *list(self._entries[:1]) * self._over]

    async def typed_entries(
        self, user_id: UUID, typed_name: str, *, limit: int
    ) -> Sequence[ExerciseEntry]:
        self.asked.append((f"typed:{typed_name}", limit))
        return self._entries

    async def logged_names(
        self, user_id: UUID, name: str, *, near: float, limit: int
    ) -> Sequence[LoggedName]:
        return []


class _Bands:
    async def ranked(self, user_id: UUID) -> list[str]:
        return ["red", "black"]

    async def place(self, user_id: UUID, label: str, rank: int) -> None:
        return None

    async def next_unplaced(self, user_id: UUID) -> str | None:
        return None


def _entry(
    day: date, *sets: LoggedSet, measure: ExerciseMeasure = ExerciseMeasure.LOAD_REPS
) -> ExerciseEntry:
    return ExerciseEntry(
        session_id=uuid4(),
        occurred_on=day,
        name_as_typed="squat",
        measure=measure,
        per_side=False,
        sets=sets,
    )


def _session(exercise_id: UUID | None, *, label: str | None = None) -> StoredGymSession:
    at = datetime(2026, 11, 3, 17, 0, tzinfo=UTC)
    return StoredGymSession(
        span=SessionSpan(
            id=uuid4(), occurred_on=date(2026, 11, 3), first_logged_at=at, last_logged_at=at
        ),
        updated_at=at,
        exercises=(
            Exercise(
                exercise_id=exercise_id,
                name_as_typed="squat",
                measure="load_reps",
                sets=[GymSet(reps=5)],
            ),
        ),
        labels={"squat": ExerciseLabel(name=label)} if label else {},
    )


def _progress(
    session: StoredGymSession, history: _History, *, known: bool = True
) -> ExerciseProgress:
    return ExerciseProgress(
        GymSessionHistory(_Reader(session)),
        ExerciseTrainingHistory(_Exercises(known=known), history),
        _Bands(),
    )


def _load(day: date, kg: float) -> ExerciseEntry:
    return _entry(day, LoggedSet(set_no=1, reps=5, load_kg=kg, load_original=f"{kg:g} kg"))


async def test_points_run_oldest_first_and_rows_newest_first() -> None:
    session = _session(_SQUAT, label="Back Squat")
    history = _History([_load(date(2026, 11, 3), 7.0), _load(date(2026, 10, 27), 6.0)])

    view = await _progress(session, history).view(_USER, "UTC", session.span.id, 0)

    assert view is not None
    assert view.title == "Back Squat"
    assert [(p.day.isoformat(), p.value) for p in view.points] == [
        ("2026-10-27", 6.0),
        ("2026-11-03", 7.0),
    ]
    assert [row.best for row in view.rows] == ["5 @ 7 kg", "5 @ 6 kg"]
    assert view.rows[0].exercise.sets[0].load is not None
    assert history.asked == [("linked", MAX_ENTRIES + 1)]


async def test_typed_only_entry_reads_its_typed_history() -> None:
    session = _session(None)
    history = _History([_load(date(2026, 11, 3), 7.0)])

    view = await _progress(session, history).view(_USER, "UTC", session.span.id, 0)

    assert view is not None
    assert view.title == "squat"
    assert history.asked == [("typed:squat", MAX_ENTRIES + 1)]


async def test_no_entries_is_an_empty_view() -> None:
    session = _session(None)

    view = await _progress(session, _History([])).view(_USER, "UTC", session.span.id, 0)

    assert view is not None
    assert view.points == ()
    assert view.rows == ()


async def test_entries_without_a_measured_value_are_left_out() -> None:
    session = _session(_SQUAT)
    history = _History([_entry(date(2026, 11, 3), LoggedSet(set_no=1))])

    view = await _progress(session, history).view(_USER, "UTC", session.span.id, 0)

    assert view is not None
    assert view.points == ()
    assert view.rows == ()


async def test_a_cut_history_says_so() -> None:
    session = _session(_SQUAT)
    history = _History([_load(date(2026, 11, 3), 7.0)] * MAX_ENTRIES, over=1)

    view = await _progress(session, history).view(_USER, "UTC", session.span.id, 0)

    assert view is not None
    assert view.truncated is True
    assert len(view.rows) == MAX_ENTRIES


async def test_band_entry_plots_the_place_in_the_athletes_order() -> None:
    session = _session(_SQUAT)
    band = _entry(
        date(2026, 11, 3),
        LoggedSet(set_no=1, reps=10, band_label="black"),
        measure=ExerciseMeasure.BAND_REPS,
    )

    view = await _progress(session, _History([band])).view(_USER, "UTC", session.span.id, 0)

    assert view is not None
    assert [p.value for p in view.points] == [2.0]


async def test_unknown_session_or_index_or_exercise_is_none() -> None:
    session = _session(_SQUAT)
    history = _History([_load(date(2026, 11, 3), 7.0)])
    progress = _progress(session, history)

    assert await progress.view(_USER, "UTC", uuid4(), 0) is None
    assert await progress.view(_USER, "UTC", session.span.id, 1) is None
    assert await progress.view(_USER, "UTC", session.span.id, -1) is None
    assert (
        await _progress(session, history, known=False).view(_USER, "UTC", session.span.id, 0)
        is None
    )


async def test_entries_with_reps_but_no_kg_keep_a_row_and_are_not_plotted() -> None:
    session = _session(_SQUAT)
    history = _History(
        [
            _load(date(2026, 11, 3), 7.0),
            _entry(date(2026, 10, 27), LoggedSet(set_no=1, reps=12)),
        ]
    )

    view = await _progress(session, history).view(_USER, "UTC", session.span.id, 0)

    assert view is not None
    assert [r.best for r in view.rows] == ["5 @ 7 kg", "12 reps"]
    assert [p.day for p in view.points] == [date(2026, 11, 3)]


async def test_only_unplotted_entries_give_rows_and_no_points() -> None:
    session = _session(_SQUAT)
    history = _History([_entry(date(2026, 11, 3), LoggedSet(set_no=1, reps=12))])

    view = await _progress(session, history).view(_USER, "UTC", session.span.id, 0)

    assert view is not None
    assert len(view.rows) == 1
    assert view.points == ()


async def test_spans_years_only_across_calendar_years() -> None:
    session = _session(_SQUAT)
    same = _History([_load(date(2026, 11, 3), 7.0), _load(date(2026, 1, 3), 6.0)])
    across = _History([_load(date(2026, 1, 3), 7.0), _load(date(2025, 12, 30), 6.0)])

    a = await _progress(session, same).view(_USER, "UTC", session.span.id, 0)
    b = await _progress(session, across).view(_USER, "UTC", session.span.id, 0)

    assert a is not None
    assert b is not None
    assert a.spans_years is False
    assert b.spans_years is True


def _rower_session() -> StoredGymSession:
    at = datetime(2026, 11, 19, 7, 0, tzinfo=UTC)
    return StoredGymSession(
        span=SessionSpan(
            id=uuid4(), occurred_on=date(2026, 11, 19), first_logged_at=at, last_logged_at=at
        ),
        updated_at=at,
        exercises=(
            Exercise(
                exercise_id=_SQUAT,
                name_as_typed="rower",
                measure="distance_time",
                sets=[GymSet(distance_m=2000, duration_s=470)],
            ),
        ),
        labels={"rower": ExerciseLabel(name="Rowing Machine")},
    )


def _rowed(day: date, *, seconds: int, metres: float | None = 2000.0) -> ExerciseEntry:
    measure = ExerciseMeasure.TIME if metres is None else ExerciseMeasure.DISTANCE_TIME
    return _entry(day, LoggedSet(set_no=1, distance_m=metres, duration_s=seconds), measure=measure)


async def test_distance_time_plots_speed_so_faster_is_higher() -> None:
    """Two rower sessions: the later, faster one plots higher, and the table keeps the pace per
    500 m (B42, #626)."""
    session = _rower_session()
    history = _History(
        [_rowed(date(2026, 11, 19), seconds=470), _rowed(date(2026, 11, 12), seconds=480)]
    )

    view = await _progress(session, history).view(_USER, "UTC", session.span.id, 0)

    assert view is not None
    assert view.measure is ExerciseMeasure.DISTANCE_TIME
    assert view.split == "500m"
    slower, faster = (point.value for point in view.points)
    assert slower == 15.0
    assert faster is not None
    assert faster > slower
    assert [row.best for row in view.rows] == ["1:57.5", "2:00"]


async def test_progress_session_without_pace_is_a_dashed_marker() -> None:
    """A rower session with no distance stays on the chart with no value, and its row has no
    pace (B42: a pace is never estimated)."""
    session = _rower_session()
    history = _History(
        [
            _rowed(date(2026, 11, 19), seconds=470),
            _rowed(date(2026, 11, 3), seconds=470, metres=None),
        ]
    )

    view = await _progress(session, history).view(_USER, "UTC", session.span.id, 0)

    assert view is not None
    assert [point.value is None for point in view.points] == [True, False]
    assert [row.value is None for row in view.rows] == [False, True]


async def test_time_chart_reads_a_timed_distance_by_its_time_never_its_speed() -> None:
    """Opened from a time-only rower session, the chart is in seconds, so a session with both a
    distance and a time plots its time, never its km/h (#626 code review)."""
    session = _rower_session()
    timed_only = session.exercises[0].model_copy(
        update={"measure": "time", "sets": [GymSet(duration_s=470)]}
    )
    session = session.model_copy(update={"exercises": (timed_only,)})
    history = _History(
        [
            _rowed(date(2026, 11, 19), seconds=480),
            _rowed(date(2026, 11, 3), seconds=470, metres=None),
        ]
    )

    view = await _progress(session, history).view(_USER, "UTC", session.span.id, 0)

    assert view is not None
    assert view.measure is ExerciseMeasure.TIME
    assert [point.value for point in view.points] == [470.0, 480.0]
    assert [row.best for row in view.rows] == ["480 s", "470 s"]


_A, _B = uuid4(), uuid4()


def _on(machine: UUID | None, label: str | None, day: date, kg: float) -> ExerciseEntry:
    return _load(day, kg).model_copy(update={"machine_id": machine, "machine_label": label})


def _machine_history() -> _History:
    return _History(
        [
            _on(_A, "Leg press A", date(2026, 11, 3), 100.0),
            _on(_B, "Leg press B", date(2026, 10, 27), 80.0),
            _on(None, None, date(2026, 10, 20), 60.0),
            _on(_A, "Leg press A", date(2026, 10, 13), 90.0),
        ]
    )


def _opened_on(machine: UUID | None) -> StoredGymSession:
    session = _session(_SQUAT)
    chosen = session.exercises[0].model_copy(update={"machine_id": machine})
    return session.model_copy(update={"exercises": (chosen,)})


async def test_defaults_to_the_machine_of_the_entry_opened() -> None:
    session = _opened_on(_A)

    view = await _progress(session, _machine_history()).view(_USER, "UTC", session.span.id, 0)

    assert view is not None
    assert view.selected == str(_A)
    assert [p.value for p in view.points] == [90.0, 100.0]
    assert [row.best for row in view.rows] == ["5 @ 100 kg", "5 @ 90 kg"]
    assert [m.label for m in view.machines] == ["Leg press A", "Leg press B"]
    assert view.has_unassigned
    assert view.series == ()


async def test_all_machines_has_one_series_per_machine_and_one_without() -> None:
    session = _opened_on(_A)

    view = await _progress(session, _machine_history()).view(
        _USER, "UTC", session.span.id, 0, machine="all"
    )

    assert view is not None
    assert view.points == ()
    assert view.charted
    assert view.shows_machine
    assert [(s.label, [p.value for p in s.points]) for s in view.series] == [
        ("Leg press A", [90.0, 100.0]),
        ("Leg press B", [80.0]),
        (None, [60.0]),
    ]
    assert len(view.rows) == 4


async def test_none_shows_only_entries_without_a_machine() -> None:
    session = _opened_on(None)

    view = await _progress(session, _machine_history()).view(_USER, "UTC", session.span.id, 0)

    assert view is not None
    assert view.selected == "none"
    assert [p.value for p in view.points] == [60.0]


async def test_no_filter_when_no_entry_has_a_machine() -> None:
    session = _session(_SQUAT)
    history = _History([_load(date(2026, 11, 3), 7.0)])

    view = await _progress(session, history).view(_USER, "UTC", session.span.id, 0)

    assert view is not None
    assert view.machines == ()
    assert view.selected is None
    assert not view.shows_machine


async def test_unknown_machine_is_none_for_an_exercise_with_no_machines() -> None:
    session = _session(_SQUAT)
    progress = _progress(session, _History([_load(date(2026, 11, 3), 7.0)]))

    assert await progress.view(_USER, "UTC", session.span.id, 0, machine=str(uuid4())) is None
    assert await progress.view(_USER, "UTC", session.span.id, 0, machine="nonsense") is None
    assert await progress.view(_USER, "UTC", session.span.id, 0, machine="all") is not None


async def test_unknown_machine_is_none() -> None:
    session = _opened_on(_A)
    progress = _progress(session, _machine_history())

    assert await progress.view(_USER, "UTC", session.span.id, 0, machine=str(uuid4())) is None
    assert await progress.view(_USER, "UTC", session.span.id, 0, machine="nonsense") is None


async def test_none_is_unknown_when_every_entry_has_a_machine() -> None:
    session = _opened_on(_A)
    history = _History([_on(_A, "Leg press A", date(2026, 11, 3), 100.0)])

    view = await _progress(session, history).view(_USER, "UTC", session.span.id, 0, machine="none")

    assert view is None


async def test_opened_entry_without_machine_defaults_to_all_when_all_have_one() -> None:
    session = _opened_on(None)
    history = _History([_on(_A, "Leg press A", date(2026, 11, 3), 100.0)])

    view = await _progress(session, history).view(_USER, "UTC", session.span.id, 0)

    assert view is not None
    assert view.selected == "all"
