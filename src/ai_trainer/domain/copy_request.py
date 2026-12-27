"""Pure parser for past-session copy requests and open-clarification follow-ups (ticket #954)."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Literal

from ai_trainer.domain.copy_date import parse_past_date
from ai_trainer.domain.sports.base import DateSource

_PL_ASCII = str.maketrans("ąćęłńóśźż", "acelnoszz")

_EXPLICIT_EXERCISE_RE = re.compile(
    r"\b\d+(?:[.,]\d+)?\s*(?:kg|lbs?|lb|km|mi|min|mins|hr|hrs|hours?|h|watts?)\b"
    r"|\b\d+(?:[.,]\d+)?w\b"
    r"|\b\d+\s*[x\u00d7]\s*\d+\b"
    r"|\b\d+\s*(?:sets?|reps?|resps?|series|seri[aei]|powtorzen|powt)\b"
    r"|\b(?:[4-9][abc]\+?|[vV]\d{1,2}|5\.\d{1,2}[a-d])\b"
)
_EXPLICIT_WATTS_RE = re.compile(r"\b\d+(?:[.,]\d+)?\s*W\b")

_COPY_CUE_RE = re.compile(
    r"\b(?:same\s+(?:session|workout|training|gym|as|like)|the\s+same\s+(?:as|like)|"
    r"log\s+the\s+same|copy|repeat|like\s+on|as\s+on|"
    r"taki\s+sam|taka\s+sama|ten\s+sam|ta\s+sama|te\s+same|to\s+samo|"
    r"skopiuj|kopiuj|powtorz|jak\s+z|jak\s+w|jak\s+na)\b"
)

_MONTH_RE = (
    r"january|jan|february|feb|march|mar|april|apr|may|june|jun|july|jul|august|aug|"
    r"september|sept|sep|october|oct|november|nov|december|dec|"
    r"styczen|stycznia|sty|luty|lutego|lut|marzec|marca|kwiecien|kwietnia|kwi|maja|maj|"
    r"czerwiec|czerwca|cze|lipiec|lipca|lip|sierpien|sierpnia|sie|wrzesien|wrzesnia|wrz|"
    r"pazdziernika|pazdziernik|paz|listopada|listopad|lis|grudzien|grudnia|gru"
)

_DATE_BODY = (
    r"day before yesterday|yesterday|today|przedwczoraj|wczoraj|dzisiaj|dzis"
    r"|\d{4}-\d{2}-\d{2}"
    r"|\d{1,2}[./-]\d{1,2}(?:[./-](?:\d{4}|\d{2}))?"
    rf"|\d{{1,2}}(?:\.|st|nd|rd|th)?(?:\s+of)?\s+(?:{_MONTH_RE})(?:,?\s+\d{{4}})?"
    rf"|(?:{_MONTH_RE})\s+\d{{1,2}}(?:st|nd|rd|th)?(?:,?\s+\d{{4}})?"
)

_TARGET_DATE_RE = re.compile(rf"\b(?:for|na|za)\s+(?P<date>{_DATE_BODY})\b")
_SOURCE_DATE_RE = re.compile(
    rf"\b(?:like on|as on|from|like|as|on|jak z|jak w|jak na|jak|ze|z)\s+(?P<date>{_DATE_BODY})\b"
)
_BARE_DATE_RE = re.compile(rf"\b(?P<date>{_DATE_BODY})\b")
_WORD_RE = re.compile(r"[^\W\d_]+")

_TODAY_WORDS = frozenset({"today", "dzisiaj", "dzis"})
_RELATIVE_PAST_WORDS = frozenset({"yesterday", "day before yesterday", "wczoraj", "przedwczoraj"})

_BOILERPLATE_WORDS = frozenset(
    {
        "a",
        "actually",
        "an",
        "as",
        "chce",
        "chcialbym",
        "copy",
        "cwiczenia",
        "cwiczen",
        "excercise",
        "excercises",
        "excersise",
        "excersises",
        "exercise",
        "exercises",
        "for",
        "from",
        "gym",
        "i",
        "in",
        "jak",
        "kopiuj",
        "like",
        "log",
        "meant",
        "my",
        "na",
        "nie",
        "no",
        "nope",
        "not",
        "ok",
        "okay",
        "on",
        "one",
        "ones",
        "please",
        "powtorz",
        "repeat",
        "sam",
        "sama",
        "same",
        "samo",
        "sesja",
        "sesje",
        "session",
        "skopiuj",
        "ta",
        "taka",
        "taki",
        "te",
        "ten",
        "that",
        "the",
        "these",
        "those",
        "to",
        "training",
        "trening",
        "workout",
        "would",
        "z",
        "za",
        "zaloguj",
        "ze",
    }
)


@dataclass(frozen=True, slots=True)
class CopySessionRequest:
    """A parsed request to copy a past session onto `target_date`."""

    source_date: date
    target_date: date
    date_source: DateSource
    filter_hint: str | None = None


def _normalize(text: str) -> str:
    return text.lower().translate(_PL_ASCII)


def _overlaps(span: tuple[int, int], excluded: tuple[int, int] | None) -> bool:
    return excluded is not None and span[0] < excluded[1] and excluded[0] < span[1]


def _parse_target(raw: str, today: date) -> tuple[date, DateSource] | None:
    if raw in _TODAY_WORDS:
        return today, "relative"
    parsed = parse_past_date(raw, today=today)
    if parsed is None:
        return None
    source: DateSource = "relative" if raw in _RELATIVE_PAST_WORDS else "stated"
    return parsed, source


def _find_target(
    text: str, today: date
) -> tuple[date, DateSource, tuple[int, int]] | Literal["invalid"] | None:
    saw_invalid = False
    for match in _TARGET_DATE_RE.finditer(text):
        parsed = _parse_target(match.group("date"), today)
        if parsed is not None:
            return parsed[0], parsed[1], match.span()
        saw_invalid = True
    return "invalid" if saw_invalid else None


def _find_source(
    text: str, today: date, *, exclude: tuple[int, int] | None, allow_bare: bool
) -> tuple[date, tuple[int, int]] | None:
    patterns = (_SOURCE_DATE_RE, _BARE_DATE_RE) if allow_bare else (_SOURCE_DATE_RE,)
    for pattern in patterns:
        for match in pattern.finditer(text):
            if _overlaps(match.span(), exclude):
                continue
            parsed = parse_past_date(match.group("date"), today=today)
            if parsed is not None:
                return parsed, match.span()
    return None


def _history_target(
    history_user_turns: Sequence[tuple[str, date]],
) -> tuple[date, DateSource] | None:
    for prior_text, prior_today in reversed(history_user_turns):
        found = _find_target(_normalize(prior_text), prior_today)
        if isinstance(found, tuple):
            return found[0], found[1]
    return None


def _extract_filter_hint(message: str, spans: Sequence[tuple[int, int]]) -> str | None:
    parts: list[str] = []
    cursor = 0
    for start, end in sorted(spans):
        parts.append(message[cursor:start])
        cursor = end
    parts.append(message[cursor:])
    kept = [
        word
        for word in _WORD_RE.findall(" ".join(parts))
        if len(word) >= 2 and _normalize(word) not in _BOILERPLATE_WORDS
    ]
    return " ".join(kept) if kept else None


def parse_copy_session_request(
    message: str,
    *,
    today: date,
    has_open_clarification: bool = False,
    inherited_target: tuple[date, DateSource] | None = None,
    history_user_turns: Sequence[tuple[str, date]] = (),
) -> CopySessionRequest | None:
    """Detects a request to copy a past session by date (EN/PL) or a correction follow-up while a
    clarification card is open. Never matches messages with explicit sets, reps, loads, distances,
    durations, power, or climbing grades."""
    norm = _normalize(message)
    if not norm.strip() or _EXPLICIT_EXERCISE_RE.search(norm) or _EXPLICIT_WATTS_RE.search(message):
        return None
    has_copy_cue = _COPY_CUE_RE.search(norm) is not None
    if not has_open_clarification and not has_copy_cue:
        return None

    target_match = _find_target(norm, today)
    if target_match == "invalid":
        return None
    target_span = target_match[2] if target_match is not None else None
    source_match = _find_source(norm, today, exclude=target_span, allow_bare=has_copy_cue)
    if source_match is None:
        return None

    source_date, source_span = source_match
    spans = [source_span]
    if target_match is not None:
        target_date, date_source, span = target_match
        spans.append(span)
    elif has_open_clarification:
        inherited = inherited_target or _history_target(history_user_turns)
        if inherited is not None:
            target_date, date_source = inherited
        else:
            target_date, date_source = today, "assumed_today"
    else:
        target_date, date_source = today, "assumed_today"

    return CopySessionRequest(
        source_date=source_date,
        target_date=target_date,
        date_source=date_source,
        filter_hint=_extract_filter_hint(message, spans),
    )
