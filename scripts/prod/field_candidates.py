"""Candidate eval cases from confirmed sessions (ADR-0034, ADR-0038, #808).

`field_export.py` calls this after the transcripts. Each confirmed draft becomes one case in
`evals/field/inbox/candidates/<template-id>.yaml`: the athlete's message in, the confirmed draft
out. A case stays `review: pending` until the owner promotes it by hand. The files hold chat text,
so every run first deletes the cases whose message is past the retention. Only a file that carries
this script's marker line is ever changed. It prints file names and counts, never chat text.
"""

from __future__ import annotations

import codecs
import json
from collections.abc import Iterator, Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import yaml
from pydantic import JsonValue, ValidationError

from ai_trainer.application.chat import is_photo_message
from ai_trainer.domain.sports.base import DateSource, ExtractionSpec, SessionEnvelope
from ai_trainer.domain.sports.registry import UnknownSportError, default_sport_registry
from ai_trainer.domain.training import RIDES_IMPORTED_LOG
from ai_trainer.llm.evals.inputs import EvalCaseInputs
from ai_trainer.llm.extract import build_extract_deps
from ai_trainer.llm.router import ROUTER_TEMPLATE_ID, ChatTurn, build_router_deps
from ai_trainer.settings import Settings
from scripts.prod.field_inbox import Chat, DecisionIntent, utc_time, write_whole

FOLDER = "candidates"
MARKER = "# field-export candidates"
# The export leaves the timezone out; every committed extraction case uses this one.
TIMEZONE = "Europe/Warsaw"

_HEADER = f"""{MARKER}
# Not reviewed yet: evals/field/README.md says how to check a case and promote it. A run rewrites
# this file, so a comment is lost and an edited value is kept. Keep the first line.
"""
# What the export puts for an email, a phone number or the owner's name (`scrub_personal_data`).
_PLACEHOLDERS = ("[email]", "[phone]", "[name]")
_HISTORY_TURNS: int = Settings.model_fields["chat_history_turns"].default

type _Case = dict[str, Any]


class _Confirmed(SessionEnvelope):
    """The parts of a confirmed draft that an extraction can hold."""

    occurred_on: date
    date_source: DateSource
    payload: dict[str, JsonValue]


class _UnmappedError(Exception):
    """A draft that makes no case. The message is safe to print."""


def _read(path: Path) -> dict[str, Any] | None:
    """The file's content, or `None` for one this script can't safely rewrite."""
    try:
        text = path.read_text(encoding="utf-8-sig")
        body = yaml.safe_load(text)
    except ValueError, yaml.YAMLError:
        return None
    if text.partition("\n")[0].rstrip() != MARKER or not isinstance(body, dict):
        return None
    body["cases"] = body.get("cases") or []
    if not isinstance(body["cases"], list) or not all(isinstance(c, dict) for c in body["cases"]):
        return None
    return body


def _outlived(path: Path, cutoff: datetime) -> bool:
    """Whether a file `_read` refused is this script's own and was last written before the cutoff,
    so every message in it is older still."""
    first = path.read_bytes().removeprefix(codecs.BOM_UTF8).partition(b"\n")[0]
    written = datetime.fromtimestamp(path.stat().st_mtime, UTC)
    return first.rstrip() == MARKER.encode() and written < cutoff


def _write(path: Path, body: dict[str, Any]) -> None:
    dumped = yaml.safe_dump(body, sort_keys=False, allow_unicode=True, width=100)
    write_whole(path, _HEADER + dumped)


def _keep(path: Path, body: dict[str, Any], kept: list[_Case]) -> int:
    """Leaves only `kept` in the file, or no file when that is none. Returns how many went."""
    gone = len(body["cases"]) - len(kept)
    if not kept and gone:
        path.unlink()
    elif gone:
        _write(path, {**body, "cases": kept})
    return gone


def _sent_at(case: _Case) -> datetime | None:
    metadata = case.get("metadata")
    try:
        return utc_time(str(metadata["sent_at"])) if isinstance(metadata, dict) else None
    except KeyError, ValueError:
        return None


def delete_expired(inbox: Path, cutoff: datetime) -> None:
    """Also what a killed run left half-written: it holds chat text and no later run reads it."""
    expired = 0
    for path in inbox.glob(f"{FOLDER}/*.extract.partial"):
        path.unlink()
    for path in sorted(inbox.glob(f"{FOLDER}/*.yaml")):
        name = path.relative_to(inbox).as_posix()
        body = _read(path)
        if body is None and _outlived(path, cutoff):
            path.unlink()
            print(f"deleted {name}: unreadable, and all it held has expired")
            continue
        if body is None:
            print(f"left {name} alone: no marker line, or not a list of cases; repair it")
            continue
        times = [(case, _sent_at(case)) for case in body["cases"]]
        kept = [case for case, sent_at in times if sent_at is None or sent_at >= cutoff]
        if undated := sum(sent_at is None for _, sent_at in times):
            print(f"kept {undated} in {name} without a readable sent_at; never cleaned up")
        expired += _keep(path, body, kept)
    if expired:
        print(f"expired candidates: {expired}")


def _expected(draft: _Confirmed) -> tuple[ExtractionSpec, dict[str, Any]]:
    """The sport's extraction and the output its template should have given."""
    try:
        spec = default_sport_registry().get(str(draft.payload.get("sport"))).extraction
    except UnknownSportError:
        spec = None
    if spec is None:
        raise _UnmappedError("no sport extracts it")
    extraction = spec.output_type.from_draft(
        draft.payload,
        occurred_on=draft.occurred_on,
        date_source=draft.date_source,
        envelope=SessionEnvelope(duration_min=draft.duration_min, rpe=draft.rpe),
    )
    return spec, extraction.model_dump(mode="json")


def _name(chat: Chat, turn_index: int, draft_index: int) -> str:
    """The same on every run: a turn's position isn't, as a cut export drops early turns."""
    sent_at = chat.turns[turn_index].created_at.isoformat()
    return f"{chat.stem} at {sent_at}" + (f" draft {draft_index + 1}" if draft_index else "")


def _case(chat: Chat, turn_index: int, draft_index: int) -> tuple[str, _Case]:
    """The template's ID and the case for one confirmed draft."""
    turn = chat.turns[turn_index]
    draft = turn.drafts[draft_index]
    try:
        spec, expected = _expected(_Confirmed.model_validate(draft.confirmed))
    except ValidationError:
        # Its text quotes the draft.
        raise _UnmappedError("the draft doesn't read") from None
    except ValueError as error:
        raise _UnmappedError(str(error)) from None
    deps = build_extract_deps(
        message=turn.text,
        history=[
            ChatTurn.model_validate({"role": earlier.role, "text": earlier.text})
            for earlier in chat.turns[:turn_index]
        ],
        now=turn.created_at,
        timezone=TIMEZONE,
        history_turns=_HISTORY_TURNS,
    )
    metadata: dict[str, Any] = {
        "field": f"evals/field/{chat.folder}/{chat.file_name}",
        "review": "pending",
        "sent_at": turn.created_at.isoformat(),
    }
    # "100 100 100" reads as a phone number, so the message can lose what the draft still holds.
    shown = turn.text + json.dumps(expected)
    marks = {
        "edited": draft.edited,
        "discarded": any(other.discarded for other in turn.drafts),
        "scrubbed": any(placeholder in shown for placeholder in _PLACEHOLDERS),
    }
    if any(marks.values()):
        metadata["worth_a_look"] = [mark for mark, holds in marks.items() if holds]
    return spec.template_id, {
        "name": _name(chat, turn_index, draft_index),
        "inputs": EvalCaseInputs(prompt=turn.text, deps=deps.model_dump(mode="json")).model_dump(),
        "metadata": metadata,
        "expected_output": expected,
    }


def _confirmed(chat: Chat, cutoff: datetime) -> Iterator[tuple[int, int]]:
    """Where the chat's confirmed drafts are. An imported ride has no log to extract, a photo turn
    keeps only a label, and a message past the cutoff would be deleted by the next run."""
    for turn_index, turn in enumerate(chat.turns):
        if (
            turn.text == RIDES_IMPORTED_LOG
            or is_photo_message(turn.text)
            or turn.created_at < cutoff
        ):
            continue
        for draft_index, draft in enumerate(turn.drafts):
            if draft.confirmed is not None:
                yield turn_index, draft_index


def _turn_decision(chat: Chat, user_index: int) -> tuple[DecisionIntent, ...] | None:
    """First stored routing decision on the assistant reply before the next athlete turn."""
    for turn in chat.turns[user_index + 1 :]:
        if turn.role == "user":
            break
        if turn.intents is not None:
            return turn.intents
    return None


def _next_user_message(chat: Chat, user_index: int) -> str | None:
    for turn in chat.turns[user_index + 1 :]:
        if turn.role == "user":
            return turn.text
    return None


def _router_case(chat: Chat, turn_index: int, intents: tuple[DecisionIntent, ...]) -> _Case:
    turn = chat.turns[turn_index]
    deps = build_router_deps(
        message=turn.text,
        history=[
            ChatTurn.model_validate({"role": earlier.role, "text": earlier.text})
            for earlier in chat.turns[:turn_index]
        ],
        athlete_sports=[],
        now=turn.created_at,
        timezone=TIMEZONE,
        history_turns=_HISTORY_TURNS,
    )
    metadata: dict[str, Any] = {
        "field": f"evals/field/{chat.folder}/{chat.file_name}",
        "review": "pending",
        "label_source": "model",
        "sent_at": turn.created_at.isoformat(),
    }
    next_message = _next_user_message(chat, turn_index)
    if next_message is not None:
        metadata["next_message"] = next_message
    shown = turn.text + (next_message or "")
    if any(placeholder in shown for placeholder in _PLACEHOLDERS):
        metadata["worth_a_look"] = ["scrubbed"]
    return {
        "name": _name(chat, turn_index, 0),
        "inputs": EvalCaseInputs(prompt=turn.text, deps=deps.model_dump(mode="json")).model_dump(),
        "metadata": metadata,
        "expected_output": {
            "intents": [{"kind": intent.kind, "sport": intent.sport} for intent in intents]
        },
    }


def _collect_router_cases(chats: Sequence[Chat], cutoff: datetime) -> list[_Case]:
    cases: list[_Case] = []
    for chat in chats:
        for turn_index, turn in enumerate(chat.turns):
            if turn.role != "user" or turn.created_at < cutoff:
                continue
            intents = _turn_decision(chat, turn_index)
            if intents is not None:
                cases.append(_router_case(chat, turn_index, intents))
    return cases


def _delete_withdrawn(chats: Sequence[Chat], inbox: Path) -> None:
    """The cases of drafts the athlete has undone since: nobody stands behind that answer now."""
    unconfirmed = {
        _name(chat, turn_index, draft_index)
        for chat in chats
        for turn_index, turn in enumerate(chat.turns)
        for draft_index, draft in enumerate(turn.drafts)
        if draft.confirmed is None
    }
    withdrawn = 0
    for path in sorted(inbox.glob(f"{FOLDER}/*.yaml")):
        if path.name == f"{ROUTER_TEMPLATE_ID}.yaml":
            continue
        body = _read(path)
        if body is not None:
            kept = [case for case in body["cases"] if case.get("name") not in unconfirmed]
            withdrawn += _keep(path, body, kept)
    if withdrawn:
        print(f"withdrawn candidates: {withdrawn}")


def add(chats: Sequence[Chat], inbox: Path, cutoff: datetime) -> None:
    """A case for every confirmed draft and stored routing decision that has none yet. One already
    in its file is left as it is, so the owner's edits survive, unless its draft has been undone."""
    _delete_withdrawn(chats, inbox)
    counts = {"new": 0, "unchanged": 0, "skipped": 0}
    found: dict[str, list[_Case]] = {}
    for chat in chats:
        for turn_index, draft_index in _confirmed(chat, cutoff):
            try:
                template_id, case = _case(chat, turn_index, draft_index)
            except _UnmappedError as error:
                counts["skipped"] += 1
                print(f"skipped a candidate of {chat.stem}: {error}")
                continue
            found.setdefault(template_id, []).append(case)
    router_cases = _collect_router_cases(chats, cutoff)
    if router_cases:
        found.setdefault(ROUTER_TEMPLATE_ID, []).extend(router_cases)
    for template_id, cases in found.items():
        path = inbox / FOLDER / f"{template_id}.yaml"
        body: dict[str, Any] | None = {"name": template_id, "cases": []}
        if path.exists():
            body = _read(path)
        if body is None:  # Named by `delete_expired`.
            counts["skipped"] += len(cases)
            continue
        names = {case.get("name") for case in body["cases"]}
        new = [case for case in cases if case["name"] not in names]
        counts["unchanged"] += len(cases) - len(new)
        counts["new"] += len(new)
        if new:
            _write(path, {**body, "cases": [*body["cases"], *new]})
            print(f"added {len(new)} to {path.relative_to(inbox).as_posix()}")
    if any(counts.values()):
        print("candidates " + ", ".join(f"{name}: {count}" for name, count in counts.items()))
