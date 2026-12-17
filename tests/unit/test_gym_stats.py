"""Unit tests for gym volume statistics aggregation and service (PRD-0014 F12, #742)."""

from collections.abc import Sequence
from datetime import UTC, date, datetime
from uuid import UUID, uuid4

import pytest

from ai_trainer.application.gym_stats import GymStatsService
from ai_trainer.domain.history import StoredGymSession
from ai_trainer.domain.sports.gym.payload import Exercise, GymSet, Load
from ai_trainer.domain.stats import (
    GymStats,
    GymStatsBucket,
    GymVolumeTotals,
    aggregate_gym_stats,
)
from ai_trainer.domain.training import SessionSpan


class _FakeClock:
    def __init__(self, now: datetime) -> None:
        self._now = now

    def now(self) -> datetime:
        return self._now


class _FakeRangeReader:
    def __init__(self, *sessions: StoredGymSession) -> None:
        self._sessions = sessions
        self.calls: list[tuple[UUID, date, date]] = []

    async def list_sessions_in_range(
        self, user_id: UUID, *, start_date: date, end_date: date
    ) -> Sequence[StoredGymSession]:
        self.calls.append((user_id, start_date, end_date))
        return [s for s in self._sessions if start_date <= s.span.occurred_on <= end_date]


def _session(
    occurred_on: date,
    *exercises: Exercise,
    duration_min: int | None = None,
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
        labels={},
        duration_min=duration_min,
    )


def _kg(value: float) -> Load:
    return Load(original=f"{value} kg", value=value, unit="kg", kg=value)


async def test_computes_totals_and_daily_weekly_buckets_in_range() -> None:
    # Week 1: Mon 2026-11-02 (two sessions on same day: Wed 2026-11-04 and Sun 2026-11-08)
    # Week 2: Mon 2026-11-09 (one session on Tue 2026-11-10)
    # Outside range: 2026-11-01 and 2026-11-11
    before = _session(
        date(2026, 11, 1),
        Exercise(
            name_as_typed="squat",
            measure="load_reps",
            sets=[GymSet(reps=5, load=_kg(100.0))],
        ),
        duration_min=40,
    )
    wed_morning = _session(
        date(2026, 11, 4),
        Exercise(
            name_as_typed="bench press",
            measure="load_reps",
            sets=[GymSet(reps=10, load=_kg(60.0)), GymSet(reps=8, load=_kg(70.0))],
        ),
        Exercise(
            name_as_typed="db row",
            measure="load_reps",
            implements=2,
            sets=[GymSet(reps=10, load=_kg(20.0))],
        ),
        duration_min=50,
    )
    wed_evening = _session(
        date(2026, 11, 4),
        Exercise(
            name_as_typed="ergometer",
            measure="distance_time",
            sets=[GymSet(distance_m=2000.0, duration_s=480)],
        ),
        duration_min=None,
    )
    sun_session = _session(
        date(2026, 11, 8),
        Exercise(
            name_as_typed="deadlift",
            measure="load_reps",
            sets=[GymSet(reps=5, load=_kg(120.0))],
        ),
        duration_min=30,
    )
    tue_next_week = _session(
        date(2026, 11, 10),
        Exercise(
            name_as_typed="treadmill",
            measure="distance",
            sets=[GymSet(distance_m=3000.0)],
        ),
        duration_min=25,
    )
    after = _session(
        date(2026, 11, 11),
        Exercise(
            name_as_typed="press",
            measure="load_reps",
            sets=[GymSet(reps=5, load=_kg(50.0))],
        ),
        duration_min=45,
    )

    # Direct domain aggregation also filters sessions to [start_date, end_date].
    direct = aggregate_gym_stats(
        [tue_next_week, before, wed_evening, sun_session, wed_morning, after],
        start_date=date(2026, 11, 4),
        end_date=date(2026, 11, 10),
    )

    user_id = uuid4()
    reader = _FakeRangeReader(before, wed_morning, wed_evening, sun_session, tue_next_week, after)
    service = GymStatsService(reader, _FakeClock(datetime(2026, 11, 15, 12, 0, tzinfo=UTC)))
    from_service = await service.query(
        user_id, start_date=date(2026, 11, 4), end_date=date(2026, 11, 10)
    )

    # wed_morning: 2+1=3 sets, 10+8+10=28 reps, 600+560+400=1560 kg, 50 min
    # wed_evening: 1 set, 0 reps, 0 kg, 2000 m, 480 s, 0 min
    # sun_session: 1 set, 5 reps, 600 kg, 30 min
    # tue_next_week: 1 set, 3000 m, 25 min
    expected = GymStats(
        start_date=date(2026, 11, 4),
        end_date=date(2026, 11, 10),
        totals=GymVolumeTotals(
            sessions=4,
            duration_min=105,
            sets=6,
            reps=33,
            tonnage_kg=2160.0,
            cardio_distance_m=5000.0,
            cardio_duration_s=480,
        ),
        daily=(
            GymStatsBucket(
                bucket_start=date(2026, 11, 4),
                totals=GymVolumeTotals(
                    sessions=2,
                    duration_min=50,
                    sets=4,
                    reps=28,
                    tonnage_kg=1560.0,
                    cardio_distance_m=2000.0,
                    cardio_duration_s=480,
                ),
            ),
            GymStatsBucket(
                bucket_start=date(2026, 11, 8),
                totals=GymVolumeTotals(
                    sessions=1,
                    duration_min=30,
                    sets=1,
                    reps=5,
                    tonnage_kg=600.0,
                ),
            ),
            GymStatsBucket(
                bucket_start=date(2026, 11, 10),
                totals=GymVolumeTotals(
                    sessions=1,
                    duration_min=25,
                    sets=1,
                    cardio_distance_m=3000.0,
                ),
            ),
        ),
        weekly=(
            GymStatsBucket(
                bucket_start=date(2026, 11, 2),
                totals=GymVolumeTotals(
                    sessions=3,
                    duration_min=80,
                    sets=5,
                    reps=33,
                    tonnage_kg=2160.0,
                    cardio_distance_m=2000.0,
                    cardio_duration_s=480,
                ),
            ),
            GymStatsBucket(
                bucket_start=date(2026, 11, 9),
                totals=GymVolumeTotals(
                    sessions=1,
                    duration_min=25,
                    sets=1,
                    cardio_distance_m=3000.0,
                ),
            ),
        ),
    )
    assert direct == expected
    assert from_service == expected
    assert reader.calls == [(user_id, date(2026, 11, 4), date(2026, 11, 10))]


async def test_returns_zeroed_totals_and_empty_series_when_empty() -> None:
    # 2026-11-01 23:30 UTC is already 2026-11-02 in Europe/Warsaw (CET, UTC+1).
    clock = _FakeClock(datetime(2026, 11, 1, 23, 30, tzinfo=UTC))
    reader = _FakeRangeReader()
    service = GymStatsService(reader, clock)
    user_id = uuid4()

    stats = await service.query(user_id, timezone="Europe/Warsaw")

    assert stats == GymStats(
        start_date=date(2026, 10, 4),
        end_date=date(2026, 11, 2),
        totals=GymVolumeTotals(),
        daily=(),
        weekly=(),
    )
    assert reader.calls == [(user_id, date(2026, 10, 4), date(2026, 11, 2))]

    # Unknown timezone falls back to UTC (2026-11-01 at 23:30 UTC).
    utc_fallback = await service.query(user_id, timezone="Not/AZone")
    assert utc_fallback.start_date == date(2026, 10, 3)
    assert utc_fallback.end_date == date(2026, 11, 1)


def test_excludes_band_bodyweight_and_time_only_sets_from_tonnage() -> None:
    session = _session(
        date(2026, 11, 5),
        Exercise(
            name_as_typed="assisted pullup",
            measure="band_reps",
            sets=[GymSet(reps=10, band_label="red")],
        ),
        Exercise(
            name_as_typed="pushup",
            measure="reps",
            sets=[GymSet(reps=15)],
        ),
        Exercise(
            name_as_typed="plank",
            measure="time",
            sets=[GymSet(duration_s=60)],
        ),
        Exercise(
            name_as_typed="hold",
            measure="load_reps",
            sets=[GymSet(load=_kg(20.0)), GymSet()],
        ),
    )

    stats = aggregate_gym_stats([session], start_date=date(2026, 11, 5), end_date=date(2026, 11, 5))

    assert stats.totals == GymVolumeTotals(
        sessions=1,
        duration_min=0,
        sets=5,
        reps=25,
        tonnage_kg=0.0,
        cardio_distance_m=0.0,
        cardio_duration_s=60,
    )


async def test_rejects_inverted_date_range() -> None:
    with pytest.raises(ValueError, match="start_date"):
        aggregate_gym_stats([], start_date=date(2026, 11, 10), end_date=date(2026, 11, 1))

    reader = _FakeRangeReader()
    service = GymStatsService(reader, _FakeClock(datetime(2026, 11, 10, 12, 0, tzinfo=UTC)))

    with pytest.raises(ValueError, match="start_date"):
        await service.query(uuid4(), start_date=date(2026, 11, 10), end_date=date(2026, 11, 1))

    assert reader.calls == []
