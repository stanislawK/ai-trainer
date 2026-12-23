"""Rebuilds one synthetic local user from named scenarios (ADR-0013, #881).

Run with `make seed s="<names>"` and `make seed-list`, or `uv run python -m scripts.seed`, which
also takes `--cookie`. It writes only to this checkout's own local development database.
"""

import argparse
import asyncio
import json
import os
import sys
from collections.abc import Callable, Sequence
from datetime import timedelta
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.clock import UtcClock
from ai_trainer.adapters.db import build_engine, build_session_factory
from ai_trainer.adapters.sessions_repository import SqlAlchemySessionsRepository
from ai_trainer.application.ports.clock import ClockPort
from ai_trainer.domain.sessions import NewSession
from scripts.dev_session import build_cookie_payload
from scripts.seed.guard import SeedError, SeedSettings, local_checkout
from scripts.seed.scenario import Account, SeedData, combine, describe, discover, select
from scripts.seed.writer import write


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}{'' if number == 1 else 's'}"


def _check_cookie_path(target: str) -> None:
    """Before anything is written: a bad path would otherwise fail after the user was rebuilt."""
    try:
        Path(target).parent.mkdir(parents=True, exist_ok=True)
        os.close(os.open(target, os.O_WRONLY | os.O_CREAT, 0o600))
    except OSError:
        raise SeedError(f"Can't write the cookie to {target}. Nothing was seeded.") from None


def _save_cookie(cookie: str, target: str) -> None:
    if target == "-":
        print(cookie)
        return
    descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w") as file:
        os.fchmod(descriptor, 0o600)  # a file that already existed keeps its mode until here
        file.write(f"{cookie}\n")


async def seed(
    factory: Callable[[], AsyncSession],
    clock: ClockPort,
    account: Account,
    data: SeedData,
    settings: SeedSettings,
    *,
    cookie: str | None = None,
) -> None:
    """Everything after the guard. A login session is opened only for `cookie`, a path or `-`."""
    if cookie not in (None, "-"):
        _check_cookie_path(cookie)
    user = await write(
        factory, clock, account, data, retention_days=settings.conversation_retention_days
    )
    if cookie is not None:
        session = await SqlAlchemySessionsRepository(factory).create(
            NewSession(
                user_id=user.id,
                expires_at=clock.now() + timedelta(days=settings.session_ttl_days),
            )
        )
        payload = build_cookie_payload(session, secure=settings.session_cookie_secure)
        _save_cookie(json.dumps(payload), cookie)
    # With `--cookie -` stdout holds the cookie's JSON alone, ready for a pipe.
    out = sys.stderr if cookie == "-" else sys.stdout
    counts = (
        _count(len(data.sessions), "session"),
        _count(len(data.sport_profiles), "sport"),
        _count(len(data.goals), "goal"),
    )
    origin = settings.public_base_url
    print(f"Seeded {account.email}: {', '.join(counts)}", file=out)
    print(f"{origin}/history  {origin}/stats", file=out)
    if account.hint is not None:
        print(account.hint, file=out)


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="scripts.seed", description="Rebuild one synthetic local user from named scenarios."
    )
    parser.add_argument("names", nargs="*", help="scenarios to combine (default: athlete)")
    parser.add_argument("--list", action="store_true", help="show the scenarios and stop")
    parser.add_argument(
        "--cookie",
        metavar="PATH",
        help="also sign the user in, and write the cookie to PATH (mode 600) or `-` for stdout",
    )
    return parser.parse_args(argv)


async def _run(args: argparse.Namespace) -> None:
    known = discover()
    if args.list:
        print(describe(known))
        return
    chosen = select(args.names, known)
    clock = UtcClock()
    account, data = combine(chosen, clock.now())
    try:
        settings = SeedSettings()
        if not local_checkout(settings):
            raise SeedError(
                "Seeding needs this checkout's own local development database, as in its .env."
            )
        engine = build_engine(str(settings.database_url))
        try:
            await seed(
                build_session_factory(engine), clock, account, data, settings, cookie=args.cookie
            )
        finally:
            await engine.dispose()
    except SeedError:
        raise
    except Exception:
        # Settings, Git and driver errors can contain credentials. A broken scenario holds none,
        # so its own error was left to show above.
        raise SeedError("Seeding failed. Check the local database and .env.") from None


async def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        await _run(args)
    except SeedError as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
