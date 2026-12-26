"""Gym and cycling statistics models and pure aggregation (PRD-0014/0015 F12, #742, #943)."""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import date, timedelta

from pydantic import BaseModel, ConfigDict

from ai_trainer.domain.history import StoredGymSession, StoredRideSession
from ai_trainer.domain.sports.cycling.payload import Ride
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


class CyclingTotals(BaseModel):
    """Cycling totals and averages across one or more ride sessions.

    Missing measures remain `None` rather than inventing zeros (ADR-0032).
    """

    model_config = ConfigDict(frozen=True)

    sessions: int = 0
    rides: int = 0
    distance_km: float | None = None
    distance_rides: int = 0
    moving_time_min: int | None = None
    moving_time_rides: int = 0
    elevation_m: int | None = None
    elevation_rides: int = 0
    avg_watts: float | None = None
    power_rides: int = 0
    avg_hr: float | None = None
    hr_rides: int = 0
    training_load: float | None = None
    load_rides: int = 0

    @property
    def ride_count(self) -> int:
        """Rides done. A session whose stored rides no longer read still counts as one."""
        return max(self.rides, self.sessions)


class CyclingStatsBucket(BaseModel):
    """Cycling totals grouped into one calendar day or ISO Monday week."""

    model_config = ConfigDict(frozen=True)

    bucket_start: date
    totals: CyclingTotals


class CyclingStats(BaseModel):
    """Cycling totals and daily/weekly series over an inclusive date range."""

    model_config = ConfigDict(frozen=True)

    start_date: date
    end_date: date
    totals: CyclingTotals
    daily: tuple[CyclingStatsBucket, ...]
    weekly: tuple[CyclingStatsBucket, ...]


class _CyclingTotalsAccumulator:
    def __init__(self) -> None:
        self.sessions = 0
        self.rides = 0
        self.distance_km = 0.0
        self.distance_rides = 0
        self.moving_time_min = 0
        self.moving_time_rides = 0
        self.elevation_m = 0
        self.elevation_rides = 0
        self.watts_sum = 0
        self.power_rides = 0
        self.hr_sum = 0
        self.hr_rides = 0
        self.training_load = 0.0
        self.load_rides = 0

    def add_session(self, session: StoredRideSession) -> None:
        self.sessions += 1
        self.rides += len(session.rides)
        ride_has_moving_time = False
        for ride in session.rides:
            if ride.moving_time_min is not None:
                ride_has_moving_time = True
            self._add_ride(ride)
        if not ride_has_moving_time and session.duration_min is not None:
            self.moving_time_min += session.duration_min
            self.moving_time_rides += 1

    def _add_ride(self, ride: Ride) -> None:
        if ride.distance is not None:
            self.distance_km += ride.distance.km
            self.distance_rides += 1
        if ride.moving_time_min is not None:
            self.moving_time_min += ride.moving_time_min
            self.moving_time_rides += 1
        if ride.elevation is not None:
            self.elevation_m += ride.elevation.m
            self.elevation_rides += 1
        if ride.avg_watts is not None:
            self.watts_sum += ride.avg_watts
            self.power_rides += 1
        if ride.avg_hr is not None:
            self.hr_sum += ride.avg_hr
            self.hr_rides += 1
        if ride.training_load is not None:
            self.training_load += ride.training_load
            self.load_rides += 1

    def freeze(self) -> CyclingTotals:
        return CyclingTotals(
            sessions=self.sessions,
            rides=self.rides,
            distance_km=round(self.distance_km, 2) if self.distance_rides else None,
            distance_rides=self.distance_rides,
            moving_time_min=self.moving_time_min if self.moving_time_rides else None,
            moving_time_rides=self.moving_time_rides,
            elevation_m=self.elevation_m if self.elevation_rides else None,
            elevation_rides=self.elevation_rides,
            avg_watts=(self.watts_sum / self.power_rides) if self.power_rides else None,
            power_rides=self.power_rides,
            avg_hr=(self.hr_sum / self.hr_rides) if self.hr_rides else None,
            hr_rides=self.hr_rides,
            training_load=round(self.training_load, 1) if self.load_rides else None,
            load_rides=self.load_rides,
        )


def _cycling_buckets(
    grouped: Mapping[date, _CyclingTotalsAccumulator],
) -> tuple[CyclingStatsBucket, ...]:
    return tuple(
        CyclingStatsBucket(bucket_start=day, totals=grouped[day].freeze())
        for day in sorted(grouped)
    )


def aggregate_cycling_stats(
    sessions: Sequence[StoredRideSession],
    *,
    start_date: date,
    end_date: date,
) -> CyclingStats:
    """Aggregates cycling `sessions` within `[start_date, end_date]` into totals and buckets."""
    if start_date > end_date:
        raise ValueError(f"start_date ({start_date}) must not be after end_date ({end_date})")

    overall = _CyclingTotalsAccumulator()
    daily: dict[date, _CyclingTotalsAccumulator] = defaultdict(_CyclingTotalsAccumulator)
    weekly: dict[date, _CyclingTotalsAccumulator] = defaultdict(_CyclingTotalsAccumulator)

    for session in sessions:
        occurred_on = session.span.occurred_on
        if not (start_date <= occurred_on <= end_date):
            continue
        week_start = occurred_on - timedelta(days=occurred_on.weekday())
        overall.add_session(session)
        daily[occurred_on].add_session(session)
        weekly[week_start].add_session(session)

    return CyclingStats(
        start_date=start_date,
        end_date=end_date,
        totals=overall.freeze(),
        daily=_cycling_buckets(daily),
        weekly=_cycling_buckets(weekly),
    )
