"""Rebuilds one synthetic local user from named scenarios (ADR-0013, #881, #882).

Run with `make seed s="<names>"` and `make seed-list`, or `uv run python -m scripts.seed`, which
also takes `--cookie`, `--as`, `--today`, and `--open`. It writes only to this checkout's own
local development database.
"""

import argparse
import asyncio
import json
import os
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import TextIO
from urllib.parse import urlsplit
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.clock import UtcClock
from ai_trainer.adapters.db import build_engine, build_session_factory
from ai_trainer.adapters.sessions_repository import SqlAlchemySessionsRepository
from ai_trainer.application.ports.clock import ClockPort
from ai_trainer.domain.sessions import NewSession
from scripts.dev_session import build_cookie_payload
from scripts.seed.browser import (
    ensure_browser_installed,
    ensure_served_checkout,
    landing_url,
    open_signed_in_browser,
)
from scripts.seed.guard import SeedError, SeedSettings, local_checkout
from scripts.seed.scenario import Account, Scenario, SeedData, combine, describe, discover, select
from scripts.seed.shared_writer import write_catalogue, write_knowledge, write_venues
from scripts.seed.writer import write
from scripts.worktree import _served_checkout, current_checkout, subprocess_run

# The sports whose sessions History lists; the others show only in Chat until M2.
_IN_HISTORY = frozenset({"gym", "cycling"})
_AS_SLUG = re.compile(r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$")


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


def _apply_as(
    chosen: Sequence[Scenario],
    known: Mapping[str, Scenario],
    account: Account,
    as_name: str | None,
) -> Account:
    if as_name is None:
        return account
    if not _AS_SLUG.fullmatch(as_name):
        raise SeedError(
            f"Invalid --as name {as_name!r}: use lowercase letters, digits and inner hyphens."
        )
    reserved = {name for name, scenario in known.items() if scenario.kind == "account"}
    if as_name in reserved:
        raise SeedError(f"--as {as_name!r} is a reserved account name. Nothing was seeded.")
    if any(scenario.name == "admin" for scenario in chosen):
        raise SeedError("Cannot combine the admin account scenario with --as. Nothing was seeded.")
    return replace(account, sub=f"seed-{as_name}", email=f"seed-{as_name}@example.com")


def _parse_anchor(today_arg: str | None, clock: ClockPort) -> datetime:
    if today_arg is None:
        return clock.now()
    try:
        chosen_date = date.fromisoformat(today_arg)
    except ValueError:
        raise SeedError(f"Invalid --today date {today_arg!r}: expected YYYY-MM-DD.") from None
    return datetime.combine(chosen_date, time(12, 0), tzinfo=UTC)


def _oldest_chat_only(data: SeedData, anchor: datetime) -> datetime:
    """The anchor, or the oldest thing dated before it that only Chat shows. Gym sessions and
    rides are left out: History keeps showing them."""
    logs = [s for s in data.sessions if s.sport_id not in _IN_HISTORY]
    logs += [d.session for d in data.drafts] + [d.asks_about for d in data.drafts if d.asks_about]
    asked = [turn.asked_at for chat in data.chats for turn in chat.turns]
    return min([anchor, *(log.logged_at for log in logs), *asked])


def in_chat(data: SeedData) -> bool:
    """Whether the run seeded something only Chat shows, so its window opens there."""
    return bool(data.drafts or data.chats) or any(
        s.sport_id not in _IN_HISTORY for s in data.sessions
    )


async def _seed_shared(
    factory: Callable[[], AsyncSession],
    clock: ClockPort,
    data: SeedData,
    *,
    acting_user_id: UUID,
    out: TextIO,
) -> None:
    if data.knowledge:
        sources_count = await write_knowledge(factory, clock, acting_user_id=acting_user_id)
        print(f"Seeded knowledge: {_count(sources_count, 'source')}", file=out)
    if data.catalogue:
        written, exercise_count = await write_catalogue(factory)
        if written:
            print(f"Seeded catalogue: {_count(exercise_count, 'exercise')}", file=out)
        else:
            print("Skipped catalogue: real catalogue exercises are already present.", file=out)


async def seed(
    factory: Callable[[], AsyncSession],
    clock: ClockPort,
    account: Account,
    data: SeedData,
    settings: SeedSettings,
    *,
    cookie: str | None = None,
    open_browser: bool = False,
    anchor: datetime | None = None,
) -> tuple[dict[str, object], str] | None:
    """Everything after the guard. A login session is opened for `cookie` or `open_browser`."""
    if cookie not in (None, "-"):
        _check_cookie_path(cookie)
    # Before the athlete, whose arrivals look their gym up there.
    venues_count = await write_venues(factory, clock) if data.venues else 0
    user = await write(
        factory,
        clock,
        account,
        data,
        retention_days=settings.conversation_retention_days,
        max_options=settings.max_clarification_options,
    )
    browser_target: tuple[dict[str, object], str] | None = None
    if cookie is not None or open_browser:
        session = await SqlAlchemySessionsRepository(factory).create(
            NewSession(
                user_id=user.id,
                expires_at=clock.now() + timedelta(days=settings.session_ttl_days),
            )
        )
        payload = build_cookie_payload(session, secure=settings.session_cookie_secure)
        if cookie is not None:
            _save_cookie(json.dumps(payload), cookie)
        else:
            host = urlsplit(settings.public_base_url).hostname
            if host is not None:
                payload = {**payload, "domain": host}
            url = landing_url(settings.public_base_url, account, in_chat=in_chat(data))
            browser_target = (payload, url)
    # With `--cookie -` stdout holds the cookie's JSON alone, ready for a pipe.
    out = sys.stderr if cookie == "-" else sys.stdout
    # A draft-question's earlier session is saved as a session too.
    sessions = len(data.sessions) + sum(d.asks_about is not None for d in data.drafts)
    counts = [
        _count(sessions, "session"),
        _count(len(data.sport_profiles), "sport"),
        _count(len(data.goals), "goal"),
    ]
    for items, noun in ((data.drafts, "draft"), (data.chats, "chat")):
        if items:
            counts.append(_count(len(items), noun))
    origin = settings.public_base_url
    print(f"Seeded {account.email}: {', '.join(counts)}", file=out)
    await _seed_shared(factory, clock, data, acting_user_id=user.id, out=out)
    if venues_count:
        print(f"Seeded venues: {_count(venues_count, 'venue')}", file=out)
    print(f"{origin}/  {origin}/history  {origin}/stats", file=out)
    if account.hint is not None:
        print(account.hint, file=out)
    cutoff = clock.now() - timedelta(days=settings.conversation_retention_days)
    if (
        anchor is not None
        and (data.sessions or data.drafts or data.chats)
        and _oldest_chat_only(data, anchor) < cutoff
    ):
        print(
            f"Warning: --today {anchor.date().isoformat()} dates chats older than "
            f"CONVERSATION_RETENTION_DAYS ({settings.conversation_retention_days}); "
            "they are hidden from chat and eligible for purge. Only gym sessions "
            "and rides stay visible, in History.",
            file=out,
        )
    return browser_target


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="scripts.seed", description="Rebuild one synthetic local user from named scenarios."
    )
    parser.add_argument("names", nargs="*", help="scenarios to combine (default: athlete)")
    parser.add_argument("--list", action="store_true", help="show the scenarios and stop")
    parser.add_argument(
        "--as",
        dest="as_name",
        metavar="NAME",
        help="seed a separate user seed-NAME@example.com instead of the default account",
    )
    parser.add_argument(
        "--today",
        metavar="YYYY-MM-DD",
        help="fix the scenario data anchor date (UTC noon)",
    )
    parser.add_argument(
        "--open",
        action="store_true",
        help="sign the seeded user in and open a headed Playwright Chromium window",
    )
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
    if args.open and args.cookie is not None:
        raise SeedError("Use either --open or --cookie, not both. Nothing was seeded.")
    chosen = select(args.names, known)
    clock = UtcClock()
    anchor = _parse_anchor(args.today, clock)
    account, data = combine(chosen, anchor)
    account = _apply_as(chosen, known, account, args.as_name)
    if args.open:
        ensure_served_checkout(_served_checkout(subprocess_run), current_checkout(subprocess_run))
        await asyncio.to_thread(ensure_browser_installed)
    browser_target: tuple[dict[str, object], str] | None = None
    try:
        settings = SeedSettings()
        if data.knowledge or data.catalogue:
            if not local_checkout(settings, allow_main=False):
                raise SeedError(
                    "Shared scenarios (knowledge, catalogue) are refused in the main checkout "
                    "and need this worktree's own local development database."
                )
        elif not local_checkout(settings):
            raise SeedError(
                "Seeding needs this checkout's own local development database, as in its .env."
            )
        engine = build_engine(str(settings.database_url))
        try:
            browser_target = await seed(
                build_session_factory(engine),
                clock,
                account,
                data,
                settings,
                cookie=args.cookie,
                open_browser=args.open,
                anchor=anchor if args.today is not None else None,
            )
        finally:
            await engine.dispose()
    except SeedError:
        raise
    except Exception:
        # Settings, Git and driver errors can contain credentials. A broken scenario holds none,
        # so its own error was left to show above.
        raise SeedError("Seeding failed. Check the local database and .env.") from None
    if browser_target is not None:
        payload, url = browser_target
        await asyncio.to_thread(open_signed_in_browser, payload, url)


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
