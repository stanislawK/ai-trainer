"""Unit tests for climbing sessions in History (PRD 0015 B4, F3, tickets #977 and #978)."""

from collections.abc import Sequence
from datetime import UTC, date, datetime
from uuid import UUID, uuid4

import pytest

from ai_trainer.application.session_history import (
    ClimbingSessionEdit,
    GymSessionHistory,
    SessionHistory,
)
from ai_trainer.domain.history import (
    HistoryClimbing,
    SessionNotEditableError,
    StoredClimbingSession,
    StoredGymSession,
    StoredRideSession,
)
from ai_trainer.domain.sports.climbing.payload import (
    CLIMBING_PAYLOAD_VERSION,
    ClimbingActivity,
    Grade,
)
from ai_trainer.domain.sports.gym.payload import Exercise, GymSet
from ai_trainer.domain.training import SessionSpan
from ai_trainer.domain.venues import Discipline, NumbersGrading, Venue
from tests.unit.test_session_history import FakeEditor


def _span(day: date, logged_at: datetime, *, venue_id: UUID | None = None) -> SessionSpan:
    return SessionSpan(
        id=uuid4(),
        occurred_on=day,
        first_logged_at=logged_at,
        last_logged_at=logged_at,
        athlete_venue_id=venue_id,
    )


def _murall() -> Venue:
    return Venue(
        id=uuid4(),
        name="Murall",
        disciplines=(Discipline.BOULDER, Discipline.LEAD),
        boulder_grading=NumbersGrading(min=1, max=9),
    )


class _FakeGym:
    def __init__(self, *sessions: StoredGymSession) -> None:
        self._sessions = sessions

    async def list_sessions(self, user_id: UUID) -> Sequence[StoredGymSession]:
        return self._sessions

    async def get_session(self, user_id: UUID, session_id: UUID) -> StoredGymSession | None:
        return next((s for s in self._sessions if s.span.id == session_id), None)


class _FakeRides:
    def __init__(self, *sessions: StoredRideSession) -> None:
        self._sessions = sessions

    async def list_sessions(self, user_id: UUID) -> Sequence[StoredRideSession]:
        return self._sessions

    async def get_session(self, user_id: UUID, session_id: UUID) -> StoredRideSession | None:
        return next((s for s in self._sessions if s.span.id == session_id), None)


class _FakeClimbing:
    def __init__(self, *sessions: StoredClimbingSession) -> None:
        self._sessions = sessions
        self.asked_for: list[UUID] = []

    async def list_sessions(self, user_id: UUID) -> Sequence[StoredClimbingSession]:
        self.asked_for.append(user_id)
        return self._sessions

    async def get_session(self, user_id: UUID, session_id: UUID) -> StoredClimbingSession | None:
        return next((s for s in self._sessions if s.span.id == session_id), None)


def _gym_session(day: date, logged_at: datetime) -> StoredGymSession:
    return StoredGymSession(
        span=_span(day, logged_at),
        updated_at=logged_at,
        exercises=(Exercise(name_as_typed="Pull-up", measure="reps", sets=[GymSet(reps=8)]),),
        labels={},
    )


def _ride_session(day: date, logged_at: datetime) -> StoredRideSession:
    return StoredRideSession(
        span=_span(day, logged_at),
        updated_at=logged_at,
        rides=(),
    )


def _climb_session(
    day: date,
    logged_at: datetime,
    *,
    venue: Venue | None = None,
    unreadable: bool = False,
) -> StoredClimbingSession:
    climbs = (
        ()
        if unreadable
        else (
            ClimbingActivity(
                kind="boulder",
                count=2,
                grade=Grade(original="6" if venue else "6A", scale="gym" if venue else "font"),
            ),
        )
    )
    return StoredClimbingSession(
        span=_span(day, logged_at, venue_id=venue.id if venue else None),
        updated_at=logged_at,
        activities=climbs,
        venue=venue,
        unreadable=unreadable,
        duration_min=90,
        rpe=7,
    )


async def test_session_history_merges_climbing_gym_and_cycling_newest_first() -> None:
    day = date(2026, 12, 25)
    earlier = date(2026, 12, 24)
    murall = _murall()
    climb_evening = _climb_session(day, datetime(2026, 12, 25, 17, 10, tzinfo=UTC), venue=murall)
    ride_morning = _ride_session(day, datetime(2026, 12, 25, 9, 0, tzinfo=UTC))
    gym_prev = _gym_session(earlier, datetime(2026, 12, 24, 18, 0, tzinfo=UTC))
    climbing = _FakeClimbing(climb_evening)
    user_id = uuid4()

    history = SessionHistory(
        GymSessionHistory(_FakeGym(gym_prev)),
        _FakeRides(ride_morning),
        climbing,
    )
    listed = await history.list(user_id, "Europe/Warsaw")

    assert [s.id for s in listed] == [
        climb_evening.span.id,
        ride_morning.span.id,
        gym_prev.span.id,
    ]
    assert [s.sport_id for s in listed] == ["climbing", "cycling", "gym"]
    first = listed[0]
    assert isinstance(first, HistoryClimbing)
    assert first.time.isoformat() == "18:10:00"
    assert first.venue == murall
    assert first.editable is True
    assert first.unreadable is False
    assert climbing.asked_for == [user_id]


async def test_unreadable_climbing_session_preserves_flag_and_is_not_editable() -> None:
    day = date(2026, 12, 19)
    stored = _climb_session(day, datetime(2026, 12, 19, 14, 20, tzinfo=UTC), unreadable=True)
    history = SessionHistory(
        GymSessionHistory(_FakeGym()),
        _FakeRides(),
        _FakeClimbing(stored),
    )

    [listed] = await history.list(uuid4(), "UTC")

    assert isinstance(listed, HistoryClimbing)
    assert listed.unreadable is True
    assert listed.activities == ()
    assert listed.editable is False


async def test_climbing_edit_reads_a_changed_grade_with_the_sessions_gym() -> None:
    logged_at = datetime(2026, 12, 25, 17, 10, tzinfo=UTC)
    stored = _climb_session(date(2026, 12, 25), logged_at, venue=_murall())
    editor = FakeEditor()

    await ClimbingSessionEdit(_FakeClimbing(stored), editor).save(
        uuid4(),
        stored.span.id,
        {"activities": [{"count": "3", "grade": "7", "style": "flash"}]},
        version=logged_at.isoformat(),
    )

    [(session_id, sport_id, payload)] = editor.saved
    assert (session_id, sport_id) == (stored.span.id, "climbing")
    assert payload["activities"] == [
        ClimbingActivity(
            kind="boulder", count=3, grade=Grade(original="7", scale="gym"), style="flash"
        ).model_dump(mode="json")
    ]
    assert editor.versions == [logged_at]
    assert editor.payload_versions == [CLIMBING_PAYLOAD_VERSION]
    assert editor.lengths == [None]


async def test_unreadable_climbing_session_is_refused_before_the_editor() -> None:
    logged_at = datetime(2026, 12, 19, 14, 20, tzinfo=UTC)
    stored = _climb_session(date(2026, 12, 19), logged_at, unreadable=True)
    editor = FakeEditor()

    with pytest.raises(SessionNotEditableError):
        await ClimbingSessionEdit(_FakeClimbing(stored), editor).save(
            uuid4(), stored.span.id, {}, version=logged_at.isoformat()
        )

    assert editor.saved == []
