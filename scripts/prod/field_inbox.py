"""What the field export reads from the app and how it writes a file: shared by the transcripts and
the candidate eval cases (ADR-0038, #807, #808). No text of a chat ever leaves these through an
error or a printed line."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID


@dataclass(frozen=True, slots=True)
class Draft:
    """A draft made from a message. `confirmed` is the draft as the athlete confirmed it, `None`
    without a saved session. The model's proposal is not kept: it is never a label."""

    confirmed: Mapping[str, Any] | None
    edited: bool
    discarded: bool


@dataclass(frozen=True, slots=True)
class DecisionIntent:
    """One stored routing intent from a decision record (`ApiFieldIntent`)."""

    kind: str
    sport: str | None


@dataclass(frozen=True, slots=True)
class Turn:
    role: str
    text: str
    sports: frozenset[str]
    created_at: datetime
    drafts: tuple[Draft, ...]
    intents: tuple[DecisionIntent, ...] | None = None


@dataclass(frozen=True, slots=True)
class Chat:
    id: UUID
    started_at: datetime
    last_message_at: datetime
    turns: tuple[Turn, ...]

    @property
    def folder(self) -> str:
        sports = frozenset[str]().union(*(turn.sports for turn in self.turns))
        if len(sports) > 1:
            return "mixed"
        return next(iter(sports), "general")

    @property
    def stem(self) -> str:
        return f"{self.started_at.date().isoformat()}-{self.id.hex[-12:]}"

    @property
    def file_name(self) -> str:
        return f"{self.stem}.md"


def utc_time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("no timezone")
    return parsed.astimezone(UTC)


def write_whole(path: Path, text: str) -> None:
    """All or nothing: a cut-off file would carry its marker and never be repaired."""
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(".partial")
    try:
        partial.write_text(text, encoding="utf-8", errors="replace", newline="\n")
        partial.replace(path)
    finally:
        partial.unlink(missing_ok=True)
