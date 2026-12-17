"""Gym volume statistics models and pure aggregation (PRD-0014 F12, #742)."""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import date, timedelta

from pydantic import BaseModel, ConfigDict

from ai_trainer.domain.history import StoredGymSession
from ai_trainer.domain.sports.gym.payload import GymSet


class GymVolumeTotals(BaseModel):
    """Volume and cardio totals across one or more gym sessions."""

    model_config = ConfigDict(frozen=True)

    sessions: int = 0
    duration_min: int = 0
    sets: int = 0
    reps: int = 0
    tonnage_kg: float = 0.0
    cardio_distance_m: float = 0.0
    cardio_duration_s: int = 0


class GymStatsBucket(BaseModel):
    """Totals grouped into one calendar day or ISO Monday week."""

    model_config = ConfigDict(frozen=True)

    bucket_start: date
    totals: GymVolumeTotals


class GymStats(BaseModel):
    """Gym volume totals and daily/weekly series over an inclusive date range."""

    model_config = ConfigDict(frozen=True)

    start_date: date
    end_date: date
    totals: GymVolumeTotals
    daily: tuple[GymStatsBucket, ...]
    weekly: tuple[GymStatsBucket, ...]


class _TotalsAccumulator:
    def __init__(self) -> None:
        self.sessions = 0
        self.duration_min = 0
        self.sets = 0
        self.reps = 0
        self.tonnage_kg = 0.0
        self.cardio_distance_m = 0.0
        self.cardio_duration_s = 0

    def add_session(self, session: StoredGymSession) -> None:
        self.sessions += 1
        if session.duration_min is not None:
            self.duration_min += session.duration_min
        for exercise in session.exercises:
            self._add_exercise(exercise.sets, implements=exercise.implements or 1)

    def _add_exercise(self, sets: Sequence[GymSet], *, implements: int) -> None:
        for gym_set in sets:
            self.sets += 1
            if gym_set.reps is not None:
                self.reps += gym_set.reps
                if gym_set.load is not None:
                    self.tonnage_kg += gym_set.load.kg * gym_set.reps * implements
            if gym_set.distance_m is not None:
                self.cardio_distance_m += gym_set.distance_m
            if gym_set.duration_s is not None:
                self.cardio_duration_s += gym_set.duration_s

    def freeze(self) -> GymVolumeTotals:
        return GymVolumeTotals(
            sessions=self.sessions,
            duration_min=self.duration_min,
            sets=self.sets,
            reps=self.reps,
            tonnage_kg=self.tonnage_kg,
            cardio_distance_m=self.cardio_distance_m,
            cardio_duration_s=self.cardio_duration_s,
        )


def _buckets(grouped: Mapping[date, _TotalsAccumulator]) -> tuple[GymStatsBucket, ...]:
    return tuple(
        GymStatsBucket(bucket_start=day, totals=grouped[day].freeze()) for day in sorted(grouped)
    )


def aggregate_gym_stats(
    sessions: Sequence[StoredGymSession],
    *,
    start_date: date,
    end_date: date,
) -> GymStats:
    """Aggregates `sessions` falling within `[start_date, end_date]` into totals and buckets."""
    if start_date > end_date:
        raise ValueError(f"start_date ({start_date}) must not be after end_date ({end_date})")

    overall = _TotalsAccumulator()
    daily: dict[date, _TotalsAccumulator] = defaultdict(_TotalsAccumulator)
    weekly: dict[date, _TotalsAccumulator] = defaultdict(_TotalsAccumulator)

    for session in sessions:
        occurred_on = session.span.occurred_on
        if not (start_date <= occurred_on <= end_date):
            continue
        week_start = occurred_on - timedelta(days=occurred_on.weekday())
        overall.add_session(session)
        daily[occurred_on].add_session(session)
        weekly[week_start].add_session(session)

    return GymStats(
        start_date=start_date,
        end_date=end_date,
        totals=overall.freeze(),
        daily=_buckets(daily),
        weekly=_buckets(weekly),
    )
