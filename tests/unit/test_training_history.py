"""The training-history use case behind `query_sessions` (ADR-0010, ticket #378): it validates
the query, reads the user's sessions through the port and reports a domain failure as a
value, never a raise."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from ai_trainer.application.ports.activities import (
    ExerciseDigest,
    RideDigest,
    RideDigestFigures,
    SessionDigest,
)
from ai_trainer.application.training_history import (
    ExerciseHistoryPage,
    ExerciseTrainingHistory,
    SessionOverview,
    SessionPage,
    SessionQuery,
    SessionQueryFailed,
    TrainingHistory,
)
from ai_trainer.domain.exercises import (
    Exercise,
    ExerciseEntry,
    ExerciseMeasure,
    LoggedName,
    LoggedSet,
)
from ai_trainer.domain.sports.registry import default_sport_registry
from ai_trainer.domain.training import SessionSummary
from tests.mcp_support import EmptyExercises

_USER = uuid4()


def _summary(day: date, sport_id: str = "climbing") -> SessionSummary:
    return SessionSummary(
        id=uuid4(),
        sport_id=sport_id,
        occurred_on=day,
        duration_min=60,
        rpe=7,
        feeling=None,
        notes=None,
    )


@dataclass
class _Call:
    user_id: UUID
    sport_id: str | None
    since: date | None
    until: date | None
    limit: int


class _FakeHistory:
    """Implements `SessionHistoryPort` over an in-memory list per user."""

    def __init__(self, rows: dict[UUID, list[SessionSummary]]) -> None:
        self._rows = rows
        self.calls: list[_Call] = []

    async def list_sessions(
        self,
        user_id: UUID,
        *,
        sport_id: str | None,
        since: date | None,
        until: date | None,
        limit: int,
    ) -> Sequence[SessionSummary]:
        self.calls.append(_Call(user_id, sport_id, since, until, limit))
        rows = sorted(self._rows.get(user_id, []), key=lambda s: s.occurred_on, reverse=True)
        return [
            s
            for s in rows
            if (sport_id is None or s.sport_id == sport_id)
            and (since is None or s.occurred_on >= since)
            and (until is None or s.occurred_on <= until)
        ][:limit]


class _FakeDigests:
    """Implements `SessionDigestPort` over fixed digests, recording what it was asked for."""

    def __init__(self, found: Mapping[UUID, SessionDigest] | None = None) -> None:
        self._found = found or {}
        self.calls: list[tuple[UUID, list[UUID]]] = []

    async def digests(
        self, user_id: UUID, sessions: Sequence[SessionSummary]
    ) -> Mapping[UUID, SessionDigest]:
        self.calls.append((user_id, [listed.id for listed in sessions]))
        return {s.id: self._found[s.id] for s in sessions if s.id in self._found}


def _history(
    rows: dict[UUID, list[SessionSummary]], digests: _FakeDigests | None = None
) -> tuple[TrainingHistory, _FakeHistory]:
    fake = _FakeHistory(rows)
    return TrainingHistory(fake, default_sport_registry(), digests or _FakeDigests()), fake


def _overview(summary: SessionSummary) -> SessionOverview:
    return SessionOverview(**summary.model_dump())


async def test_sessions_come_back_newest_day_first() -> None:
    older, newer = _summary(date(2026, 10, 1)), _summary(date(2026, 10, 5))
    history, _ = _history({_USER: [older, newer]})

    outcome = await history.query(_USER, SessionQuery())

    assert outcome == SessionPage(sessions=[_overview(newer), _overview(older)], truncated=False)


# --- #665: each session's exercises --------------------------------------------------------


async def test_session_without_digest_dumps_no_exercises() -> None:
    climb = _summary(date(2026, 10, 3))
    history, _ = _history({_USER: [climb]})

    outcome = await history.query(_USER, SessionQuery())

    assert isinstance(outcome, SessionPage)
    (dumped,) = outcome.model_dump(mode="json")["sessions"]
    assert "exercises" not in dumped
    assert "exercises_truncated" not in dumped
    assert "feeling" not in dumped  # a null field is left out, as on the other results


async def test_a_session_lists_its_digest_and_says_when_it_was_cut() -> None:
    cut, whole = _summary(date(2026, 10, 3), "gym"), _summary(date(2026, 10, 2), "gym")
    digests = _FakeDigests(
        {
            cut.id: ExerciseDigest(
                lines=("Bench press: last set 80 kg \N{MULTIPLICATION SIGN} 5",), truncated=True
            ),
            whole.id: ExerciseDigest(lines=("Row: last set 8 reps",), truncated=False),
        }
    )
    history, _ = _history({_USER: [cut, whole]}, digests)

    outcome = await history.query(_USER, SessionQuery())

    assert isinstance(outcome, SessionPage)
    first, second = outcome.model_dump(mode="json")["sessions"]
    assert first["exercises"] == ["Bench press: last set 80 kg \N{MULTIPLICATION SIGN} 5"]
    assert first["exercises_truncated"] is True
    assert second["exercises"] == ["Row: last set 8 reps"]
    assert "exercises_truncated" not in second


async def test_digests_are_read_for_the_user_and_the_returned_page_only() -> None:
    rows = [_summary(date(2026, 10, day), "gym") for day in range(1, 4)]
    digests = _FakeDigests()
    history, _ = _history({_USER: rows}, digests)

    await history.query(_USER, SessionQuery(limit=2))

    assert digests.calls == [(_USER, [rows[2].id, rows[1].id])]


async def test_no_session_reads_no_digest() -> None:
    digests = _FakeDigests()
    history, _ = _history({_USER: []}, digests)

    await history.query(_USER, SessionQuery())

    assert digests.calls == []


async def test_a_page_past_the_limit_says_it_was_cut() -> None:
    rows = [_summary(date(2026, 10, day)) for day in range(1, 5)]
    history, fake = _history({_USER: rows})

    outcome = await history.query(_USER, SessionQuery(limit=3))

    assert isinstance(outcome, SessionPage)
    assert len(outcome.sessions) == 3
    assert outcome.truncated is True
    # One row past the limit tells a cut page from an exact one.
    assert fake.calls[0].limit == 4


async def test_filters_reach_the_port_for_the_given_user_only() -> None:
    history, fake = _history({_USER: [_summary(date(2026, 10, 3))]})

    await history.query(
        _USER,
        SessionQuery(sport_id="climbing", since=date(2026, 10, 1), until=date(2026, 10, 4)),
    )

    assert fake.calls == [_Call(_USER, "climbing", date(2026, 10, 1), date(2026, 10, 4), 11)]


async def test_an_unknown_sport_fails_with_the_known_sports_and_reads_nothing() -> None:
    history, fake = _history({_USER: [_summary(date(2026, 10, 3))]})

    outcome = await history.query(_USER, SessionQuery(sport_id="curling"))

    assert isinstance(outcome, SessionQueryFailed)
    assert outcome.reason == "unknown_sport"
    assert set(outcome.known_sports) == {p.id for p in default_sport_registry().all()}
    assert fake.calls == []


async def test_since_after_until_fails_and_reads_nothing() -> None:
    history, fake = _history({_USER: []})

    outcome = await history.query(
        _USER, SessionQuery(since=date(2026, 10, 5), until=date(2026, 10, 1))
    )

    assert outcome == SessionQueryFailed(reason="since_after_until")
    assert fake.calls == []


async def test_no_matching_session_is_a_failure_not_an_empty_page() -> None:
    history, _ = _history({uuid4(): [_summary(date(2026, 10, 3))]})

    outcome = await history.query(_USER, SessionQuery())

    assert outcome == SessionQueryFailed(reason="no_sessions")


@pytest.mark.parametrize("limit", [0, 51], ids=["zero", "over-max"])
def test_the_limit_is_bounded(limit: int) -> None:
    with pytest.raises(ValidationError):
        SessionQuery(limit=limit)


# --- A timed distance's pace in the exercise history (PRD 0013 B42/B46, ticket #629) ----------


class _Rowing(EmptyExercises):
    """Sees one exercise, the catalogue's rowing machine."""

    def __init__(self, name: str) -> None:
        self.exercise = Exercise(
            id=uuid4(),
            sport_id="gym",
            owner_user_id=None,
            name=name,
            default_measure=ExerciseMeasure.DISTANCE_TIME,
        )

    async def get(self, user_id: UUID, exercise_id: UUID) -> Exercise | None:
        return self.exercise if exercise_id == self.exercise.id else None


class _Logged:
    def __init__(self, entries: Sequence[ExerciseEntry]) -> None:
        self._entries = entries

    async def entries(
        self, user_id: UUID, exercise_id: UUID, *, limit: int
    ) -> Sequence[ExerciseEntry]:
        return self._entries[:limit]

    async def typed_entries(
        self, user_id: UUID, typed_name: str, *, limit: int
    ) -> Sequence[ExerciseEntry]:
        return self._entries[:limit]

    async def logged_names(
        self, user_id: UUID, name: str, *, near: float, limit: int
    ) -> Sequence[LoggedName]:
        return []


def _timed(day: date, typed: str, *sets: LoggedSet) -> ExerciseEntry:
    return ExerciseEntry(
        session_id=uuid4(),
        occurred_on=day,
        name_as_typed=typed,
        measure=ExerciseMeasure.DISTANCE_TIME,
        per_side=False,
        sets=sets,
    )


async def test_history_sets_carry_pace_per_500m_for_rowing() -> None:
    exercises = _Rowing("Rowing machine")
    logged = _Logged(
        [
            _timed(date(2026, 11, 20), "row", LoggedSet(set_no=1, distance_m=2000, duration_s=470)),
            _timed(date(2026, 11, 13), "row", LoggedSet(set_no=1, distance_m=2000, duration_s=490)),
        ]
    )

    result = await ExerciseTrainingHistory(exercises, logged).entries(_USER, exercises.exercise.id)

    assert isinstance(result, ExerciseHistoryPage)
    assert [(e.occurred_on, e.sets[0].pace) for e in result.entries] == [
        (date(2026, 11, 20), "1:57.5 /500 m"),
        (date(2026, 11, 13), "2:02.5 /500 m"),
    ]
    # The stored set is untouched; the pace sits beside it.
    assert result.entries[0].sets[0].distance_m == 2000
    assert result.entries[0].sets[0].duration_s == 470


async def test_history_sets_carry_pace_per_km_for_a_run() -> None:
    logged = _Logged(
        [
            _timed(
                date(2026, 11, 20),
                "treadmill run",
                LoggedSet(set_no=1, distance_m=5000, duration_s=1680),
            )
        ]
    )

    result = await ExerciseTrainingHistory(EmptyExercises(), logged).typed_entries(
        _USER, "treadmill run"
    )

    assert isinstance(result, ExerciseHistoryPage)
    assert result.entries[0].sets[0].pace == "5:36 /km"


async def test_history_set_without_both_has_no_pace() -> None:
    logged = _Logged(
        [
            _timed(
                date(2026, 11, 20),
                "row",
                LoggedSet(set_no=1, distance_m=2000),
                LoggedSet(set_no=2, duration_s=600),
                LoggedSet(set_no=3, distance_m=0, duration_s=600),
                LoggedSet(set_no=4, reps=8, load_kg=40),
            )
        ]
    )

    result = await ExerciseTrainingHistory(EmptyExercises(), logged).typed_entries(_USER, "row")

    assert isinstance(result, ExerciseHistoryPage)
    assert [s.pace for s in result.entries[0].sets] == [None, None, None, None]


# --- #941: cycling rides & page totals -------------------------------------------------------


async def test_query_returns_cycling_rides_and_page_totals() -> None:
    s1 = _summary(date(2026, 10, 22), "cycling")
    s2 = _summary(date(2026, 10, 21), "cycling")
    s3 = _summary(date(2026, 10, 20), "gym")
    digests = _FakeDigests(
        {
            s1.id: RideDigest(
                lines=("42.5 km, 1 h 35 min, 650 m climbing",),
                truncated=True,
                figures=RideDigestFigures(
                    rides=9,
                    distance_km=Decimal("42.505"),
                    distance_rides=2,
                    moving_time_min=95,
                    moving_time_rides=2,
                    elevation_m=650,
                    elevation_rides=1,
                ),
            ),
            s2.id: RideDigest(
                lines=("ride: no measures logged",),
                truncated=False,
                figures=RideDigestFigures(
                    rides=1,
                    distance_km=Decimal("0"),
                    distance_rides=0,
                    moving_time_min=0,
                    moving_time_rides=0,
                    elevation_m=0,
                    elevation_rides=0,
                ),
            ),
            s3.id: ExerciseDigest(lines=("Row: last set 8 reps",), truncated=False),
        }
    )
    history, _ = _history({_USER: [s1, s2, s3]}, digests)

    outcome = await history.query(_USER, SessionQuery())

    assert isinstance(outcome, SessionPage)
    dumped = outcome.model_dump(mode="json")
    first, second, third = dumped["sessions"]
    assert first["rides"] == ["42.5 km, 1 h 35 min, 650 m climbing"]
    assert first["rides_truncated"] is True
    assert "exercises" not in first
    assert second["rides"] == ["ride: no measures logged"]
    assert "rides_truncated" not in second
    assert third["exercises"] == ["Row: last set 8 reps"]
    assert "rides" not in third
    assert dumped["ride_totals"] == {
        "rides": 10,
        "distance": {"km": 42.51, "rides": 2},
        "moving_time": {"minutes": 95, "rides": 2},
        "climbing": {"m": 650, "rides": 1},
        "partial": False,
    }


async def test_query_marks_ride_totals_partial_when_page_truncated() -> None:
    newer = _summary(date(2026, 10, 22), "cycling")
    older = _summary(date(2026, 10, 21), "cycling")
    digests = _FakeDigests(
        {
            newer.id: RideDigest(
                lines=("30 km",),
                truncated=False,
                figures=RideDigestFigures(
                    rides=1,
                    distance_km=Decimal("30"),
                    distance_rides=1,
                    moving_time_min=0,
                    moving_time_rides=0,
                    elevation_m=0,
                    elevation_rides=0,
                ),
            ),
            older.id: RideDigest(
                lines=("50 km",),
                truncated=False,
                figures=RideDigestFigures(
                    rides=1,
                    distance_km=Decimal("50"),
                    distance_rides=1,
                    moving_time_min=100,
                    moving_time_rides=1,
                    elevation_m=500,
                    elevation_rides=1,
                ),
            ),
        }
    )
    history, _ = _history({_USER: [newer, older]}, digests)

    outcome = await history.query(_USER, SessionQuery(limit=1))

    assert isinstance(outcome, SessionPage)
    dumped = outcome.model_dump(mode="json")
    assert dumped["truncated"] is True
    assert dumped["ride_totals"] == {
        "rides": 1,
        "distance": {"km": 30.0, "rides": 1},
        "partial": True,
    }


async def test_query_gym_page_omits_ride_fields_and_totals() -> None:
    gym = _summary(date(2026, 10, 22), "gym")
    digests = _FakeDigests(
        {gym.id: ExerciseDigest(lines=("Squat: last set 5 reps",), truncated=False)}
    )
    history, _ = _history({_USER: [gym]}, digests)

    outcome = await history.query(_USER, SessionQuery(sport_id="gym"))

    assert isinstance(outcome, SessionPage)
    dumped = outcome.model_dump(mode="json")
    assert "ride_totals" not in dumped
    (session,) = dumped["sessions"]
    assert session["exercises"] == ["Squat: last set 5 reps"]
    assert "rides" not in session
    assert "rides_truncated" not in session


async def test_query_omits_zero_count_measures_from_ride_totals() -> None:
    ride = _summary(date(2026, 10, 22), "cycling")
    digests = _FakeDigests(
        {
            ride.id: RideDigest(
                lines=("ride: no measures logged",),
                truncated=False,
                figures=RideDigestFigures(
                    rides=1,
                    distance_km=Decimal("0"),
                    distance_rides=0,
                    moving_time_min=0,
                    moving_time_rides=0,
                    elevation_m=0,
                    elevation_rides=0,
                ),
            )
        }
    )
    history, _ = _history({_USER: [ride]}, digests)

    outcome = await history.query(_USER, SessionQuery(sport_id="cycling"))

    assert isinstance(outcome, SessionPage)
    assert outcome.model_dump(mode="json")["ride_totals"] == {"rides": 1, "partial": False}
