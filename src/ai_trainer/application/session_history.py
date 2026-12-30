"""The History page's read model and the athlete's edit and delete of a saved session (PRD 0015 F3,
B4, B38, tickets #515, #516, #518, #932, #933, #977 and #978): the athlete's saved gym sessions,
rides and climbing sessions, newest first, with the time of day in their timezone (ADR-0014), an
edit of one session's exercises and sets, its rides, or its climbs, validated as the draft edit is,
and a delete of one session."""

from collections.abc import Mapping, Sequence
from datetime import datetime, time
from typing import Protocol
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import JsonValue, ValidationError

from ai_trainer.application.ports.climbing_history import ClimbingSessionReaderPort
from ai_trainer.application.ports.cycling_history import RideSessionReaderPort
from ai_trainer.application.ports.gym_history import (
    GymSessionReaderPort,
    SessionDeleterPort,
    SessionEditorPort,
)
from ai_trainer.domain.history import (
    HistoryClimbing,
    HistoryRide,
    HistorySession,
    ListedSession,
    SessionChangedError,
    SessionEditError,
    SessionNotEditableError,
    StoredClimbingSession,
    StoredGymSession,
    StoredRideSession,
)
from ai_trainer.domain.sports.climbing.edit import apply_climbing_edit
from ai_trainer.domain.sports.climbing.payload import (
    CLIMBING_PAYLOAD_VERSION,
    CLIMBING_SPORT_ID,
    ClimbingPayload,
    climbs_of,
)
from ai_trainer.domain.sports.cycling.edit import apply_cycling_edit
from ai_trainer.domain.sports.cycling.imports import CYCLING_SPORT_ID
from ai_trainer.domain.sports.cycling.payload import CyclingPayload
from ai_trainer.domain.sports.gym.edit import apply_gym_edit
from ai_trainer.domain.sports.gym.names import GYM_SPORT_ID
from ai_trainer.domain.sports.gym.payload import GymPayload
from ai_trainer.domain.training import SessionNotFoundError


def _clock_time(moment: datetime, timezone: ZoneInfo) -> time:
    return moment.astimezone(timezone).time().replace(microsecond=0)


def _local(stored: StoredGymSession, timezone: ZoneInfo) -> HistorySession:
    return HistorySession(
        id=stored.span.id,
        day=stored.span.occurred_on,
        time=_clock_time(stored.span.first_logged_at, timezone),
        start=stored.span.first_logged_at,
        updated_at=stored.updated_at,
        exercises=stored.exercises,
        labels=stored.labels,
        duration_min=stored.duration_min,
        rpe=stored.rpe,
    )


def _local_ride(stored: StoredRideSession, timezone: ZoneInfo) -> HistoryRide:
    start = stored.started_at or stored.span.first_logged_at
    return HistoryRide(
        id=stored.span.id,
        day=stored.span.occurred_on,
        time=_clock_time(start, timezone),
        start=start,
        updated_at=stored.updated_at,
        rides=stored.rides,
        duration_min=stored.duration_min,
        rpe=stored.rpe,
    )


def _local_climbing(stored: StoredClimbingSession, timezone: ZoneInfo) -> HistoryClimbing:
    start = stored.span.first_logged_at
    return HistoryClimbing(
        id=stored.span.id,
        day=stored.span.occurred_on,
        time=_clock_time(start, timezone),
        start=start,
        updated_at=stored.updated_at,
        activities=stored.activities,
        venue=stored.venue,
        unreadable=stored.unreadable,
        duration_min=stored.duration_min,
        rpe=stored.rpe,
    )


def _zone(name: str) -> ZoneInfo:
    """The athlete's zone, UTC when the stored name is unknown (ADR-0014)."""
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError, ValueError:
        return ZoneInfo("UTC")


class GymSessionHistory:
    def __init__(self, reader: GymSessionReaderPort) -> None:
        self._reader = reader

    async def list(self, user_id: UUID, timezone: str) -> Sequence[HistorySession]:
        """The user's sessions, the latest day first, and within a day the latest start."""
        stored = await self._reader.list_sessions(user_id)
        ordered = sorted(
            stored,
            key=lambda session: (session.span.occurred_on, session.span.first_logged_at),
            reverse=True,
        )
        zone = _zone(timezone)
        return [_local(session, zone) for session in ordered]

    async def get(self, user_id: UUID, session_id: UUID, timezone: str) -> HistorySession | None:
        """One of the user's sessions, or `None` for an unknown one or another user's."""
        stored = await self._reader.get_session(user_id, session_id)
        return None if stored is None else _local(stored, _zone(timezone))


class SessionHistory:
    """Every sport History lists, in one list (tickets #932 and #977)."""

    def __init__(
        self,
        gym: GymSessionHistory,
        rides: RideSessionReaderPort,
        climbing: ClimbingSessionReaderPort,
    ) -> None:
        self._gym = gym
        self._rides = rides
        self._climbing = climbing

    async def list(self, user_id: UUID, timezone: str) -> Sequence[ListedSession]:
        """The user's gym sessions, rides and climbing sessions, the latest day first, and within
        a day the latest start. A session with no known start counts from its first log, so one
        logged a day late comes first on its day, whatever its clock time."""
        zone = _zone(timezone)
        rides = [_local_ride(stored, zone) for stored in await self._rides.list_sessions(user_id)]
        climbs = [
            _local_climbing(stored, zone) for stored in await self._climbing.list_sessions(user_id)
        ]
        return sorted(
            [*await self._gym.list(user_id, timezone), *rides, *climbs],
            # Rides of one import can share a start; the ID keeps their order between page loads.
            key=lambda session: (session.day, session.start, session.id),
            reverse=True,
        )


def _without_names(changes: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
    """The edit without any exercise's name: History never renames or remaps an exercise (B37
    stays with the chat's exercise card), so each entry keeps its exercise (ticket #516)."""
    rows = changes.get("activities")
    if not isinstance(rows, list):
        return dict(changes)
    return {
        **changes,
        "activities": [
            {key: value for key, value in row.items() if key != "name"}
            if isinstance(row, dict)
            else row
            for row in rows
        ],
    }


def _fields(error: ValidationError) -> frozenset[str]:
    """Each rejected field as the edit form names it, e.g. `activities.0.sets.1.reps`."""
    return frozenset(".".join(str(part) for part in detail["loc"]) for detail in error.errors())


def _version(token: str | None, session_id: UUID) -> datetime:
    """The session's `updated_at` as its edit form was rendered; a missing, unreadable or
    naive token reads as a change made meanwhile (ticket #516)."""
    try:
        version = datetime.fromisoformat(token or "")
    except ValueError:
        raise SessionChangedError(session_id) from None
    if version.tzinfo is None:
        raise SessionChangedError(session_id)
    return version


class SportSessionEdit(Protocol):
    """One sport's edit of a saved session (tickets #516, #933 and #978)."""

    async def save(
        self,
        user_id: UUID,
        session_id: UUID,
        changes: Mapping[str, JsonValue],
        *,
        version: str | None,
    ) -> None:
        """Applies the athlete's form and saves the result. Raises `SessionNotFoundError` for a
        session that isn't the user's or isn't of this sport."""
        ...


class SessionEdit:
    """The athlete's edit of one saved session, whatever its sport: each sport's edit in turn,
    until one knows the session (ticket #933)."""

    def __init__(self, *edits: SportSessionEdit) -> None:
        self._edits = edits

    async def save(
        self,
        user_id: UUID,
        session_id: UUID,
        changes: Mapping[str, JsonValue],
        *,
        version: str | None,
    ) -> None:
        """Raises what the session's own sport raises, and `SessionNotFoundError` when no sport
        knows the session."""
        for edit in self._edits:
            try:
                await edit.save(user_id, session_id, changes, version=version)
            except SessionNotFoundError:
                continue
            return
        raise SessionNotFoundError(session_id)


class GymSessionEdit:
    """The athlete's edit of one saved gym session (B4, ticket #516)."""

    def __init__(self, reader: GymSessionReaderPort, editor: SessionEditorPort) -> None:
        self._reader = reader
        self._editor = editor

    async def save(
        self,
        user_id: UUID,
        session_id: UUID,
        changes: Mapping[str, JsonValue],
        *,
        version: str | None,
    ) -> None:
        """Applies the athlete's form to the session's stored exercises as the draft edit does
        (B38: a field left out stays, a blank one is cleared, never 0) and saves the result.
        `version` is the session's `updated_at` the form was rendered with. Raises
        `SessionNotFoundError` for an unknown session or another user's,
        `SessionNotEditableError` when it has no exercises or its rows no longer read,
        `SessionEditError` naming every rejected field, and `SessionChangedError` when the
        session changed since the form was rendered; none of the last three writes anything."""
        stored = await self._reader.get_session(user_id, session_id)
        if stored is None:
            raise SessionNotFoundError(session_id)
        if not stored.exercises:
            raise SessionNotEditableError(session_id)
        try:
            current = GymPayload.model_validate(
                {"activities": [exercise.model_dump(mode="json") for exercise in stored.exercises]}
            )
        except ValidationError:
            raise SessionNotEditableError(session_id) from None
        try:
            edited = apply_gym_edit(current.model_dump(mode="json"), _without_names(changes))
        except ValidationError as error:
            raise SessionEditError(_fields(error)) from None
        await self._editor.replace_activities(
            user_id,
            session_id,
            sport_id=GYM_SPORT_ID,
            payload=edited.model_dump(mode="json"),
            expected_updated_at=_version(version, session_id),
        )


class RideSessionEdit:
    """The athlete's edit of one saved cycling session (B4, ticket #933)."""

    def __init__(self, reader: RideSessionReaderPort, editor: SessionEditorPort) -> None:
        self._reader = reader
        self._editor = editor

    async def save(
        self,
        user_id: UUID,
        session_id: UUID,
        changes: Mapping[str, JsonValue],
        *,
        version: str | None,
    ) -> None:
        """Applies the athlete's form to the session's stored rides as the draft edit does: zones,
        imported metrics and source stay, and the session's length follows a changed moving time
        when it was that same time (ADR-0032). `version` and the errors are `GymSessionEdit`'s,
        with `SessionNotEditableError` for a payload that no longer reads."""
        stored = await self._reader.get_session(user_id, session_id)
        if stored is None:
            raise SessionNotFoundError(session_id)
        if not stored.rides:
            raise SessionNotEditableError(session_id)
        current = CyclingPayload(activities=list(stored.rides))
        try:
            edited = apply_cycling_edit(current.model_dump(mode="json"), changes)
        except ValidationError as error:
            raise SessionEditError(_fields(error)) from None
        await self._editor.replace_activities(
            user_id,
            session_id,
            sport_id=CYCLING_SPORT_ID,
            payload=edited.model_dump(mode="json"),
            expected_updated_at=_version(version, session_id),
            length=stored.length_after(edited.activities),
        )


class ClimbingSessionEdit:
    """The athlete's edit of one saved climbing session (B4, B28, ticket #978)."""

    def __init__(self, reader: ClimbingSessionReaderPort, editor: SessionEditorPort) -> None:
        self._reader = reader
        self._editor = editor

    async def save(
        self,
        user_id: UUID,
        session_id: UUID,
        changes: Mapping[str, JsonValue],
        *,
        version: str | None,
    ) -> None:
        """Applies the athlete's form to the session's stored climbs as the draft edit does: a
        changed grade is read with the session's own gym, whatever the form posts, and an
        unchanged one keeps its scale (ADR-0014, ADR-0027). An older payload is saved as the
        current version, whose scales the edit may use. `version` and the errors are
        `GymSessionEdit`'s, with `SessionNotEditableError` for a payload that no longer reads or
        holds only drills, which have no edit fields yet (#983)."""
        stored = await self._reader.get_session(user_id, session_id)
        if stored is None:
            raise SessionNotFoundError(session_id)
        if not climbs_of(stored.activities):
            raise SessionNotEditableError(session_id)
        current = ClimbingPayload(activities=list(stored.activities))
        try:
            edited = apply_climbing_edit(
                current.model_dump(mode="json"), changes, venue=stored.venue
            )
        except ValidationError as error:
            raise SessionEditError(_fields(error)) from None
        await self._editor.replace_activities(
            user_id,
            session_id,
            sport_id=CLIMBING_SPORT_ID,
            payload=edited.model_dump(mode="json"),
            expected_updated_at=_version(version, session_id),
            payload_version=CLIMBING_PAYLOAD_VERSION,
        )


class GymSessionDelete:
    """The athlete's delete of one saved session from History (B4, ticket #518)."""

    def __init__(self, deleter: SessionDeleterPort) -> None:
        self._deleter = deleter

    async def delete(self, user_id: UUID, session_id: UUID) -> None:
        """Deletes the session for good, after the athlete confirmed it in History. Raises
        `SessionNotFoundError` for an unknown session, another user's, or one already deleted
        (another tab's delete), and then deletes nothing."""
        await self._deleter.delete(user_id, session_id)
