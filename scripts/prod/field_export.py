"""Write your own exported chats to the git-ignored review inbox (ADR-0038, #807).

Calls `GET /api/admin/field/chats` once and writes one Markdown transcript per conversation to
`evals/field/inbox/<sport>/`, then one candidate eval case per confirmed draft to
`evals/field/inbox/candidates/` (`field_candidates.py`, #808). The candidates use the project's own
models and PyYAML, so run it in the project's environment; without them the transcripts are still
written and expired, and the run exits 1. It prints file names and counts, never
chat text.

    uv run python scripts/prod/field_export.py --since <Nd|YYYY-MM-DD> [--url <base>]

The `field:read` token comes from the macOS Keychain (`service="ai-trainer-field-read"`,
`account="field"`), or from `FIELD_API_TOKEN` when the URL is a loopback host, so a local run never
uses the production token. Every run first deletes inbox transcripts and candidates older than the
chat retention (ADR-0021). Only files that carry a marker line of this export are ever rewritten or
deleted.

Exit codes: 0 done, 1 failed, 2 usage error, 3 missing token.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any
from urllib.parse import urlencode, urlsplit
from urllib.request import Request
from uuid import UUID

_REPO_ROOT = Path(__file__).resolve().parents[2]
# Run by path, only this file's folder is on `sys.path`.
sys.path.insert(0, str(_REPO_ROOT))

from scripts.prod import api  # noqa: E402 -- needs the repo root on `sys.path` first
from scripts.prod.field_inbox import (  # noqa: E402 -- needs the repo root on `sys.path` first
    Chat,
    DecisionIntent,
    Draft,
    Turn,
    utc_time,
    write_whole,
)

INBOX = _REPO_ROOT / "evals/field/inbox"
CHATS_PATH = "/api/admin/field/chats"
KEYCHAIN_SERVICE = "ai-trainer-field-read"
KEYCHAIN_ACCOUNT = "field"
LOCAL_TOKEN_VARIABLE = "FIELD_API_TOKEN"
FIELD_READ_SCOPE = "field:read"
API_NAME = "field API"
RETENTION_DAYS = 14
# The app scrubs up to 1,000 turns before it answers, which takes seconds.
TIMEOUT_SECONDS = 60

_DAYS = re.compile(r"([1-9][0-9]*)d")
_SPORT = re.compile(r"[a-z][a-z0-9_-]*")
_MARKER = re.compile(r"<!-- field-export last_message_at=(\S+) -->")
_PARTIAL = re.compile(r"\d{4}-\d{2}-\d{2}-[0-9a-f]{12}\.partial")
_LABELS = {"user": "You", "assistant": "App"}


def _since_date(value: str, now: datetime) -> date:
    days = _DAYS.fullmatch(value)
    if days is not None:
        return (now - timedelta(days=int(days.group(1)))).date()
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError("not YYYY-MM-DD")
    return parsed


def _parse_draft(raw: Mapping[str, Any]) -> Draft:
    confirmed, edited, discarded = raw["confirmed_payload"], raw["edited"], raw["discarded"]
    if not isinstance(confirmed, dict | None) or {type(edited), type(discarded)} != {bool}:
        raise ValueError("bad draft")
    return Draft(confirmed=confirmed, edited=edited, discarded=discarded)


def _parse_intents(raw: object) -> tuple[DecisionIntent, ...] | None:
    if raw is None:
        return None
    if not isinstance(raw, list):
        raise ValueError("bad intents")
    parsed: list[DecisionIntent] = []
    for item in raw:
        if not isinstance(item, Mapping):
            raise ValueError("bad intent")
        kind = item.get("kind")
        sport = item.get("sport")
        if not isinstance(kind, str) or not isinstance(sport, str | None):
            raise ValueError("bad intent")
        parsed.append(DecisionIntent(kind=kind, sport=sport))
    return tuple(parsed)


def _parse_turn(raw: Mapping[str, Any]) -> Turn:
    role, text, sports = raw["role"], raw["text"], raw["sports"]
    if role not in _LABELS or not isinstance(text, str):
        raise ValueError("bad turn")
    # A sport becomes a folder name, so nothing that could leave the inbox passes.
    if not all(_SPORT.fullmatch(sport) for sport in sports):
        raise ValueError("bad sport")
    return Turn(
        role=role,
        text=text.strip(),
        sports=frozenset(sports),
        created_at=utc_time(raw["created_at"]),
        # An app released before #806 sends none.
        drafts=tuple(_parse_draft(draft) for draft in raw.get("drafts", ())),
        intents=_parse_intents(raw.get("intents")),
    )


def _parse_chats(payload: Mapping[str, Any]) -> list[Chat]:
    """Every conversation, checked before any is written. The error never quotes the response."""
    try:
        return [
            Chat(
                id=UUID(raw["id"]),
                started_at=utc_time(raw["started_at"]),
                last_message_at=utc_time(raw["last_message_at"]),
                turns=tuple(_parse_turn(turn) for turn in raw["turns"]),
            )
            for raw in payload["conversations"]
        ]
    except AttributeError, KeyError, TypeError, ValueError:
        raise api.ApiClientError(f"{API_NAME} answered with an unexpected shape") from None


def _render(chat: Chat) -> str:
    started = chat.started_at
    blocks = [
        f"<!-- field-export last_message_at={chat.last_message_at.isoformat()} -->\n"
        f"# Chat transcript — {chat.folder}, {started.day} {started:%b %Y}",
        "Exported from the app, with emails, phone numbers and the owner's name replaced, best "
        "effort. It holds reply text only: cards aren't included. Read it before moving it out "
        "of the inbox.",
    ]
    for number, turn in enumerate(chat.turns):
        if number == 0 or turn.role == "user":
            blocks.append("---")
        blocks.append(f"**{_LABELS[turn.role]}:** {turn.text or '*(no text)*'}")
    blocks += ["---", "## Notes"]
    return "\n\n".join(blocks) + "\n"


def _exported_files(inbox: Path) -> dict[Path, datetime]:
    """The inbox files that carry the marker, with the last message each one holds."""
    found = {}
    for path in inbox.rglob("*.md"):
        with path.open(encoding="utf-8-sig", errors="replace") as file:
            marker = _MARKER.fullmatch(file.readline().rstrip("\n"))
        if marker is None:
            continue
        try:
            found[path] = utc_time(marker.group(1))
        except ValueError:
            continue
    return found


def _delete_expired(inbox: Path, cutoff: datetime) -> int:
    """Also what a killed run left half-written: it holds chat text and no later run reads it."""
    for path in inbox.rglob("*.partial"):
        if _PARTIAL.fullmatch(path.name):
            path.unlink()
    expired = [path for path, last in _exported_files(inbox).items() if last < cutoff]
    for path in expired:
        path.unlink()
    return len(expired)


def _save(chats: Sequence[Chat], inbox: Path) -> None:
    """Write what is new or has grown, one file per conversation, and print names and counts."""
    exported = _exported_files(inbox)
    counts = {"new": 0, "rewritten": 0, "unchanged": 0, "skipped": 0}
    for chat in chats:
        target = inbox / chat.folder / chat.file_name
        copies = {path: last for path, last in exported.items() if path.name == chat.file_name}
        current = any(last >= chat.last_message_at for last in copies.values())
        name = target.relative_to(inbox).as_posix()
        if current:
            counts["unchanged"] += 1
            continue
        if target.exists() and target not in copies:
            counts["skipped"] += 1
            print(f"skipped {name}: it has no field-export comment, so it is never cleaned up")
            continue
        write_whole(target, _render(chat))
        for path in copies.keys() - {target}:
            path.unlink()
        outcome = "rewritten" if copies else "new"
        counts[outcome] += 1
        print(f"{outcome} {name}")
    print(", ".join(f"{name}: {count}" for name, count in counts.items()))


def _read_token(base_url: str) -> str:
    if urlsplit(base_url).hostname not in api.LOCAL_HOSTS:
        return api.read_keychain_token(
            KEYCHAIN_SERVICE, KEYCHAIN_ACCOUNT, scope=FIELD_READ_SCOPE
        ).strip()
    token = os.environ.get(LOCAL_TOKEN_VARIABLE, "").strip()
    if not token:
        raise api.MissingTokenError(
            f"{LOCAL_TOKEN_VARIABLE} is not set; create a {FIELD_READ_SCOPE!r} token at "
            f"{api.TOKENS_PAGE} of the local app"
        )
    return token


def _candidates() -> ModuleType | None:
    """The candidates script, or `None` when the environment lacks a package it needs."""
    try:
        from scripts.prod import field_candidates  # here: transcripts need no package
    except ImportError as error:
        print(
            f"field_export: no candidates, and none expired ({type(error).__name__}); "
            "run `uv sync`",
            file=sys.stderr,
        )
        return None
    return field_candidates


def _export(base_url: str, since: date, *, inbox: Path, cutoff: datetime) -> bool:
    """False when the transcripts were written but the candidates couldn't be."""
    # Before anything that can fail, so an expired token doesn't keep old chats around.
    print(f"expired: {_delete_expired(inbox, cutoff)}")
    candidates = _candidates()
    if candidates is not None:
        candidates.delete_expired(inbox, cutoff)
    if not base_url:
        raise api.ApiClientError("OPS_API_URL is not set (or pass --url)")
    api.check_base_url(base_url)
    token = _read_token(base_url)
    request = Request(
        f"{base_url.rstrip('/')}{CHATS_PATH}?{urlencode({'since': since.isoformat()})}",
        headers={"Authorization": f"Bearer {token}", "User-Agent": api.USER_AGENT},
    )
    payload = api.fetch_ops_json(
        request, token=token, scope=FIELD_READ_SCOPE, api_name=API_NAME, timeout=TIMEOUT_SECONDS
    )
    chats = _parse_chats(payload)
    recent = [chat for chat in chats if chat.last_message_at >= cutoff]
    if len(recent) < len(chats):
        print(f"left out {len(chats) - len(recent)} older than {RETENTION_DAYS} days")
    _save(recent, inbox)
    if candidates is not None:
        # Every recent chat: a draft can be confirmed after its transcript was written.
        candidates.add(recent, inbox, cutoff)
    if payload.get("truncated"):
        print("field_export: the export was truncated; use a later --since", file=sys.stderr)
    return candidates is not None


def main(
    argv: Sequence[str] | None = None, *, inbox: Path = INBOX, now: datetime | None = None
) -> int:
    parser = argparse.ArgumentParser(
        description="Write your own exported chats to the git-ignored review inbox."
    )
    parser.add_argument(
        "--since", required=True, help="First day of activity: YYYY-MM-DD, or days back like 7d."
    )
    parser.add_argument("--url", help="Base URL for the app (defaults to OPS_API_URL).")
    args = parser.parse_args(argv)
    now = now or api._utc_now()
    try:
        since = _since_date(args.since, now)
    except OverflowError, ValueError:
        parser.error("--since must be YYYY-MM-DD or a number of days like 7d")
    base_url = (args.url if args.url is not None else os.environ.get("OPS_API_URL", "")).strip()

    try:
        complete = _export(
            base_url, since, inbox=inbox, cutoff=now - timedelta(days=RETENTION_DAYS)
        )
    except api.MissingTokenError as error:
        print(f"field_export: {error}", file=sys.stderr)
        return api.EXIT_NO_TOKEN
    except api.ApiClientError as error:
        print(f"field_export: {error}", file=sys.stderr)
        return api.EXIT_FAILED
    except OSError as error:
        print(f"field_export: the inbox failed ({type(error).__name__})", file=sys.stderr)
        return api.EXIT_FAILED
    return 0 if complete else api.EXIT_FAILED


if __name__ == "__main__":  # pragma: no cover -- CLI entry point, not imported
    raise SystemExit(main())
