"""Deterministic scheduling of training plans (ADR-0043 *Decision* 2, PRD 0019 B10, B12): where
a plan's sessions fall, where two sports collide, and `Move day` / `Skip`. Nothing here reads a
clock, stores anything or calls a model; the caller passes the athlete's local today."""

from collections.abc import Iterator, Mapping, Sequence
from datetime import date, timedelta
from enum import StrEnum
from itertools import combinations
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from ai_trainer.domain.plan_inputs import MAX_WEEKS, MIN_WEEKS
from ai_trainer.domain.plans import PlanSession, TrainingPlan
from ai_trainer.domain.report import SportSchedule

MAX_MOVE_OPTIONS = 3


class ScheduleError(Exception):
    """A scheduling request that can't be done."""


class WeekOutOfRangeError(ScheduleError):
    """The plan has no week with this number."""


class ScheduleDateError(ScheduleError):
    """A date outside the plan or in the past, or a plan length outside 4 to 12 weeks."""


class PlanSessionNotFoundError(ScheduleError):
    """The plan has no such session."""


class SessionNotPlannedError(ScheduleError):
    """Only a session still `planned` can be moved or skipped."""


class MissingAvailabilityError(ScheduleError):
    """The athlete hasn't said how often or how long to train (B57: ask, never assume)."""

    def __init__(self, missing: tuple[str, ...]) -> None:
        super().__init__(", ".join(missing))
        self.missing = missing


class BodyLoad(StrEnum):
    """What a session's `workout["heavy"]` may name."""

    PULLING = "pulling"
    LEGS = "legs"


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True)


class Slot(_Frozen):
    """A place in a new plan for one session."""

    week_number: int
    scheduled_date: date
    duration_min: int


class MoveOption(_Frozen):
    """Moving this session to `new_date` leaves it clear of every conflict."""

    plan_id: UUID
    session_id: UUID
    new_date: date


class Conflict(_Frozen):
    """Two sports loading the same part of the body on the same or adjacent days."""

    sessions: tuple[PlanSession, PlanSession]
    loads: tuple[BodyLoad, ...]
    options: tuple[MoveOption, ...]


class SessionChange(_Frozen):
    """The plan with one session changed, for the athlete to confirm."""

    plan: TrainingPlan
    before: PlanSession
    after: PlanSession


def week_window(start_date: date, week_number: int, weeks_count: int) -> tuple[date, date]:
    """The first and last day of the plan's week."""
    if not 1 <= week_number <= weeks_count:
        raise WeekOutOfRangeError(f"week {week_number} of {weeks_count}")
    first = start_date + timedelta(weeks=week_number - 1)
    return first, first + timedelta(days=6)


def week_number_on(start_date: date, day: date, weeks_count: int) -> int:
    """Which week of the plan `day` is in."""
    days = (day - start_date).days
    if not 0 <= days < 7 * weeks_count:
        raise ScheduleDateError(f"{day} is outside the plan")
    return days // 7 + 1


def _gaps(weekdays: Sequence[int]) -> list[int]:
    """The days from each weekday to the next, round the week, shortest first."""
    ordered = sorted(weekdays)
    return sorted((b - a) % 7 or 7 for a, b in zip(ordered, ordered[1:] + ordered[:1], strict=True))


def _spread_days(preferred: Sequence[int], count: int) -> tuple[int, ...]:
    """`count` weekdays, preferred ones first, as far apart as they can be."""
    kept = tuple(sorted(set(preferred)))
    if len(kept) >= count:
        return max(combinations(kept, count), key=_gaps)
    others = [day for day in range(7) if day not in kept]
    extra = max(combinations(others, count - len(kept)), key=lambda more: _gaps(kept + more))
    return kept + extra


def place_sessions(
    start_date: date, weeks_count: int, schedule: SportSchedule, *, today: date
) -> tuple[Slot, ...]:
    """A slot for each session of a new plan, in date order. Week *n* is the seven days from
    `start_date + 7(n-1)`, whatever weekday the plan starts on."""
    if not MIN_WEEKS <= weeks_count <= MAX_WEEKS:
        raise ScheduleDateError(f"a plan of {weeks_count} weeks")
    if start_date < today:
        raise ScheduleDateError(f"{start_date} is in the past")
    count, minutes = schedule.planned_sessions, schedule.session_minutes
    if count is None or minutes is None:
        known = {"sessions_per_week": count, "session_minutes": minutes}
        raise MissingAvailabilityError(tuple(name for name, v in known.items() if v is None))
    # With no preference the first day is the start's own, and the rest spread from it.
    preferred = schedule.preferred_days or (start_date.weekday(),)
    weekdays = _spread_days(preferred, min(count, 7))
    offsets = sorted((weekday - start_date.weekday()) % 7 for weekday in weekdays)
    return tuple(
        Slot(
            week_number=week + 1,
            scheduled_date=start_date + timedelta(weeks=week, days=offset),
            duration_min=minutes,
        )
        for week in range(weeks_count)
        for offset in offsets
    )


def _loads(session: PlanSession) -> frozenset[BodyLoad]:
    """What the session loads heavily. Anything else in the marker is ignored."""
    marked = session.workout.get("heavy")
    if not isinstance(marked, list):
        return frozenset()
    return frozenset(load for load in BodyLoad if load.value in marked)


def _clashes(session: PlanSession, other: PlanSession) -> bool:
    return (
        session.sport_id != other.sport_id
        and "skipped" not in (session.status, other.status)
        and abs((session.scheduled_date - other.scheduled_date).days) <= 1
        and bool(_loads(session) & _loads(other))
    )


def _is_upcoming(session: PlanSession, today: date) -> bool:
    return session.status == "planned" and session.scheduled_date >= today


class _Calendar:
    """The active plans' sessions, and the athlete's local today."""

    def __init__(
        self,
        plans: Sequence[TrainingPlan],
        today: date,
        preferred_days: Mapping[str, Sequence[int]],
    ) -> None:
        self._today = today
        self._preferred = preferred_days
        self._sessions = sorted(
            (
                (plan, session)
                for plan in plans
                if plan.status == "active"
                for session in plan.sessions
            ),
            key=lambda item: (item[1].scheduled_date, item[1].sport_id),
        )

    def conflicts(self) -> Iterator[Conflict]:
        for (plan, first), (other_plan, second) in combinations(self._sessions, 2):
            upcoming = _is_upcoming(first, self._today) or _is_upcoming(second, self._today)
            if not (upcoming and _clashes(first, second)):
                continue
            # The later session is the one offered a move first.
            options = (
                *self._moves(other_plan, second),
                *self._moves(plan, first),
            )
            yield Conflict(
                sessions=(first, second),
                loads=tuple(sorted(_loads(first) & _loads(second))),
                options=options[:MAX_MOVE_OPTIONS],
            )

    def _moves(self, plan: TrainingPlan, session: PlanSession) -> list[MoveOption]:
        """The free days of the session's own week, preferred and then nearest first."""
        if not _is_upcoming(session, self._today):
            return []
        first, _ = week_window(plan.start_date, session.week_number, plan.weeks_count)
        taken = {
            other.scheduled_date
            for other in plan.sessions
            if other.id != session.id and other.status != "skipped"
        }
        preferred = self._preferred.get(session.sport_id, ())
        days = sorted(
            (first + timedelta(days=offset) for offset in range(7)),
            key=lambda day: (
                day.weekday() not in preferred,
                abs((day - session.scheduled_date).days),
                day,
            ),
        )
        return [
            MoveOption(plan_id=plan.id, session_id=session.id, new_date=day)
            for day in days
            if day >= self._today and day not in taken and self._is_clear(session, day)
        ]

    def _is_clear(self, session: PlanSession, day: date) -> bool:
        moved = session.model_copy(update={"scheduled_date": day})
        return not any(_clashes(moved, other) for _, other in self._sessions)


def find_conflicts(
    plans: Sequence[TrainingPlan],
    *,
    today: date,
    preferred_days: Mapping[str, Sequence[int]] | None = None,
) -> tuple[Conflict, ...]:
    """Every clash between two sports with a session still to do (B12). `preferred_days` holds
    each sport's weekdays, 0 for Monday."""
    return tuple(_Calendar(plans, today, preferred_days or {}).conflicts())


def _planned(plan: TrainingPlan, session_id: UUID) -> PlanSession:
    session = next((item for item in plan.sessions if item.id == session_id), None)
    if session is None:
        raise PlanSessionNotFoundError(str(session_id))
    if session.status != "planned":
        raise SessionNotPlannedError(session.status)
    return session


def _replaced(plan: TrainingPlan, before: PlanSession, after: PlanSession) -> SessionChange:
    sessions = tuple(after if item.id == before.id else item for item in plan.sessions)
    return SessionChange(
        plan=plan.model_copy(update={"sessions": sessions}), before=before, after=after
    )


def move_day(plan: TrainingPlan, session_id: UUID, new_date: date, *, today: date) -> SessionChange:
    """One planned session, a missed one too, on another day of the plan from today on. Nothing
    else moves, so nothing is stacked up behind it."""
    before = _planned(plan, session_id)
    if new_date < today:
        raise ScheduleDateError(f"{new_date} is in the past")
    week = week_number_on(plan.start_date, new_date, plan.weeks_count)
    phase = next(item for item in plan.phases if item.start_week <= week <= item.end_week)
    after = before.model_copy(
        update={"scheduled_date": new_date, "week_number": week, "phase_id": phase.id}
    )
    return _replaced(plan, before, after)


def skip_session(plan: TrainingPlan, session_id: UUID) -> SessionChange:
    """One planned session marked `skipped`, on the day it was."""
    before = _planned(plan, session_id)
    return _replaced(plan, before, before.model_copy(update={"status": "skipped"}))
