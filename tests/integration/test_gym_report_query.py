"""Integration tests for weekly gym report queries against PostgreSQL (B6, F5, #743)."""

from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import TypedDict
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.gym_report_reader import SqlAlchemyGymReportReader
from ai_trainer.adapters.gym_session_reader import SqlAlchemyGymSessionReader
from ai_trainer.adapters.orm import (
    ExerciseOrm,
    GoalOrm,
    GymExerciseEntryOrm,
    GymSetOrm,
    SportProfileOrm,
    TrainingSessionOrm,
    TrainingSessionSourceOrm,
)
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.application.gym_report import GymReportService
from ai_trainer.domain.goals import Goal, GoalKind
from ai_trainer.domain.report import (
    AvailabilityComparison,
    ExerciseHighlight,
    GymSchedule,
    GymWeekDelta,
    ReportGoal,
)
from ai_trainer.domain.stats import GymVolumeTotals
from ai_trainer.domain.users import NewUser, User, UserStatus


class _FixedClock:
    def __init__(self, now: datetime) -> None:
        self._now = now

    def now(self) -> datetime:
        return self._now


async def _user(factory: Callable[[], AsyncSession], tag: str) -> User:
    sub = f"gym-report-{tag}-{uuid4()}"
    return await SqlAlchemyUsersRepository(factory).create(
        NewUser(
            sub=sub,
            email=f"{sub}@example.com",
            name=None,
            locale="en",
            status=UserStatus.ACTIVE,
        )
    )


class _SetValues(TypedDict, total=False):
    reps: int | None
    load_kg: Decimal | None
    load_original: str | None
    duration_s: int | None
    distance_m: Decimal | None


async def _add_exercise(
    factory: Callable[[], AsyncSession], name: str, owner_user_id: UUID
) -> UUID:
    exercise_id = uuid4()
    async with factory() as db:
        db.add(
            ExerciseOrm(
                id=exercise_id,
                sport_id="gym",
                owner_user_id=owner_user_id,
                name=name,
                source="custom",
                default_measure="load_reps",
                category="strength",
            )
        )
        await db.commit()
    return exercise_id


async def _add_session(
    factory: Callable[[], AsyncSession],
    user: User,
    *,
    sport_id: str,
    occurred_on: date,
    duration_min: int | None = None,
    entries: Sequence[tuple[str, UUID | None, str, int | None, Sequence[_SetValues]]] = (),
) -> UUID:
    session_id, source_id = uuid4(), uuid4()
    logged_at = datetime(occurred_on.year, occurred_on.month, occurred_on.day, 18, 0, tzinfo=UTC)
    async with factory() as db:
        db.add(
            TrainingSessionOrm(
                id=session_id,
                user_id=user.id,
                sport_id=sport_id,
                occurred_on=occurred_on,
                timezone="Europe/Warsaw",
                payload={},
                payload_version=10,
                duration_min=duration_min,
                created_at=logged_at,
                updated_at=logged_at,
            )
        )
        await db.flush()
        db.add(
            TrainingSessionSourceOrm(
                id=source_id,
                user_id=user.id,
                session_id=session_id,
                raw_text="log",
                source="chat",
                logged_at=logged_at,
            )
        )
        await db.flush()
        for position, (name, exercise_id, measure, implements, sets) in enumerate(entries, start=1):
            entry_id = uuid4()
            db.add(
                GymExerciseEntryOrm(
                    id=entry_id,
                    user_id=user.id,
                    session_id=session_id,
                    source_id=source_id,
                    position=position,
                    exercise_id=exercise_id,
                    name_as_typed=name,
                    measure=measure,
                    implements=implements,
                )
            )
            await db.flush()
            for set_no, values in enumerate(sets, start=1):
                db.add(
                    GymSetOrm(
                        user_id=user.id,
                        entry_id=entry_id,
                        set_no=set_no,
                        reps=values.get("reps"),
                        load_kg=values.get("load_kg"),
                        load_original=values.get("load_original"),
                        duration_s=values.get("duration_s"),
                        distance_m=values.get("distance_m"),
                    )
                )
        await db.commit()
    return session_id


async def test_gym_report_service_reads_real_sessions_availability_and_goals(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    athlete = await _user(db_session_factory, "populated")
    squat_id = await _add_exercise(db_session_factory, f"Back Squat {uuid4()}", athlete.id)

    async with db_session_factory() as db:
        db.add_all(
            [
                SportProfileOrm(
                    user_id=athlete.id,
                    sport_id="gym",
                    sessions_per_week=3,
                    session_minutes=60,
                    preferred_days=[0, 2, 4],
                ),
                SportProfileOrm(
                    user_id=athlete.id,
                    sport_id="climbing",
                    sessions_per_week=2,
                    session_minutes=120,
                    preferred_days=[1, 5],
                ),
                GoalOrm(
                    user_id=athlete.id,
                    position=0,
                    text="Squat 120 kg",
                    sport_id="gym",
                    kind="strength",
                    target_date=date(2026, 12, 1),
                ),
                GoalOrm(
                    user_id=athlete.id,
                    position=1,
                    text="Climb 7a",
                    sport_id="climbing",
                    kind="strength",
                    target_date=date(2026, 12, 15),
                ),
                GoalOrm(
                    user_id=athlete.id,
                    position=2,
                    text="Stay consistent",
                    sport_id=None,
                    kind="general_fitness",
                    target_date=date(2026, 11, 20),
                ),
            ]
        )
        await db.commit()

    # Prior week [2026-11-02, 2026-11-08]: 1 gym session (40 min, 1 set of 5 @ 80 kg = 400 kg).
    await _add_session(
        db_session_factory,
        athlete,
        sport_id="gym",
        occurred_on=date(2026, 11, 5),
        duration_min=40,
        entries=[
            (
                "squat",
                squat_id,
                "load_reps",
                None,
                [{"reps": 5, "load_kg": Decimal("80"), "load_original": "80 kg"}],
            )
        ],
    )

    # Target week [2026-11-09, 2026-11-15]: 2 gym sessions + 1 climbing session (ignored).
    await _add_session(
        db_session_factory,
        athlete,
        sport_id="climbing",
        occurred_on=date(2026, 11, 10),
        duration_min=90,
    )
    await _add_session(
        db_session_factory,
        athlete,
        sport_id="gym",
        occurred_on=date(2026, 11, 9),
        duration_min=55,
        entries=[
            (
                "squat",
                squat_id,
                "load_reps",
                None,
                [{"reps": 5, "load_kg": Decimal("100"), "load_original": "100 kg"}],
            ),
            (
                "db press",
                None,
                "load_reps",
                2,
                [{"reps": 10, "load_kg": Decimal("20"), "load_original": "20 kg"}],
            ),
        ],
    )
    await _add_session(
        db_session_factory,
        athlete,
        sport_id="gym",
        occurred_on=date(2026, 11, 12),
        duration_min=35,
        entries=[
            (
                "rower",
                None,
                "distance_time",
                None,
                [{"distance_m": Decimal("2500.0"), "duration_s": 600}],
            )
        ],
    )

    service = GymReportService(
        SqlAlchemyGymSessionReader(db_session_factory),
        SqlAlchemyGymReportReader(db_session_factory),
        _FixedClock(datetime(2026, 11, 14, 10, 0, tzinfo=UTC)),
    )
    report = await service.get_weekly_report(athlete.id, timezone="Europe/Warsaw")

    assert report.week_start == date(2026, 11, 9)
    assert report.week_end == date(2026, 11, 15)
    assert report.totals == GymVolumeTotals(
        sessions=2,
        duration_min=90,
        sets=3,
        reps=15,
        tonnage_kg=900.0,
        cardio_distance_m=2500.0,
        cardio_duration_s=600,
    )
    assert report.availability == AvailabilityComparison(
        planned_sessions=3,
        planned_minutes=180,
        completed_sessions=2,
        completed_days=2,
        completed_duration_min=90,
        sessions_delta=-1,
        minutes_delta=-90,
    )
    assert report.prior_week_delta == GymWeekDelta(
        sessions=1,
        duration_min=50,
        sets=2,
        reps=10,
        tonnage_kg=500.0,
        cardio_distance_m=2500.0,
        cardio_duration_s=600,
    )
    assert len(report.top_exercises) == 3
    assert report.top_exercises[0] == ExerciseHighlight(
        name=report.top_exercises[0].name,
        exercise_id=squat_id,
        sessions=1,
        sets=1,
        reps=5,
        tonnage_kg=500.0,
        cardio_distance_m=0.0,
        cardio_duration_s=0,
        best_load_kg=100.0,
    )
    assert report.top_exercises[0].name.startswith("Back Squat ")
    assert report.goals == (
        ReportGoal(
            text="Squat 120 kg",
            sport_id="gym",
            kind=GoalKind.STRENGTH,
            target_date=date(2026, 12, 1),
            days_remaining=17,
        ),
        ReportGoal(
            text="Stay consistent",
            sport_id=None,
            kind=GoalKind.GENERAL_FITNESS,
            target_date=date(2026, 11, 20),
            days_remaining=6,
        ),
    )


async def test_gym_report_reader_filters_goals_and_isolates_users(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    athlete = await _user(db_session_factory, "athlete-a")
    other = await _user(db_session_factory, "athlete-b")
    empty_user = await _user(db_session_factory, "athlete-empty")

    async with db_session_factory() as db:
        # Legacy weekly_availability row must be ignored per ADR-0028.
        await db.execute(
            text("INSERT INTO weekly_availability (user_id, weekday, minutes) VALUES (:u, 0, 90)"),
            {"u": empty_user.id},
        )
        db.add_all(
            [
                SportProfileOrm(
                    user_id=athlete.id,
                    sport_id="gym",
                    sessions_per_week=4,
                    session_minutes=50,
                    preferred_days=[0, 2, 4, 5],
                ),
                SportProfileOrm(
                    user_id=other.id,
                    sport_id="gym",
                    sessions_per_week=6,
                    session_minutes=90,
                    preferred_days=[0, 1, 2, 3, 4, 5],
                ),
                GoalOrm(
                    user_id=athlete.id,
                    position=0,
                    text="A climbing goal",
                    sport_id="climbing",
                    kind="strength",
                ),
                GoalOrm(
                    user_id=athlete.id,
                    position=1,
                    text="A gym goal",
                    sport_id="gym",
                    kind="muscle",
                    target_date=date(2026, 12, 10),
                ),
                GoalOrm(
                    user_id=athlete.id,
                    position=2,
                    text="A general goal",
                    sport_id=None,
                    kind=None,
                ),
                GoalOrm(
                    user_id=other.id,
                    position=0,
                    text="B gym goal",
                    sport_id="gym",
                    kind="strength",
                ),
            ]
        )
        await db.commit()

    reader = SqlAlchemyGymReportReader(db_session_factory)

    assert await reader.get_gym_schedule(athlete.id) == GymSchedule(
        sessions_per_week=4,
        session_minutes=50,
        preferred_days=(0, 2, 4, 5),
    )
    assert await reader.list_gym_and_general_goals(athlete.id) == [
        Goal(
            text="A gym goal",
            sport_id="gym",
            kind=GoalKind.MUSCLE,
            target_date=date(2026, 12, 10),
        ),
        Goal(
            text="A general goal",
            sport_id=None,
            kind=None,
            target_date=None,
        ),
    ]

    assert await reader.get_gym_schedule(empty_user.id) is None
    assert await reader.list_gym_and_general_goals(empty_user.id) == []
