"""Gym past-session copier (ADR-0032, ticket #953): reads the authenticated athlete's saved gym
sessions from `gym_exercise_entries` and `gym_sets` via `SqlAlchemyGymSessionReader` and builds
pre-settled `SessionDraft` objects targeting a new date."""

from collections.abc import Sequence
from datetime import date
from typing import Protocol
from uuid import UUID

from ai_trainer.application.ports.gym_history import (
    GymSessionRangeReaderPort,
    GymSessionReaderPort,
)
from ai_trainer.application.ports.past_session_copy import CopyableSession
from ai_trainer.domain.history import StoredGymSession
from ai_trainer.domain.sports.base import DateSource
from ai_trainer.domain.sports.gym.payload import GYM_PAYLOAD_VERSION, GymPayload
from ai_trainer.domain.training import SessionDraft

_MAX_SUMMARY_EXERCISES = 3


class _GymSessionCopyReader(GymSessionReaderPort, GymSessionRangeReaderPort, Protocol):
    """Combined gym session reader port satisfied by `SqlAlchemyGymSessionReader`."""


def _session_summary(session: StoredGymSession) -> tuple[str, int]:
    """Pure-data exercise summary for choice-card params (G5 / ADR-0015): up to 3 canonical or
    typed names joined by `, `, plus the count of remaining exercises (0 when <= 3)."""
    names = [
        session.labels[exercise.name_as_typed].name
        if exercise.name_as_typed in session.labels
        else exercise.name_as_typed
        for exercise in session.exercises
    ]
    shown = names[:_MAX_SUMMARY_EXERCISES]
    extra = max(0, len(names) - _MAX_SUMMARY_EXERCISES)
    return ", ".join(shown), extra


def build_copied_gym_draft(
    session: StoredGymSession,
    *,
    target_date: date,
    date_source: DateSource,
    timezone: str,
) -> SessionDraft:
    """Builds a `SessionDraft` from a saved gym session, targeting `target_date` and preserving
    every exercise, set, measure, machine setting, circuit/round, duration, and RPE."""
    payload = GymPayload(activities=list(session.exercises)).model_dump(mode="json")
    return SessionDraft(
        occurred_on=target_date,
        date_source=date_source,
        timezone=timezone,
        duration_min=session.duration_min,
        rpe=session.rpe,
        copied_from=session.span.occurred_on,
        payload=payload,
    )


def _all_exercise_names(session: StoredGymSession) -> tuple[str, ...]:
    names: list[str] = []
    for exercise in session.exercises:
        names.append(exercise.name_as_typed)
        label = session.labels.get(exercise.name_as_typed)
        if label is not None and label.name != exercise.name_as_typed:
            names.append(label.name)
    return tuple(names)


def _to_copyable(session: StoredGymSession) -> CopyableSession:
    summary, extra_count = _session_summary(session)
    payload = GymPayload(activities=list(session.exercises)).model_dump(mode="json")
    return CopyableSession(
        session_id=session.span.id,
        occurred_on=session.span.occurred_on,
        first_logged_at=session.span.first_logged_at,
        summary=summary,
        extra_count=extra_count,
        payload=payload,
        payload_version=GYM_PAYLOAD_VERSION,
        duration_min=session.duration_min,
        rpe=session.rpe,
        exercise_names=_all_exercise_names(session),
    )


class GymPastSessionCopier:
    """Implements `PastSessionCopierPort` for gym sessions over `SqlAlchemyGymSessionReader`."""

    def __init__(self, reader: _GymSessionCopyReader) -> None:
        self._reader = reader

    async def list_on_date(self, user_id: UUID, *, source_date: date) -> Sequence[CopyableSession]:
        sessions = await self._reader.list_sessions_in_range(
            user_id, start_date=source_date, end_date=source_date
        )
        non_empty = sorted(
            (session for session in sessions if session.exercises),
            key=lambda session: session.span.first_logged_at,
        )
        return [_to_copyable(session) for session in non_empty]

    async def get_session(self, user_id: UUID, session_id: UUID) -> CopyableSession | None:
        session = await self._reader.get_session(user_id, session_id)
        if session is None or not session.exercises:
            return None
        return _to_copyable(session)

    def build_draft(
        self,
        session: CopyableSession,
        *,
        target_date: date,
        date_source: DateSource,
        timezone: str,
    ) -> tuple[SessionDraft, int]:
        draft = SessionDraft(
            occurred_on=target_date,
            date_source=date_source,
            timezone=timezone,
            duration_min=session.duration_min,
            rpe=session.rpe,
            copied_from=session.occurred_on,
            payload=dict(session.payload),
        )
        return draft, session.payload_version
