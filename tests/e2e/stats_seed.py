"""Seeds the gym statistics and weekly report journey for `tests/e2e/test_stats.py` and
prints the Playwright cookie as JSON (ADR-0013, ticket #746).

Run as a subprocess like `tests/e2e/gym_history_seed.py`, against `DATABASE_URL`. Supports default
mode (a gym athlete with 2 sessions at `today` and `today - 20 days` plus an active gym goal) and
`--empty` (a zero-session, zero-goal gym athlete).
"""

import argparse
import asyncio
import json
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.clock import UtcClock
from ai_trainer.adapters.db import build_engine, build_session_factory
from ai_trainer.adapters.onboarding_repository import SqlAlchemyOnboardingRepository
from ai_trainer.adapters.orm import (
    ExerciseOrm,
    GoalOrm,
    GymExerciseEntryOrm,
    GymSetOrm,
    TrainingSessionOrm,
    TrainingSessionSourceOrm,
    UserOrm,
)
from ai_trainer.adapters.sessions_repository import SqlAlchemySessionsRepository
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.domain.sessions import NewSession
from ai_trainer.settings import Settings
from ai_trainer.web.stats.formatting import zone_for
from scripts.dev_session import build_cookie_payload, get_or_create_active_user

SEEDED_SUB = "e2e-stats"
SEEDED_EMAIL = "e2e-stats@example.com"
EMPTY_SUB = "e2e-stats-empty"
EMPTY_EMAIL = "e2e-stats-empty@example.com"
EXERCISE_NAME = "Back squat"
GOAL_TEXT = "Squat 120 kg"


async def _log_session(
    factory: Callable[[], AsyncSession],
    *,
    user_id: UUID,
    exercise_id: UUID,
    day: date,
    kg: Decimal,
    timezone: str,
) -> None:
    """Seeds one gym session on `day`: 4 x 10 at `kg`."""
    session_id, source_id, entry_id = uuid4(), uuid4(), uuid4()
    logged_at = datetime(day.year, day.month, day.day, 17, 0, tzinfo=UTC)
    async with factory() as db:
        db.add(
            TrainingSessionOrm(
                id=session_id,
                user_id=user_id,
                sport_id="gym",
                occurred_on=day,
                timezone=timezone,
                payload={},
                payload_version=2,
                created_at=logged_at,
                updated_at=logged_at,
            )
        )
        await db.flush()
        db.add(
            TrainingSessionSourceOrm(
                id=source_id,
                user_id=user_id,
                session_id=session_id,
                raw_text="log",
                source="chat",
                logged_at=logged_at,
            )
        )
        await db.flush()
        db.add(
            GymExerciseEntryOrm(
                id=entry_id,
                user_id=user_id,
                session_id=session_id,
                source_id=source_id,
                position=1,
                exercise_id=exercise_id,
                name_as_typed=EXERCISE_NAME,
                measure="load_reps",
            )
        )
        await db.flush()
        for set_no in range(1, 5):
            db.add(
                GymSetOrm(
                    user_id=user_id,
                    entry_id=entry_id,
                    set_no=set_no,
                    reps=10,
                    load_kg=kg,
                    load_original=f"{kg} kg",
                )
            )
        await db.commit()


async def _seed_athlete_data(
    factory: Callable[[], AsyncSession],
    *,
    user_id: UUID,
    today: date,
    timezone: str,
) -> None:
    """Seeds 2 gym sessions (`today` and `today - 20 days`) and 1 active gym goal."""
    exercise_id = uuid4()
    async with factory() as db:
        db.add(
            ExerciseOrm(
                id=exercise_id,
                sport_id="gym",
                owner_user_id=user_id,
                source="custom",
                name=EXERCISE_NAME,
                default_measure="load_reps",
            )
        )
        db.add(
            GoalOrm(
                user_id=user_id,
                position=0,
                text=GOAL_TEXT,
                target_date=today + timedelta(days=60),
                sport_id="gym",
                kind="strength",
            )
        )
        await db.commit()
    await _log_session(
        factory,
        user_id=user_id,
        exercise_id=exercise_id,
        day=today,
        kg=Decimal(60),
        timezone=timezone,
    )
    await _log_session(
        factory,
        user_id=user_id,
        exercise_id=exercise_id,
        day=today - timedelta(days=20),
        kg=Decimal(50),
        timezone=timezone,
    )


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--empty",
        action="store_true",
        help="seed a gym athlete with zero sessions and zero goals",
    )
    return parser.parse_args(argv)


async def main(*, empty: bool = False) -> None:
    settings = Settings()
    engine = build_engine(str(settings.database_url))
    sub, email = (EMPTY_SUB, EMPTY_EMAIL) if empty else (SEEDED_SUB, SEEDED_EMAIL)
    try:
        factory = build_session_factory(engine)
        users = SqlAlchemyUsersRepository(factory)
        async with factory() as db:
            await db.execute(delete(UserOrm).where(UserOrm.sub == sub))
            await db.commit()
        user = await get_or_create_active_user(users, sub=sub, email=email)
        clock = UtcClock()
        now = clock.now()
        onboarding = SqlAlchemyOnboardingRepository(factory)
        await onboarding.replace_sports(user.id, ["gym"])
        await onboarding.set_onboarded_at(user.id, now)
        if not empty:
            today = now.astimezone(zone_for(user.timezone)).date()
            await _seed_athlete_data(factory, user_id=user.id, today=today, timezone=user.timezone)
        session = await SqlAlchemySessionsRepository(factory).create(
            NewSession(
                user_id=user.id,
                expires_at=now + timedelta(days=settings.session_ttl_days),
            )
        )
    finally:
        await engine.dispose()
    cookie = build_cookie_payload(session, secure=settings.session_cookie_secure)
    sys.stdout.write(json.dumps(cookie) + "\n")


if __name__ == "__main__":
    asyncio.run(main(empty=parse_args(sys.argv[1:]).empty))
