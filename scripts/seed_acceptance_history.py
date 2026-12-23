"""Populate History for a local ticket review after the default dev login.

Run `uv run python -m scripts.seed_acceptance_history` in the ticket checkout.
"""

import asyncio
import re
import sys
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from decimal import Decimal
from urllib.parse import urlsplit
from uuid import UUID, uuid5

from sqlalchemy import select
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.db import build_engine, build_session_factory
from ai_trainer.adapters.orm import (
    GymExerciseEntryOrm,
    GymSetOrm,
    TrainingSessionOrm,
    TrainingSessionSourceOrm,
    UserOrm,
)
from ai_trainer.settings import Settings
from scripts import dev_session
from scripts.worktree import current_checkout, main_checkout, subprocess_run

EMPTY_SUB = "dev-history-empty"
EMPTY_EMAIL = "dev-history-empty@example.com"

type HistoryRow = TrainingSessionOrm | TrainingSessionSourceOrm | GymExerciseEntryOrm | GymSetOrm


def _workout(user_id: UUID, day: int, exercise: str, kg: int) -> Iterator[HistoryRow]:
    logged = datetime(2026, 11, day, 17, tzinfo=UTC)
    session_id = uuid5(user_id, f"acceptance-history/{logged.date()}")
    source_id = uuid5(session_id, "source")
    entry_id = uuid5(session_id, "entry")
    yield TrainingSessionOrm(
        id=session_id,
        user_id=user_id,
        sport_id="gym",
        occurred_on=logged.date(),
        timezone="Europe/Warsaw",
        payload={},
        payload_version=2,
        created_at=logged,
        updated_at=logged,
    )
    yield TrainingSessionSourceOrm(
        id=source_id,
        user_id=user_id,
        session_id=session_id,
        raw_text=f"{exercise} 3 x 8 at {kg} kg",
        source="manual",
        logged_at=logged,
    )
    yield GymExerciseEntryOrm(
        id=entry_id,
        user_id=user_id,
        session_id=session_id,
        source_id=source_id,
        position=1,
        per_side=False,
        name_as_typed=exercise,
        measure="load_reps",
    )
    for number in range(1, 4):
        yield GymSetOrm(
            id=uuid5(entry_id, f"set/{number}"),
            user_id=user_id,
            entry_id=entry_id,
            set_no=number,
            reps=8,
            load_kg=Decimal(kg),
            load_original=f"{kg} kg",
        )


class SeedError(Exception):
    """Safe to display, even if a database exception would expose connection details."""


async def _ensure_workout(db: AsyncSession, rows: Iterator[HistoryRow]) -> None:
    # Validate the whole graph on rerun. Never attach a new entry to an unknown session.
    session, *children = rows
    exists = await db.scalar(
        select(TrainingSessionOrm.id).where(
            TrainingSessionOrm.user_id == session.user_id, TrainingSessionOrm.id == session.id
        )
    )
    for row in (session, *children):
        if exists is None:
            db.add(row)
            # Parent before child. Any key conflict rolls back both workouts.
            await db.flush()
            continue
        model = type(row)
        saved = await db.scalar(
            select(model).where(model.user_id == row.user_id, model.id == row.id)
        )
        if saved is None or any(
            getattr(saved, attr.key) != getattr(row, attr.key)
            for attr in model.__mapper__.column_attrs
        ):
            raise SeedError(
                "History fixture conflict. Existing records left unchanged. If a November "
                "workout was edited, delete it in the app and retry."
            )


async def _ensure_empty_account(db: AsyncSession) -> None:
    empty = await db.scalar(select(UserOrm).where(UserOrm.sub == EMPTY_SUB).with_for_update())
    if empty is None:
        db.add(
            UserOrm(
                sub=EMPTY_SUB,
                email=EMPTY_EMAIL,
                status="active",
                onboarded_at=datetime(2026, 11, 1, tzinfo=UTC),
            )
        )
        return
    used = await db.scalar(
        select(TrainingSessionOrm.id).where(TrainingSessionOrm.user_id == empty.id).limit(1)
    )
    if empty.email != EMPTY_EMAIL or empty.status != "active" or empty.onboarded_at is None or used:
        raise SeedError("The empty History account is unavailable or already used.")


async def seed_empty(factory: Callable[[], AsyncSession]) -> None:
    """Only the account without workouts, for a review that shows no History account."""
    async with factory() as db, db.begin():
        await _ensure_empty_account(db)


async def seed_history(factory: Callable[[], AsyncSession]) -> None:
    async with factory() as db, db.begin():
        user = await db.scalar(
            select(UserOrm).where(UserOrm.sub == dev_session.DEV_SESSION_SUB).with_for_update()
        )
        if (
            user is None
            or user.email != dev_session.DEV_SESSION_EMAIL
            or user.status != "active"
            or user.onboarded_at is None
        ):
            raise SeedError(
                "Requires an active onboarded dev account. Run "
                "uv run python scripts/dev_session.py with its output kept private."
            )
        await _ensure_empty_account(db)
        await _ensure_workout(db, _workout(user.id, 3, "Back squat", 80))
        await _ensure_workout(db, _workout(user.id, 5, "Bench press", 60))


class SeedSettings(Settings):
    # libpq can override the address even with an explicit hostname in DATABASE_URL.
    pghostaddr: str | None = None
    pgservice: str | None = None
    pgport: str | None = None


def _matches_checkout(ticket: str, url: URL) -> bool:
    root = main_checkout(subprocess_run)
    here = current_checkout(subprocess_run)
    name = f"{root.name}-{ticket}"
    branch = subprocess_run(["git", "symbolic-ref", "--quiet", "--short", "HEAD"]).strip()
    if here not in (root.parent / name, root / ".worktrees" / name) or not re.fullmatch(
        rf"[^/]+/{ticket}-.+", branch
    ):
        return False
    # worktree_env generates exactly this unquoted key in the selected checkout's .env.
    # Compare against the file, independently of environment overrides to Settings.
    configured = [
        line.removeprefix("DATABASE_URL=")
        for line in (here / ".env").read_text().splitlines()
        if line.startswith("DATABASE_URL=")
    ]
    return len(configured) == 1 and make_url(configured[0]) == url


def _local_ticket(settings: SeedSettings) -> bool:
    local = {"localhost", "127.0.0.1", "::1"}
    url = make_url(str(settings.database_url))
    ticket = re.fullmatch(r"ai_trainer_wt([1-9][0-9]*)", url.database or "")
    return (
        ticket is not None
        and url.drivername == "postgresql+psycopg"
        and url.host in local
        and url.port in (None, 5432)  # compose.yaml publishes Postgres on 5432
        and not url.query
        and settings.pghostaddr is None
        and settings.pgservice is None
        and settings.pgport is None
        and urlsplit(settings.public_base_url).hostname in local
        and _matches_checkout(ticket[1], url)
    )


async def main() -> int:
    try:
        settings = SeedSettings()
        if not _local_ticket(settings):
            raise SeedError("History seed requires a matching local ticket worktree.")
        engine = build_engine(str(settings.database_url))
        try:
            await seed_history(build_session_factory(engine))
        finally:
            await engine.dispose()
    except SeedError as error:
        print(error, file=sys.stderr)
        return 1
    except Exception:
        # CLI boundary: settings, Git and driver errors can contain credentials.
        print("History seed failed. Check local configuration and database.", file=sys.stderr)
        return 1
    print("History ready at /history (2 gym sessions, 1 empty account).")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
