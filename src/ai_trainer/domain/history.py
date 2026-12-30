"""A saved session as the History page reads it (PRD 0015 F3, B4, tickets #515 and #932): its day
and local time, and its exercises or rides in the shape of the sport's payload, so the page
formats them like the chat's logged card does."""

from collections.abc import Mapping, Sequence
from datetime import date, datetime, time
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from ai_trainer.domain.exercises import ExerciseLabel
from ai_trainer.domain.sports.climbing.payload import CLIMBING_SPORT_ID, LoggedActivity, climbs_of
from ai_trainer.domain.sports.cycling.imports import CYCLING_SPORT_ID
from ai_trainer.domain.sports.cycling.payload import Ride
from ai_trainer.domain.sports.gym.names import GYM_SPORT_ID
from ai_trainer.domain.sports.gym.payload import Exercise
from ai_trainer.domain.training import SessionSpan
from ai_trainer.domain.venues import Venue


class StoredGymSession(BaseModel):
    """What a reader returns for one session: the span of its logs (in UTC) and its entries in
    the order logged. `labels` names the entries settled to a catalogue or custom exercise, by
    the name as typed. `updated_at` is the session row's, which the edit form posts back to
    detect a change made meanwhile (ticket #516)."""

    model_config = ConfigDict(frozen=True)

    span: SessionSpan
    updated_at: datetime
    exercises: tuple[Exercise, ...]
    labels: Mapping[str, ExerciseLabel]
    # The session's length and effort, left `None` when not given (B41, ticket #627).
    duration_min: int | None = None
    rpe: int | None = None


class HistorySession(BaseModel):
    """A stored gym session for the athlete: `day` is the day it happened on, `time` is when its
    first log was sent, in the athlete's timezone (ADR-0014), and `start` that same moment, which
    orders the day's sessions. `updated_at` is the session row's last write, in UTC, as the edit
    form's version token (ticket #516). `sport_id` names the sport's templates."""

    model_config = ConfigDict(frozen=True)

    sport_id: str = GYM_SPORT_ID
    id: UUID
    day: date
    time: time
    start: datetime
    updated_at: datetime
    exercises: tuple[Exercise, ...]
    labels: Mapping[str, ExerciseLabel]
    duration_min: int | None = None
    rpe: int | None = None

    @property
    def editable(self) -> bool:
        return True


# The longest session `training_sessions.duration_min` holds.
_MAX_DURATION_MIN = 1440


class SessionLength(BaseModel):
    """A session's length as an edit leaves it, `None` when there is none to state."""

    model_config = ConfigDict(frozen=True)

    duration_min: int | None


def _moving_total(rides: Sequence[Ride]) -> int:
    return sum(ride.moving_time_min or 0 for ride in rides)


class StoredRideSession(BaseModel):
    """What a reader returns for one cycling session: the span of its logs (in UTC), when it
    started when that is known, and its rides in the order logged. `rides` is empty when the
    stored payload no longer reads. `updated_at` is the session row's, as in
    `StoredGymSession`."""

    model_config = ConfigDict(frozen=True)

    span: SessionSpan
    updated_at: datetime
    started_at: datetime | None = None
    rides: tuple[Ride, ...]
    duration_min: int | None = None
    rpe: int | None = None

    def length_after(self, edited: Sequence[Ride]) -> SessionLength | None:
        """The session's length once its rides are `edited`, or `None` to leave it as it is
        (ADR-0032, ticket #933). A length equal to the moving time is that same time stored
        twice, as an import does, so it follows the new total; any other the athlete stated."""
        if self.duration_min != _moving_total(self.rides):
            return None
        total = _moving_total(edited)
        return SessionLength(duration_min=total if 1 <= total <= _MAX_DURATION_MIN else None)


class HistoryRide(BaseModel):
    """A stored cycling session for the athlete, as `HistorySession` is for the gym. `start` is
    when it started when that is known, else when its first log was sent: the rides of one
    import share one log time, which says when they were imported, not ridden. `updated_at` is
    the edit form's version token (ticket #933)."""

    model_config = ConfigDict(frozen=True)

    sport_id: str = CYCLING_SPORT_ID
    id: UUID
    day: date
    time: time
    start: datetime
    updated_at: datetime
    rides: tuple[Ride, ...]
    duration_min: int | None = None
    rpe: int | None = None

    @property
    def other_duration_min(self) -> int | None:
        """The session's length when it says more than the rides' moving time already does."""
        return None if self.duration_min == _moving_total(self.rides) else self.duration_min

    @property
    def editable(self) -> bool:
        """A ride whose payload no longer reads has nothing to edit (ticket #933)."""
        return bool(self.rides)


class StoredClimbingSession(BaseModel):
    """What a reader returns for one climbing session: the span of its logs (in UTC), its climbs
    and drills in the order logged, and the gym's full grading when still present. `activities` is
    empty and `unreadable` is True when the stored payload no longer reads."""

    model_config = ConfigDict(frozen=True)

    span: SessionSpan
    updated_at: datetime
    activities: tuple[LoggedActivity, ...]
    venue: Venue | None = None
    unreadable: bool = False
    duration_min: int | None = None
    rpe: int | None = None


class HistoryClimbing(BaseModel):
    """A stored climbing session for the athlete, as `HistorySession` is for the gym (ticket
    #977). `updated_at` is the edit form's version token (ticket #978)."""

    model_config = ConfigDict(frozen=True)

    sport_id: str = CLIMBING_SPORT_ID
    id: UUID
    day: date
    time: time
    start: datetime
    updated_at: datetime
    activities: tuple[LoggedActivity, ...]
    venue: Venue | None = None
    unreadable: bool = False
    duration_min: int | None = None
    rpe: int | None = None

    @property
    def editable(self) -> bool:
        """A session whose payload no longer reads has nothing to edit (ticket #978), and a
        drill has no edit fields yet (#983)."""
        return bool(climbs_of(self.activities))


# One item of History's list; each sport brings its own shape.
type ListedSession = HistorySession | HistoryRide | HistoryClimbing


class SessionEditError(Exception):
    """The athlete's edit of a saved session has values the payload model rejects (B4, B38,
    ticket #516). `fields` names each one as the edit form does, e.g.
    `activities.0.sets.1.reps`; the session is left as it was."""

    def __init__(self, fields: frozenset[str]) -> None:
        super().__init__(f"invalid fields: {sorted(fields)}")
        self.fields = fields


class SessionNotEditableError(Exception):
    """The saved session's rows no longer read as a payload a later rule accepts, so it can't
    be edited as it is (ticket #516); its rows stay as they are."""


class SessionChangedError(Exception):
    """The saved session changed since its edit form was rendered, e.g. a log was added or
    undone meanwhile, or the form's version token is missing (ticket #516); nothing is
    written."""
