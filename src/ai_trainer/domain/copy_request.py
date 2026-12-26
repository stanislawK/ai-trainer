"""Pure parser for past-session copy requests and open-clarification follow-ups (ticket #954)."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from ai_trainer.domain.copy_date import parse_past_date
from ai_trainer.domain.sports.base import DateSource

_PL_ASCII = str.maketrans("ąćęłńóśźż", "acelnoszz")

_EXPLICIT_EXERCISE_RE = re.compile(
    r"\b\d+(?:[.,]\d+)?\s*(?:kg|lbs?|lb)\b"
    r"|\b\d+\s*[x\u00d7]\s*\d+\b"
    r"|\b\d+\s*(?:sets?|reps?|resps?|series|seri[aei]|powtorzen|powt)\b"
)

_COPY_CUE_RE = re.compile(
    r"\b(?:same|copy|repeat|like on|as on|taki sam|taka sama|ten sam|ta sama|"
    r"te sama|to samo|skopiuj|kopiuj|powtorz|jak z|jak w|jak na|jak)\b"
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


def _find_target(text: str, today: date) -> tuple[date, DateSource, tuple[int, int]] | None:
    for match in _TARGET_DATE_RE.finditer(text):
        parsed = _parse_target(match.group("date"), today)
        if parsed is not None:
            return parsed[0], parsed[1], match.span()
    return None


def _find_source(
    text: str, today: date, *, exclude: tuple[int, int] | None
) -> tuple[date, tuple[int, int]] | None:
    for pattern in (_SOURCE_DATE_RE, _BARE_DATE_RE):
        for match in pattern.finditer(text):
            if _overlaps(match.span(), exclude):
                continue
            parsed = parse_past_date(match.group("date"), today=today)
            if parsed is not None:
                return parsed, match.span()
    return None


def _history_target(
    history_user_messages: Sequence[str], today: date
) -> tuple[date, DateSource] | None:
    for prior in reversed(history_user_messages):
        found = _find_target(_normalize(prior), today)
        if found is not None:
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
        if _normalize(word) not in _BOILERPLATE_WORDS
    ]
    return " ".join(kept) if kept else None


def parse_copy_session_request(
    message: str,
    *,
    today: date,
    has_open_clarification: bool = False,
    history_user_messages: Sequence[str] = (),
) -> CopySessionRequest | None:
    """Detects a request to copy a past session by date (EN/PL) or a correction follow-up while a
    clarification card is open. Never matches messages with explicit sets, reps, or loads."""
    norm = _normalize(message)
    if not norm.strip() or _EXPLICIT_EXERCISE_RE.search(norm):
        return None
    if not has_open_clarification and not _COPY_CUE_RE.search(norm):
        return None

    target_match = _find_target(norm, today)
    target_span = target_match[2] if target_match is not None else None
    source_match = _find_source(norm, today, exclude=target_span)
    if source_match is None:
        return None

    source_date, source_span = source_match
    spans = [source_span]
    if target_match is not None:
        target_date, date_source, span = target_match
        spans.append(span)
    else:
        inherited = _history_target(history_user_messages, today)
        if inherited is not None:
            target_date, date_source = inherited
        else:
            target_date, date_source = today, "assumed_today"

    return CopySessionRequest(
        source_date=source_date,
        target_date=target_date,
        date_source=date_source,
        filter_hint=_extract_filter_hint(message, spans),
    )
