"""Unit tests for weekly gym report aggregation and service (PRD-0014 B6, F5, #743)."""

from collections.abc import Sequence
from datetime import UTC, date, datetime
from uuid import UUID, uuid4

import pytest

from ai_trainer.application.gym_report import GymReportService
from ai_trainer.domain.exercises import ExerciseLabel
from ai_trainer.domain.goals import Goal, GoalKind
from ai_trainer.domain.history import StoredGymSession
from ai_trainer.domain.report import (
    AvailabilityComparison,
    ExerciseHighlight,
    GymSchedule,
    GymWeekDelta,
    ReportGoal,
    WeeklyGymReport,
    build_weekly_gym_report,
)
from ai_trainer.domain.sports.gym.payload import Exercise, GymSet, Load
from ai_trainer.domain.stats import GymVolumeTotals
from ai_trainer.domain.training import SessionSpan


class _FakeClock:
    def __init__(self, now: datetime) -> None:
        self._now = now

    def now(self) -> datetime:
        return self._now


class _FakeSessionRangeReader:
    def __init__(self, *sessions: StoredGymSession) -> None:
        self._sessions = sessions
        self.calls: list[tuple[UUID, date, date]] = []

    async def list_sessions_in_range(
        self, user_id: UUID, *, start_date: date, end_date: date
    ) -> Sequence[StoredGymSession]:
        self.calls.append((user_id, start_date, end_date))
        return [s for s in self._sessions if start_date <= s.span.occurred_on <= end_date]


class _FakeReportReader:
    def __init__(
        self,
        *,
        schedule: GymSchedule | None = None,
        goals: Sequence[Goal] = (),
    ) -> None:
        self._schedule = schedule
        self._goals = list(goals)
        self.schedule_calls: list[UUID] = []
        self.goal_calls: list[UUID] = []

    async def get_gym_schedule(self, user_id: UUID) -> GymSchedule | None:
        self.schedule_calls.append(user_id)
        return self._schedule

    async def list_gym_and_general_goals(self, user_id: UUID) -> Sequence[Goal]:
        self.goal_calls.append(user_id)
        return self._goals


def _session(
    occurred_on: date,
    *exercises: Exercise,
    duration_min: int | None = None,
    labels: dict[str, ExerciseLabel] | None = None,
) -> StoredGymSession:
    logged_at = datetime(occurred_on.year, occurred_on.month, occurred_on.day, 18, 0, tzinfo=UTC)
    return StoredGymSession(
        span=SessionSpan(
            id=uuid4(),
            occurred_on=occurred_on,
            first_logged_at=logged_at,
            last_logged_at=logged_at,
        ),
        updated_at=logged_at,
        exercises=exercises,
        labels=labels or {},
        duration_min=duration_min,
    )


def _kg(value: float) -> Load:
    return Load(original=f"{value} kg", value=value, unit="kg", kg=value)


async def test_weekly_gym_report_returns_summary_availability_delta_and_top_exercises() -> None:
    squat_id = uuid4()
    outside_before = _session(
        date(2026, 11, 1),
        Exercise(
            name_as_typed="squat",
            measure="load_reps",
            sets=[GymSet(reps=5, load=_kg(90.0))],
        ),
        duration_min=30,
    )
    prior_session = _session(
        date(2026, 11, 4),
        Exercise(
            exercise_id=squat_id,
            name_as_typed="squat",
            measure="load_reps",
            sets=[GymSet(reps=5, load=_kg(100.0))],
        ),
        duration_min=45,
    )
    mon_morning = _session(
        date(2026, 11, 9),
        Exercise(
            exercise_id=squat_id,
            name_as_typed="squat",
            measure="load_reps",
            sets=[GymSet(reps=5, load=_kg(110.0)), GymSet(reps=5, load=_kg(120.0))],
        ),
        Exercise(
            name_as_typed="db press",
            measure="load_reps",
            implements=2,
            sets=[GymSet(reps=10, load=_kg(20.0))],
        ),
        Exercise(
            name_as_typed="plank",
            measure="time",
            sets=[GymSet(duration_s=60)],
        ),
        duration_min=60,
        labels={"squat": ExerciseLabel(name="Back Squat")},
    )
    mon_evening = _session(
        date(2026, 11, 9),
        Exercise(
            exercise_id=squat_id,
            name_as_typed="Squat",
            measure="load_reps",
            sets=[GymSet(reps=3, load=_kg(125.0))],
        ),
        Exercise(
            name_as_typed="rower",
            measure="distance_time",
            sets=[GymSet(distance_m=2000.0, duration_s=480)],
        ),
        Exercise(
            name_as_typed="pushup",
            measure="reps",
            sets=[GymSet(reps=20)],
        ),
        duration_min=None,
        labels={"Squat": ExerciseLabel(name="Back Squat")},
    )
    fri_session = _session(
        date(2026, 11, 13),
        Exercise(
            name_as_typed="deadlift",
            measure="load_reps",
            sets=[GymSet(reps=5, load=_kg(140.0))],
        ),
        Exercise(
            name_as_typed="treadmill",
            measure="distance_time",
            sets=[GymSet(distance_m=3000.0, duration_s=900)],
        ),
        duration_min=50,
    )
    outside_after = _session(
        date(2026, 11, 16),
        Exercise(
            name_as_typed="squat",
            measure="load_reps",
            sets=[GymSet(reps=5, load=_kg(130.0))],
        ),
        duration_min=40,
    )

    schedule = GymSchedule(
        sessions_per_week=4,
        session_minutes=50,
        preferred_days=(0, 2, 4),
    )
    user_id = uuid4()
    session_reader = _FakeSessionRangeReader(
        outside_before,
        prior_session,
        mon_morning,
        mon_evening,
        fri_session,
        outside_after,
    )
    report_reader = _FakeReportReader(schedule=schedule)
    service = GymReportService(
        session_reader,
        report_reader,
        _FakeClock(datetime(2026, 11, 15, 12, 0, tzinfo=UTC)),
    )

    # Pass a Wednesday mid-week date; normalizes to ISO Monday 2026-11-09..2026-11-15.
    report = await service.get_weekly_report(user_id, week_start=date(2026, 11, 11))

    expected = WeeklyGymReport(
        week_start=date(2026, 11, 9),
        week_end=date(2026, 11, 15),
        totals=GymVolumeTotals(
            sessions=3,
            duration_min=110,
            sets=9,
            reps=48,
            tonnage_kg=2625.0,
            cardio_distance_m=5000.0,
            cardio_duration_s=1440,
        ),
        availability=AvailabilityComparison(
            planned_sessions=4,
            planned_minutes=200,
            completed_sessions=3,
            completed_days=2,
            completed_duration_min=110,
            sessions_delta=-1,
            minutes_delta=-90,
        ),
        prior_week_delta=GymWeekDelta(
            sessions=2,
            duration_min=65,
            sets=8,
            reps=43,
            tonnage_kg=2125.0,
            cardio_distance_m=5000.0,
            cardio_duration_s=1440,
        ),
        top_exercises=(
            ExerciseHighlight(
                name="Back Squat",
                exercise_id=squat_id,
                sessions=2,
                sets=3,
                reps=13,
                tonnage_kg=1525.0,
                cardio_distance_m=0.0,
                cardio_duration_s=0,
                best_load_kg=125.0,
            ),
            ExerciseHighlight(
                name="deadlift",
                exercise_id=None,
                sessions=1,
                sets=1,
                reps=5,
                tonnage_kg=700.0,
                cardio_distance_m=0.0,
                cardio_duration_s=0,
                best_load_kg=140.0,
            ),
            ExerciseHighlight(
                name="db press",
                exercise_id=None,
                sessions=1,
                sets=1,
                reps=10,
                tonnage_kg=400.0,
                cardio_distance_m=0.0,
                cardio_duration_s=0,
                best_load_kg=20.0,
            ),
            ExerciseHighlight(
                name="treadmill",
                exercise_id=None,
                sessions=1,
                sets=1,
                reps=0,
                tonnage_kg=0.0,
                cardio_distance_m=3000.0,
                cardio_duration_s=900,
                best_load_kg=None,
            ),
            ExerciseHighlight(
                name="rower",
                exercise_id=None,
                sessions=1,
                sets=1,
                reps=0,
                tonnage_kg=0.0,
                cardio_distance_m=2000.0,
                cardio_duration_s=480,
                best_load_kg=None,
            ),
        ),
        goals=(),
    )
    assert report == expected
    assert session_reader.calls == [(user_id, date(2026, 11, 2), date(2026, 11, 15))]
    assert report_reader.schedule_calls == [user_id]
    assert report_reader.goal_calls == [user_id]

    # When week_start is omitted, defaults to current local week.
    default_report = await service.get_weekly_report(user_id)
    assert default_report.week_start == date(2026, 11, 9)
    assert default_report.week_end == date(2026, 11, 15)

    # Also covers unweighted/unlabeled grouping by normalized typed name with empty sets fields.
    direct = build_weekly_gym_report(
        [
            _session(
                date(2026, 11, 10),
                Exercise(name_as_typed="  Pullup ", measure="reps", sets=[GymSet(reps=8)]),
                Exercise(name_as_typed="pullup", measure="reps", sets=[GymSet()]),
            )
        ],
        week_start=date(2026, 11, 9),
        today_local=date(2026, 11, 15),
    )
    assert direct.top_exercises == (
        ExerciseHighlight(
            name="Pullup",
            exercise_id=None,
            sessions=1,
            sets=2,
            reps=8,
            tonnage_kg=0.0,
            cardio_distance_m=0.0,
            cardio_duration_s=0,
            best_load_kg=None,
        ),
    )


async def test_weekly_gym_report_lists_gym_and_general_goals_and_omits_other_sports() -> None:
    # 2026-11-15 23:30 UTC is 2026-11-16 00:30 in Europe/Warsaw.
    clock = _FakeClock(datetime(2026, 11, 15, 23, 30, tzinfo=UTC))
    goals = [
        Goal(
            text="Squat 120 kg",
            sport_id="gym",
            kind=GoalKind.STRENGTH,
            target_date=date(2026, 12, 1),
        ),
        Goal(
            text="Send 7a",
            sport_id="climbing",
            kind=GoalKind.STRENGTH,
            target_date=date(2026, 11, 30),
        ),
        Goal(
            text="Train consistently",
            sport_id=None,
            kind=GoalKind.GENERAL_FITNESS,
            target_date=date(2026, 11, 16),
        ),
        Goal(
            text="Stay mobile",
            sport_id="gym",
            kind=None,
            target_date=None,
        ),
        Goal(
            text="Ride 100 km",
            sport_id="cycling",
            kind=GoalKind.ENDURANCE,
            target_date=date(2026, 11, 20),
        ),
        Goal(
            text="Past target",
            sport_id=None,
            kind=GoalKind.WEIGHT_LOSS,
            target_date=date(2026, 11, 10),
        ),
    ]
    service = GymReportService(
        _FakeSessionRangeReader(),
        _FakeReportReader(goals=goals),
        clock,
    )

    # Even when viewing an earlier week, countdown uses athlete's local today (2026-11-16).
    report = await service.get_weekly_report(
        uuid4(),
        week_start=date(2026, 11, 2),
        timezone="Europe/Warsaw",
    )

    assert report.goals == (
        ReportGoal(
            text="Squat 120 kg",
            sport_id="gym",
            kind=GoalKind.STRENGTH,
            target_date=date(2026, 12, 1),
            days_remaining=15,
        ),
        ReportGoal(
            text="Train consistently",
            sport_id=None,
            kind=GoalKind.GENERAL_FITNESS,
            target_date=date(2026, 11, 16),
            days_remaining=0,
        ),
        ReportGoal(
            text="Stay mobile",
            sport_id="gym",
            kind=None,
            target_date=None,
            days_remaining=None,
        ),
        ReportGoal(
            text="Past target",
            sport_id=None,
            kind=GoalKind.WEIGHT_LOSS,
            target_date=date(2026, 11, 10),
            days_remaining=-6,
        ),
    )


async def test_weekly_gym_report_empty_week_and_no_goals_returns_clean_zeros_and_none_delta() -> (
    None
):
    service = GymReportService(
        _FakeSessionRangeReader(),
        _FakeReportReader(schedule=None, goals=()),
        _FakeClock(datetime(2026, 11, 12, 10, 0, tzinfo=UTC)),
    )

    report = await service.get_weekly_report(uuid4())

    assert report == WeeklyGymReport(
        week_start=date(2026, 11, 9),
        week_end=date(2026, 11, 15),
        totals=GymVolumeTotals(),
        availability=AvailabilityComparison(
            planned_sessions=None,
            planned_minutes=None,
            completed_sessions=0,
            completed_days=0,
            completed_duration_min=0,
            sessions_delta=None,
            minutes_delta=None,
        ),
        prior_week_delta=None,
        top_exercises=(),
        goals=(),
    )

    # Fallback to len(preferred_days) when sessions_per_week is None.
    preferred_only = build_weekly_gym_report(
        [],
        week_start=date(2026, 11, 9),
        today_local=date(2026, 11, 12),
        schedule=GymSchedule(sessions_per_week=None, session_minutes=45, preferred_days=(0, 3)),
    )
    assert preferred_only.availability == AvailabilityComparison(
        planned_sessions=2,
        planned_minutes=90,
        completed_sessions=0,
        completed_days=0,
        completed_duration_min=0,
        sessions_delta=-2,
        minutes_delta=-90,
    )

    # When session_minutes is missing, planned_minutes and minutes_delta remain None.
    no_minutes = build_weekly_gym_report(
        [],
        week_start=date(2026, 11, 9),
        today_local=date(2026, 11, 12),
        schedule=GymSchedule(sessions_per_week=3, session_minutes=None, preferred_days=()),
    )
    assert no_minutes.availability == AvailabilityComparison(
        planned_sessions=3,
        planned_minutes=None,
        completed_sessions=0,
        completed_days=0,
        completed_duration_min=0,
        sessions_delta=-3,
        minutes_delta=None,
    )

    # When neither sessions_per_week nor preferred_days is set, planned_sessions is None.
    empty_schedule = build_weekly_gym_report(
        [],
        week_start=date(2026, 11, 9),
        today_local=date(2026, 11, 12),
        schedule=GymSchedule(sessions_per_week=None, session_minutes=45, preferred_days=()),
    )
    assert empty_schedule.availability == AvailabilityComparison(
        planned_sessions=None,
        planned_minutes=None,
        completed_sessions=0,
        completed_days=0,
        completed_duration_min=0,
        sessions_delta=None,
        minutes_delta=None,
    )


async def test_weekly_gym_report_rejects_future_week_relative_to_local_clock() -> None:
    # 2026-11-08 23:30 UTC is Sunday in UTC, Monday 2026-11-09 00:30 in Europe/Warsaw.
    clock = _FakeClock(datetime(2026, 11, 8, 23, 30, tzinfo=UTC))
    session_reader = _FakeSessionRangeReader()
    report_reader = _FakeReportReader()
    service = GymReportService(session_reader, report_reader, clock)
    user_id = uuid4()

    with pytest.raises(ValueError, match="future"):
        await service.get_weekly_report(user_id, week_start=date(2026, 11, 9), timezone="UTC")

    # Unknown timezone falls back to UTC, so 2026-11-09 is also rejected as future.
    with pytest.raises(ValueError, match="future"):
        await service.get_weekly_report(
            user_id, week_start=date(2026, 11, 9), timezone="Invalid/Zone"
        )

    assert session_reader.calls == []
    assert report_reader.schedule_calls == []
    assert report_reader.goal_calls == []

    # In Europe/Warsaw it is already Monday 2026-11-09, so 2026-11-09 succeeds
    # while 2026-11-16 fails.
    warsaw_current = await service.get_weekly_report(
        user_id, week_start=date(2026, 11, 9), timezone="Europe/Warsaw"
    )
    assert warsaw_current.week_start == date(2026, 11, 9)

    with pytest.raises(ValueError, match="future"):
        await service.get_weekly_report(
            user_id, week_start=date(2026, 11, 16), timezone="Europe/Warsaw"
        )
