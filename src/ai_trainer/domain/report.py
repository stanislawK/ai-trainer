"""Weekly gym report domain models and pure aggregation (PRD-0014 B6, F5, #743), with the
schedule and goal rules every sport's weekly report shares (#945)."""

from collections.abc import Collection, Sequence
from datetime import date, timedelta
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from ai_trainer.domain.goals import Goal, GoalKind
from ai_trainer.domain.history import StoredGymSession
from ai_trainer.domain.sports.gym.names import GYM_SPORT_ID
from ai_trainer.domain.sports.gym.payload import Exercise
from ai_trainer.domain.stats import GymVolumeTotals, aggregate_gym_stats

DEFAULT_TOP_EXERCISES_LIMIT = 5


class SportSchedule(BaseModel):
    """One sport's weekly schedule from `sport_profiles` (ADR-0028)."""

    model_config = ConfigDict(frozen=True)

    sessions_per_week: int | None = None
    session_minutes: int | None = None
    preferred_days: tuple[int, ...] = ()

    @property
    def planned_sessions(self) -> int | None:
        """Sessions planned for a week: the stated number, else one per preferred day."""
        if self.sessions_per_week is not None:
            return self.sessions_per_week
        return len(self.preferred_days) or None

    @property
    def planned_minutes(self) -> int | None:
        """Minutes planned for a week, `None` unless both sessions and length are known."""
        if self.planned_sessions is None or self.session_minutes is None:
            return None
        return self.planned_sessions * self.session_minutes


class GymSchedule(SportSchedule):
    """Gym training schedule."""


class AvailabilityComparison(BaseModel):
    """Weekly completed sessions and time compared against the athlete's schedule for the sport."""

    model_config = ConfigDict(frozen=True)

    planned_sessions: int | None
    planned_minutes: int | None
    completed_sessions: int
    completed_days: int
    completed_duration_min: int
    sessions_delta: int | None
    minutes_delta: int | None


class GymWeekDelta(BaseModel):
    """Difference between the target week and the prior week."""

    model_config = ConfigDict(frozen=True)

    sessions: int
    duration_min: int
    sets: int
    reps: int
    tonnage_kg: float
    cardio_distance_m: float
    cardio_duration_s: int


class ExerciseHighlight(BaseModel):
    """Aggregated weekly highlight for one exercise."""

    model_config = ConfigDict(frozen=True)

    name: str
    exercise_id: UUID | None
    sessions: int
    sets: int
    reps: int
    tonnage_kg: float
    cardio_distance_m: float
    cardio_duration_s: int
    best_load_kg: float | None


class ReportGoal(BaseModel):
    """Active goal with kind and signed days to `target_date`.

    `days_remaining` is `None` when `target_date` is unset, and negative when past due.
    """

    model_config = ConfigDict(frozen=True)

    text: str
    sport_id: str | None
    kind: GoalKind | None
    target_date: date | None
    days_remaining: int | None


class WeeklyGymReport(BaseModel):
    """Complete weekly gym report with volume, schedule comparison, highlights, and goals."""

    model_config = ConfigDict(frozen=True)

    week_start: date
    week_end: date
    totals: GymVolumeTotals
    availability: AvailabilityComparison
    prior_week_delta: GymWeekDelta | None
    top_exercises: tuple[ExerciseHighlight, ...]
    goals: tuple[ReportGoal, ...]


class _ExerciseAccumulator:
    def __init__(self, name: str, exercise_id: UUID | None) -> None:
        self.name = name
        self.exercise_id = exercise_id
        self.session_ids: set[UUID] = set()
        self.sets = 0
        self.reps = 0
        self.tonnage_kg = 0.0
        self.cardio_distance_m = 0.0
        self.cardio_duration_s = 0
        self.best_load_kg: float | None = None

    def add(self, session_id: UUID, exercise: Exercise) -> None:
        self.session_ids.add(session_id)
        implements = exercise.implements or 1
        for gym_set in exercise.sets:
            self.sets += 1
            if gym_set.reps is not None:
                self.reps += gym_set.reps
            if gym_set.load is not None:
                if self.best_load_kg is None or gym_set.load.kg > self.best_load_kg:
                    self.best_load_kg = gym_set.load.kg
                if gym_set.reps is not None:
                    self.tonnage_kg += gym_set.load.kg * gym_set.reps * implements
            if gym_set.distance_m is not None:
                self.cardio_distance_m += gym_set.distance_m
            if gym_set.duration_s is not None:
                self.cardio_duration_s += gym_set.duration_s

    def freeze(self) -> ExerciseHighlight:
        return ExerciseHighlight(
            name=self.name,
            exercise_id=self.exercise_id,
            sessions=len(self.session_ids),
            sets=self.sets,
            reps=self.reps,
            tonnage_kg=self.tonnage_kg,
            cardio_distance_m=self.cardio_distance_m,
            cardio_duration_s=self.cardio_duration_s,
            best_load_kg=self.best_load_kg,
        )


def monday_of(day: date) -> date:
    """ISO Monday of the week containing `day`."""
    return day - timedelta(days=day.weekday())


def compare_with_schedule(
    schedule: SportSchedule | None,
    *,
    completed_sessions: int,
    completed_days: int,
    completed_minutes: int | None,
) -> AvailabilityComparison:
    """Compares a week with its schedule. `completed_minutes` is `None` when no time was logged,
    which leaves the time without a difference."""
    planned_sessions = schedule.planned_sessions if schedule is not None else None
    planned_minutes = schedule.planned_minutes if schedule is not None else None
    return AvailabilityComparison(
        planned_sessions=planned_sessions,
        planned_minutes=planned_minutes,
        completed_sessions=completed_sessions,
        completed_days=completed_days,
        completed_duration_min=completed_minutes or 0,
        sessions_delta=(
            completed_sessions - planned_sessions if planned_sessions is not None else None
        ),
        minutes_delta=(
            completed_minutes - planned_minutes
            if completed_minutes is not None and planned_minutes is not None
            else None
        ),
    )


def _build_delta(current: GymVolumeTotals, prior: GymVolumeTotals) -> GymWeekDelta | None:
    if prior.sessions == 0:
        return None
    return GymWeekDelta(
        sessions=current.sessions - prior.sessions,
        duration_min=current.duration_min - prior.duration_min,
        sets=current.sets - prior.sets,
        reps=current.reps - prior.reps,
        tonnage_kg=current.tonnage_kg - prior.tonnage_kg,
        cardio_distance_m=current.cardio_distance_m - prior.cardio_distance_m,
        cardio_duration_s=current.cardio_duration_s - prior.cardio_duration_s,
    )


def _top_exercises(
    week_sessions: Sequence[StoredGymSession],
    *,
    limit: int,
) -> tuple[ExerciseHighlight, ...]:
    grouped: dict[tuple[str, UUID | str], _ExerciseAccumulator] = {}
    for session in week_sessions:
        for exercise in session.exercises:
            label = session.labels.get(exercise.name_as_typed)
            display_name = (
                label.name if label is not None else " ".join(exercise.name_as_typed.split())
            )
            key: tuple[str, UUID | str] = (
                ("id", exercise.exercise_id)
                if exercise.exercise_id is not None
                else ("name", display_name.casefold())
            )
            acc = grouped.get(key)
            if acc is None:
                acc = _ExerciseAccumulator(display_name, exercise.exercise_id)
                grouped[key] = acc
            acc.add(session.span.id, exercise)
    highlights = [acc.freeze() for acc in grouped.values()]
    highlights.sort(
        key=lambda item: (
            -item.tonnage_kg,
            -item.sets,
            -item.cardio_distance_m,
            -item.cardio_duration_s,
            item.name.casefold(),
            item.name,
        )
    )
    return tuple(highlights[:limit])


def report_goals(
    goals: Sequence[Goal], *, sport_ids: Collection[str | None], today_local: date
) -> tuple[ReportGoal, ...]:
    """The goals of `sport_ids` (`None` is a general goal) with their days left."""
    return tuple(
        ReportGoal(
            text=goal.text,
            sport_id=goal.sport_id,
            kind=goal.kind,
            target_date=goal.target_date,
            days_remaining=(
                (goal.target_date - today_local).days if goal.target_date is not None else None
            ),
        )
        for goal in goals
        if goal.sport_id in sport_ids
    )


def build_weekly_gym_report(
    sessions: Sequence[StoredGymSession],
    *,
    week_start: date,
    today_local: date,
    schedule: GymSchedule | None = None,
    goals: Sequence[Goal] = (),
    top_limit: int = DEFAULT_TOP_EXERCISES_LIMIT,
) -> WeeklyGymReport:
    """Builds the weekly gym report for `[week_start, week_start + 6 days]`."""
    target_start = monday_of(week_start)
    target_end = target_start + timedelta(days=6)
    prior_start = target_start - timedelta(days=7)
    prior_end = target_start - timedelta(days=1)

    week_sessions = [
        session for session in sessions if target_start <= session.span.occurred_on <= target_end
    ]
    current_stats = aggregate_gym_stats(week_sessions, start_date=target_start, end_date=target_end)
    prior_stats = aggregate_gym_stats(sessions, start_date=prior_start, end_date=prior_end)

    return WeeklyGymReport(
        week_start=target_start,
        week_end=target_end,
        totals=current_stats.totals,
        availability=compare_with_schedule(
            schedule,
            completed_sessions=current_stats.totals.sessions,
            completed_days=len(current_stats.daily),
            completed_minutes=current_stats.totals.duration_min,
        ),
        prior_week_delta=_build_delta(current_stats.totals, prior_stats.totals),
        top_exercises=_top_exercises(week_sessions, limit=top_limit),
        goals=report_goals(goals, sport_ids=(GYM_SPORT_ID, None), today_local=today_local),
    )
