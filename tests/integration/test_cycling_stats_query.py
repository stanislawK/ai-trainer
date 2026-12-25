"""Integration tests for cycling statistics queries against PostgreSQL (PRD-0015 F12, #943)."""

from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.cycling_session_reader import SqlAlchemyRideSessionReader
from ai_trainer.adapters.orm import TrainingSessionOrm, TrainingSessionSourceOrm
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.application.cycling_stats import CyclingStatsService
from ai_trainer.domain.stats import CyclingStatsBucket, CyclingTotals
from ai_trainer.domain.users import NewUser, User, UserStatus


class _FixedClock:
    def __init__(self, now: datetime) -> None:
        self._now = now

    def now(self) -> datetime:
        return self._now


async def _user(factory: Callable[[], AsyncSession], tag: str) -> User:
    sub = f"cycling-stats-{tag}-{uuid4()}"
    return await SqlAlchemyUsersRepository(factory).create(
        NewUser(
            sub=sub,
            email=f"{sub}@example.com",
            name=None,
            locale="en",
            status=UserStatus.ACTIVE,
        )
    )


async def _add_session(
    factory: Callable[[], AsyncSession],
    user: User,
    *,
    sport_id: str,
    occurred_on: date,
    payload: Mapping[str, object],
    payload_version: int,
    duration_min: int | None = None,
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
                payload=dict(payload),
                payload_version=payload_version,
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
                raw_text="ride log",
                source="chat",
                logged_at=logged_at,
            )
        )
        await db.commit()
    return session_id


async def test_reader_returns_pre_table_payload_rides_scoped_to_user(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    athlete = await _user(db_session_factory, "athlete-a")
    other = await _user(db_session_factory, "athlete-b")

    # Pre-cycling_rides v1 payload inside range (no cycling_rides row inserted).
    await _add_session(
        db_session_factory,
        athlete,
        sport_id="cycling",
        occurred_on=date(2026, 11, 3),
        payload={
            "sport": "cycling",
            "activities": [
                {
                    "distance": {"original": "42 km", "value": 42.0, "unit": "km", "km": 42.0},
                    "moving_time_min": 84,
                    "elevation": {"original": "450 m", "value": 450.0, "unit": "m", "m": 450},
                }
            ],
        },
        payload_version=1,
        duration_min=84,
    )
    # v2 payload inside range (with power, HR, load, also no cycling_rides row).
    await _add_session(
        db_session_factory,
        athlete,
        sport_id="cycling",
        occurred_on=date(2026, 11, 10),
        payload={
            "sport": "cycling",
            "activities": [
                {
                    "distance": {"original": "68 km", "value": 68.0, "unit": "km", "km": 68.0},
                    "moving_time_min": 136,
                    "elevation": {"original": "820 m", "value": 820.0, "unit": "m", "m": 820},
                    "avg_watts": 215,
                    "avg_hr": 152,
                    "training_load": 112.5,
                }
            ],
        },
        payload_version=2,
        duration_min=136,
    )
    # Unreadable payload inside range: tolerated without crashing, falls back to duration_min=None.
    await _add_session(
        db_session_factory,
        athlete,
        sport_id="cycling",
        occurred_on=date(2026, 11, 12),
        payload={"sport": "cycling", "activities": []},
        payload_version=99,
        duration_min=None,
    )
    # Outside range (before and after).
    await _add_session(
        db_session_factory,
        athlete,
        sport_id="cycling",
        occurred_on=date(2026, 11, 1),
        payload={
            "sport": "cycling",
            "activities": [
                {"distance": {"original": "30 km", "value": 30.0, "unit": "km", "km": 30.0}}
            ],
        },
        payload_version=2,
    )
    await _add_session(
        db_session_factory,
        athlete,
        sport_id="cycling",
        occurred_on=date(2026, 11, 13),
        payload={
            "sport": "cycling",
            "activities": [
                {"distance": {"original": "35 km", "value": 35.0, "unit": "km", "km": 35.0}}
            ],
        },
        payload_version=2,
    )
    # Non-cycling session for the same athlete inside range.
    await _add_session(
        db_session_factory,
        athlete,
        sport_id="gym",
        occurred_on=date(2026, 11, 5),
        payload={},
        payload_version=10,
        duration_min=60,
    )
    # Another athlete's cycling session inside range — must never leak to athlete A.
    await _add_session(
        db_session_factory,
        other,
        sport_id="cycling",
        occurred_on=date(2026, 11, 5),
        payload={
            "sport": "cycling",
            "activities": [
                {
                    "distance": {"original": "120 km", "value": 120.0, "unit": "km", "km": 120.0},
                    "moving_time_min": 240,
                    "avg_watts": 280,
                }
            ],
        },
        payload_version=2,
        duration_min=240,
    )

    service = CyclingStatsService(
        SqlAlchemyRideSessionReader(db_session_factory),
        _FixedClock(datetime(2026, 11, 20, 10, 0, tzinfo=UTC)),
    )
    stats = await service.query(
        athlete.id, start_date=date(2026, 11, 2), end_date=date(2026, 11, 12)
    )

    assert stats.start_date == date(2026, 11, 2)
    assert stats.end_date == date(2026, 11, 12)
    assert stats.totals == CyclingTotals(
        sessions=3,
        rides=2,
        distance_km=110.0,
        distance_rides=2,
        moving_time_min=220,
        moving_time_rides=2,
        elevation_m=1270,
        elevation_rides=2,
        avg_watts=215.0,
        power_rides=1,
        avg_hr=152.0,
        hr_rides=1,
        training_load=112.5,
        load_rides=1,
    )
    assert stats.daily == (
        CyclingStatsBucket(
            bucket_start=date(2026, 11, 3),
            totals=CyclingTotals(
                sessions=1,
                rides=1,
                distance_km=42.0,
                distance_rides=1,
                moving_time_min=84,
                moving_time_rides=1,
                elevation_m=450,
                elevation_rides=1,
            ),
        ),
        CyclingStatsBucket(
            bucket_start=date(2026, 11, 10),
            totals=CyclingTotals(
                sessions=1,
                rides=1,
                distance_km=68.0,
                distance_rides=1,
                moving_time_min=136,
                moving_time_rides=1,
                elevation_m=820,
                elevation_rides=1,
                avg_watts=215.0,
                power_rides=1,
                avg_hr=152.0,
                hr_rides=1,
                training_load=112.5,
                load_rides=1,
            ),
        ),
        CyclingStatsBucket(
            bucket_start=date(2026, 11, 12),
            totals=CyclingTotals(sessions=1, rides=0),
        ),
    )
    assert stats.weekly == (
        CyclingStatsBucket(
            bucket_start=date(2026, 11, 2),
            totals=CyclingTotals(
                sessions=1,
                rides=1,
                distance_km=42.0,
                distance_rides=1,
                moving_time_min=84,
                moving_time_rides=1,
                elevation_m=450,
                elevation_rides=1,
            ),
        ),
        CyclingStatsBucket(
            bucket_start=date(2026, 11, 9),
            totals=CyclingTotals(
                sessions=2,
                rides=1,
                distance_km=68.0,
                distance_rides=1,
                moving_time_min=136,
                moving_time_rides=1,
                elevation_m=820,
                elevation_rides=1,
                avg_watts=215.0,
                power_rides=1,
                avg_hr=152.0,
                hr_rides=1,
                training_load=112.5,
                load_rides=1,
            ),
        ),
    )
