"""Integration tests for weekly cycling report queries against PostgreSQL (B6, F5, #945)."""

from collections.abc import Callable
from datetime import UTC, date, datetime
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.cycling_session_reader import SqlAlchemyRideSessionReader
from ai_trainer.adapters.gym_report_reader import SqlAlchemyCyclingReportReader
from ai_trainer.adapters.orm import (
    GoalOrm,
    SportProfileOrm,
    TrainingSessionOrm,
    TrainingSessionSourceOrm,
)
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.application.cycling_report import CyclingReportService
from ai_trainer.domain.cycling_report import CyclingSchedule, CyclingWeekDelta, LongestRide
from ai_trainer.domain.goals import Goal, GoalKind
from ai_trainer.domain.report import AvailabilityComparison
from ai_trainer.domain.sports.cycling.normalize import normalize_distance, normalize_elevation
from ai_trainer.domain.sports.cycling.payload import CyclingPayload, Ride
from ai_trainer.domain.users import NewUser, User, UserStatus


class _FixedClock:
    def now(self) -> datetime:
        return datetime(2026, 11, 14, 10, 0, tzinfo=UTC)


async def _user(factory: Callable[[], AsyncSession], tag: str) -> User:
    sub = f"cycling-report-{tag}-{uuid4()}"
    return await SqlAlchemyUsersRepository(factory).create(
        NewUser(
            sub=sub,
            email=f"{sub}@example.com",
            name=None,
            locale="en",
            status=UserStatus.ACTIVE,
        )
    )


async def _add_ride(
    factory: Callable[[], AsyncSession],
    user: User,
    occurred_on: date,
    *,
    km: float,
    minutes: int,
    climb: int,
) -> None:
    session_id = uuid4()
    logged_at = datetime(occurred_on.year, occurred_on.month, occurred_on.day, 18, 0, tzinfo=UTC)
    ride = Ride(
        distance=normalize_distance(f"{km} km", km, "km"),
        moving_time_min=minutes,
        elevation=normalize_elevation(f"{climb} m", climb, "m"),
    )
    async with factory() as db:
        db.add(
            TrainingSessionOrm(
                id=session_id,
                user_id=user.id,
                sport_id="cycling",
                occurred_on=occurred_on,
                timezone="Europe/Warsaw",
                payload=CyclingPayload(activities=[ride]).model_dump(mode="json"),
                payload_version=2,
                duration_min=minutes,
                created_at=logged_at,
                updated_at=logged_at,
            )
        )
        await db.flush()
        db.add(
            TrainingSessionSourceOrm(
                id=uuid4(),
                user_id=user.id,
                session_id=session_id,
                raw_text="ride log",
                source="chat",
                logged_at=logged_at,
            )
        )
        await db.commit()


def _profile(user: User, sport_id: str, sessions: int, minutes: int) -> SportProfileOrm:
    return SportProfileOrm(
        user_id=user.id,
        sport_id=sport_id,
        sessions_per_week=sessions,
        session_minutes=minutes,
        preferred_days=[1, 5],
    )


def _goal(user: User, position: int, text: str, sport_id: str | None) -> GoalOrm:
    return GoalOrm(
        user_id=user.id, position=position, text=text, sport_id=sport_id, kind="endurance"
    )


async def test_cycling_report_matches_saved_rides_and_is_user_scoped(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    athlete = await _user(db_session_factory, "athlete")
    other = await _user(db_session_factory, "other")
    async with db_session_factory() as db:
        db.add_all(
            [
                _profile(athlete, "cycling", 3, 70),
                _profile(athlete, "gym", 5, 45),
                _profile(other, "cycling", 6, 200),
                _goal(other, 0, "Someone else's goal", "cycling"),
            ]
        )
        await db.commit()
    await _add_ride(db_session_factory, athlete, date(2026, 11, 8), km=40, minutes=100, climb=300)
    await _add_ride(db_session_factory, athlete, date(2026, 11, 9), km=25.5, minutes=65, climb=150)
    await _add_ride(db_session_factory, athlete, date(2026, 11, 12), km=60, minutes=150, climb=700)
    await _add_ride(db_session_factory, other, date(2026, 11, 11), km=180, minutes=400, climb=2500)

    service = CyclingReportService(
        SqlAlchemyRideSessionReader(db_session_factory),
        SqlAlchemyCyclingReportReader(db_session_factory),
        _FixedClock(),
    )
    report = await service.get_weekly_report(athlete.id, timezone="Europe/Warsaw")

    assert report.week_start == date(2026, 11, 9)
    assert report.totals.distance_km == 85.5
    assert report.availability == AvailabilityComparison(
        planned_sessions=3,
        planned_minutes=210,
        completed_sessions=2,
        completed_days=2,
        completed_duration_min=215,
        sessions_delta=-1,
        minutes_delta=5,
    )
    assert report.prior_week_delta == CyclingWeekDelta(
        rides=1, distance_km=45.5, moving_time_min=115, elevation_m=550
    )
    assert report.longest_ride == LongestRide(
        occurred_on=date(2026, 11, 12), distance_km=60.0, moving_time_min=150, elevation_m=700
    )
    assert report.goals == ()


async def test_cycling_reader_lists_only_cycling_goals_in_stored_order(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    athlete = await _user(db_session_factory, "goals")
    other = await _user(db_session_factory, "goals-other")
    async with db_session_factory() as db:
        db.add_all(
            [
                _goal(athlete, 0, "Squat 120 kg", "gym"),
                _goal(athlete, 3, "Second ride goal", "cycling"),
                _goal(athlete, 1, "First ride goal", "cycling"),
                _goal(athlete, 2, "Climb 7a", "climbing"),
                _goal(athlete, 4, "Stay healthy", None),
                _goal(other, 0, "Someone else's goal", "cycling"),
                _profile(athlete, "cycling", 2, 90),
            ]
        )
        await db.commit()
    reader = SqlAlchemyCyclingReportReader(db_session_factory)

    assert await reader.list_cycling_goals(athlete.id) == [
        Goal(text="First ride goal", sport_id="cycling", kind=GoalKind.ENDURANCE),
        Goal(text="Second ride goal", sport_id="cycling", kind=GoalKind.ENDURANCE),
    ]
    assert await reader.get_cycling_schedule(athlete.id) == CyclingSchedule(
        sessions_per_week=2, session_minutes=90, preferred_days=(1, 5)
    )
    assert await reader.get_cycling_schedule(other.id) is None
