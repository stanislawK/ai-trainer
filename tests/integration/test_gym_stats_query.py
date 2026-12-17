"""Integration tests for gym volume statistics queries against PostgreSQL (F12, #742)."""

from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import TypedDict
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.gym_session_reader import SqlAlchemyGymSessionReader
from ai_trainer.adapters.orm import (
    GymExerciseEntryOrm,
    GymSetOrm,
    TrainingSessionOrm,
    TrainingSessionSourceOrm,
)
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.application.gym_stats import GymStatsService
from ai_trainer.domain.stats import GymStatsBucket, GymVolumeTotals
from ai_trainer.domain.users import NewUser, User, UserStatus


class _FixedClock:
    def __init__(self, now: datetime) -> None:
        self._now = now

    def now(self) -> datetime:
        return self._now


async def _user(factory: Callable[[], AsyncSession], tag: str) -> User:
    sub = f"gym-stats-{tag}-{uuid4()}"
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
    band_label: str | None


async def _add_session(
    factory: Callable[[], AsyncSession],
    user: User,
    *,
    sport_id: str,
    occurred_on: date,
    duration_min: int | None = None,
    entries: Sequence[tuple[str, str, int | None, Sequence[_SetValues]]] = (),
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
        for position, (name, measure, implements, sets) in enumerate(entries, start=1):
            entry_id = uuid4()
            db.add(
                GymExerciseEntryOrm(
                    id=entry_id,
                    user_id=user.id,
                    session_id=session_id,
                    source_id=source_id,
                    position=position,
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
                        band_label=values.get("band_label"),
                    )
                )
        await db.commit()
    return session_id


async def test_queries_populated_gym_history_in_date_range(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    athlete = await _user(db_session_factory, "populated")

    # Outside range (before and after)
    await _add_session(
        db_session_factory,
        athlete,
        sport_id="gym",
        occurred_on=date(2026, 11, 1),
        duration_min=30,
        entries=[
            (
                "squat",
                "load_reps",
                None,
                [{"reps": 5, "load_kg": Decimal("100"), "load_original": "100 kg"}],
            )
        ],
    )
    await _add_session(
        db_session_factory,
        athlete,
        sport_id="gym",
        occurred_on=date(2026, 11, 15),
        duration_min=20,
        entries=[("pushup", "reps", None, [{"reps": 20}])],
    )

    # Inside range [2026-11-02, 2026-11-12]
    await _add_session(
        db_session_factory,
        athlete,
        sport_id="gym",
        occurred_on=date(2026, 11, 3),
        duration_min=55,
        entries=[
            (
                "db press",
                "load_reps",
                2,
                [{"reps": 10, "load_kg": Decimal("22.5"), "load_original": "22.5 kg"}],
            ),
            (
                "pullup",
                "band_reps",
                None,
                [{"reps": 8, "band_label": "red"}],
            ),
        ],
    )
    await _add_session(
        db_session_factory,
        athlete,
        sport_id="gym",
        occurred_on=date(2026, 11, 10),
        duration_min=40,
        entries=[
            (
                "rower",
                "distance_time",
                None,
                [{"distance_m": Decimal("2500.0"), "duration_s": 600}],
            )
        ],
    )

    service = GymStatsService(
        SqlAlchemyGymSessionReader(db_session_factory),
        _FixedClock(datetime(2026, 11, 20, 10, 0, tzinfo=UTC)),
    )
    stats = await service.query(
        athlete.id, start_date=date(2026, 11, 2), end_date=date(2026, 11, 12)
    )

    # 2026-11-03: 2 sets, 18 reps, 10*22.5*2 = 450.0 kg, 55 min
    # 2026-11-10: 1 set, 0 reps, 0.0 kg, 2500.0 m, 600 s, 40 min
    assert stats.start_date == date(2026, 11, 2)
    assert stats.end_date == date(2026, 11, 12)
    assert stats.totals == GymVolumeTotals(
        sessions=2,
        duration_min=95,
        sets=3,
        reps=18,
        tonnage_kg=450.0,
        cardio_distance_m=2500.0,
        cardio_duration_s=600,
    )
    assert stats.daily == (
        GymStatsBucket(
            bucket_start=date(2026, 11, 3),
            totals=GymVolumeTotals(
                sessions=1,
                duration_min=55,
                sets=2,
                reps=18,
                tonnage_kg=450.0,
            ),
        ),
        GymStatsBucket(
            bucket_start=date(2026, 11, 10),
            totals=GymVolumeTotals(
                sessions=1,
                duration_min=40,
                sets=1,
                cardio_distance_m=2500.0,
                cardio_duration_s=600,
            ),
        ),
    )
    assert stats.weekly == (
        GymStatsBucket(
            bucket_start=date(2026, 11, 2),
            totals=GymVolumeTotals(
                sessions=1,
                duration_min=55,
                sets=2,
                reps=18,
                tonnage_kg=450.0,
            ),
        ),
        GymStatsBucket(
            bucket_start=date(2026, 11, 9),
            totals=GymVolumeTotals(
                sessions=1,
                duration_min=40,
                sets=1,
                cardio_distance_m=2500.0,
                cardio_duration_s=600,
            ),
        ),
    )


async def test_scopes_to_user_and_gym_sport_and_returns_empty_when_none_in_range(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    athlete = await _user(db_session_factory, "athlete-a")
    other = await _user(db_session_factory, "athlete-b")

    # Athlete A has a non-gym session in range and a gym session outside range.
    await _add_session(
        db_session_factory,
        athlete,
        sport_id="climbing",
        occurred_on=date(2026, 11, 5),
        duration_min=90,
    )
    await _add_session(
        db_session_factory,
        athlete,
        sport_id="gym",
        occurred_on=date(2026, 10, 15),
        duration_min=45,
        entries=[
            (
                "squat",
                "load_reps",
                None,
                [{"reps": 5, "load_kg": Decimal("80"), "load_original": "80 kg"}],
            )
        ],
    )
    # Athlete B has a gym session in range.
    await _add_session(
        db_session_factory,
        other,
        sport_id="gym",
        occurred_on=date(2026, 11, 5),
        duration_min=60,
        entries=[
            (
                "bench",
                "load_reps",
                None,
                [{"reps": 8, "load_kg": Decimal("70"), "load_original": "70 kg"}],
            )
        ],
    )

    service = GymStatsService(
        SqlAlchemyGymSessionReader(db_session_factory),
        _FixedClock(datetime(2026, 11, 10, 10, 0, tzinfo=UTC)),
    )
    stats = await service.query(
        athlete.id, start_date=date(2026, 11, 1), end_date=date(2026, 11, 10)
    )

    assert stats.totals == GymVolumeTotals()
    assert stats.daily == ()
    assert stats.weekly == ()
