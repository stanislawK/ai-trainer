"""Pure domain matching for resolving open single-select choice cards and filtering pending
drafts from typed chat replies (ADR-0015, ADR-0022, ticket #956)."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from ai_trainer.domain.clarification import Clarification

_PL_ASCII = str.maketrans("ąćęłńóśźż", "acelnoszz")

_REJECTION_PATTERNS = (
    re.compile(r"\bnot\s+(?:those|these|that)\b"),
    re.compile(r"\bneither\b"),
    re.compile(r"\bnone\s+of\s+(?:those|these)\b"),
    re.compile(r"\bwrong\s+ones?\b"),
    re.compile(r"\bdifferent\s+(?:one|session)\b"),
    re.compile(r"\bnie\s+(?:te|ta|ten|to)\b"),
    re.compile(r"\bzaden\b"),
    re.compile(r"\bzadne\b"),
    re.compile(r"\bzadna\b"),
    re.compile(r"\bzadnego\b"),
    re.compile(r"\binna\b"),
    re.compile(r"\binny\b"),
    re.compile(r"\binne\b"),
)

_TIME_RE = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)\b")

_TIME_BUCKETS: tuple[tuple[tuple[str, ...], tuple[tuple[int, int], ...]], ...] = (
    (
        ("morning", "rano", "ranny", "ranna", "poranny", "poranna"),
        ((4, 11),),
    ),
    (
        ("afternoon", "popoludnie", "popoludniowy", "popoludniowa", "po poludniu"),
        ((12, 16),),
    ),
    (
        ("evening", "wieczor", "wieczorny", "wieczorna", "wieczorem"),
        ((17, 21),),
    ),
    (
        ("night", "noc", "nocny", "nocna", "w nocy"),
        ((22, 23), (0, 3)),
    ),
)

_ORDINAL_MAP: dict[str, int] = {
    "1": 1,
    "1st": 1,
    "first": 1,
    "pierwszy": 1,
    "pierwsza": 1,
    "pierwsze": 1,
    "2": 2,
    "2nd": 2,
    "second": 2,
    "drugi": 2,
    "druga": 2,
    "drugie": 2,
    "3": 3,
    "3rd": 3,
    "third": 3,
    "trzeci": 3,
    "trzecia": 3,
    "trzecie": 3,
    "4": 4,
    "4th": 4,
    "fourth": 4,
    "czwarty": 4,
    "czwarta": 4,
    "czwarte": 4,
    "5": 5,
    "5th": 5,
    "fifth": 5,
    "piaty": 5,
    "piata": 5,
    "piate": 5,
}
_LAST_WORDS = frozenset({"last", "ostatni", "ostatnia", "ostatnie"})

_PARAM_TEXT_KEYS = ("summary", "exercise", "movement", "grade", "label")
_STOP_WORDS = frozenset(
    {
        "the",
        "a",
        "an",
        "in",
        "my",
        "one",
        "option",
        "session",
        "this",
        "that",
        "it",
        "please",
        "pls",
        "pick",
        "choose",
        "take",
        "log",
        "copy",
        "ten",
        "ta",
        "to",
        "opcja",
        "sesja",
        "prosze",
    }
)
_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE
)
_EXPLICIT_EXERCISE_RE = re.compile(
    r"\b\d+(?:[.,]\d+)?\s*(?:kg|lbs?|lb|km|mi|min|mins|hr|hrs|hours?|h|watts?)\b"
    r"|\b\d+(?:[.,]\d+)?w\b"
    r"|\b\d+\s*[x\u00d7]\s*\d+\b"
    r"|\b\d+\s*(?:sets?|reps?|resps?|series|seri[aei]|powtorzen|powt)\b"
    r"|\b(?:[4-9][abc]\+?|[vV]\d{1,2}|5\.\d{1,2}[a-d])\b"
)
_EXPLICIT_WATTS_RE = re.compile(r"\b\d+(?:[.,]\d+)?\s*W\b")
_CONVERSATIONAL_LEAD_RE = re.compile(
    r"^(?:wanted|want|asking|ask|checking|check|wondering|wonder|trying|try|noting|note|"
    r"a\s+question|one\s+question|say|saying|curious|chcialem|chcialabym|chce|zapytac|pytanie)\b",
    re.IGNORECASE,
)

_EXCLUDE_RE = re.compile(
    r"^\s*(?:without|drop|remove|skip|exclude|except|minus|bez|pomin|usun|odrzuc)\b\s*(.+?)\s*$",
    re.IGNORECASE,
)
_KEEP_ONLY_WRAPPED_RE = re.compile(
    r"^\s*(?:log|keep|zaloguj)\s+(.+?)\s+(?:only|tylko)\s*[.!]?\s*$",
    re.IGNORECASE,
)
_KEEP_ONLY_LEAD_RE = re.compile(
    r"^\s*(?:zaloguj\s+tylko|only|just|tylko)\b\s*(.+?)\s*[.!]?\s*$",
    re.IGNORECASE,
)
_ITEM_SPLIT_RE = re.compile(r"\s*(?:,|;|&|\+|\band\b|\bi\b|\boraz\b)\s*", re.IGNORECASE)
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")


@dataclass(frozen=True, slots=True)
class ChoiceMatched:
    option_id: str


@dataclass(frozen=True, slots=True)
class ChoiceAmbiguous:
    pass


@dataclass(frozen=True, slots=True)
class ChoiceNoMatch:
    pass


type ChoiceMatch = ChoiceMatched | ChoiceAmbiguous | ChoiceNoMatch


@dataclass(frozen=True, slots=True)
class DraftFilterCommand:
    mode: Literal["keep_only", "exclude"]
    items: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class DraftFilterResolved:
    excluded_indices: frozenset[int]


@dataclass(frozen=True, slots=True)
class DraftFilterUnmatched:
    query: str


@dataclass(frozen=True, slots=True)
class DraftFilterAmbiguous:
    query: str


@dataclass(frozen=True, slots=True)
class DraftFilterAllExcluded:
    pass


type DraftFilterResult = (
    DraftFilterResolved | DraftFilterUnmatched | DraftFilterAmbiguous | DraftFilterAllExcluded
)


def _fold(text: str) -> str:
    return text.casefold().translate(_PL_ASCII).strip()


def _normalize(text: str) -> str:
    return _NON_ALNUM_RE.sub(" ", _fold(text)).strip()


def is_card_rejection(text: str) -> bool:
    """Whether `text` explicitly rejects the currently offered card options (EN/PL)."""
    folded = _fold(text)
    return any(pattern.search(folded) for pattern in _REJECTION_PATTERNS)


def match_single_choice(text: str, clarification: Clarification) -> ChoiceMatch:
    """Match typed text uniquely against an open `mode == "single"` clarification's options."""
    if clarification.mode != "single":
        return ChoiceNoMatch()
    folded = _fold(text)
    if not folded:
        return ChoiceNoMatch()

    by_id = [opt.id for opt in clarification.options if _fold(opt.id) == folded]
    if by_id:
        return _unique(by_id)

    time_match = _match_time(folded, clarification)
    if time_match is not None:
        return time_match

    ordinal_match = _match_ordinal(folded, clarification)
    if ordinal_match is not None:
        return ordinal_match

    return _match_param_tokens(folded, clarification)


def _unique(option_ids: Sequence[str]) -> ChoiceMatch:
    if len(option_ids) == 1:
        return ChoiceMatched(option_ids[0])
    if len(option_ids) > 1:
        return ChoiceAmbiguous()
    return ChoiceNoMatch()


def _hour_of(option_time: str | None) -> int | None:
    if not option_time:
        return None
    found = _TIME_RE.search(option_time)
    return int(found.group(1)) if found is not None else None


def _in_ranges(hour: int, ranges: tuple[tuple[int, int], ...]) -> bool:
    return any(start <= hour <= end for start, end in ranges)


def has_explicit_exercise_spec(text: str) -> bool:
    """Whether `text` contains explicit sets, reps, loads, durations, power, or grades."""
    return (
        _EXPLICIT_EXERCISE_RE.search(_fold(text)) is not None
        or _EXPLICIT_WATTS_RE.search(text) is not None
    )


def _query_tokens(folded: str, *, extra_skip: frozenset[str] = frozenset()) -> list[str]:
    return [
        tok
        for tok in _NON_ALNUM_RE.sub(" ", folded).split()
        if tok not in _STOP_WORDS and tok not in extra_skip
    ]


def _match_time(folded: str, clarification: Clarification) -> ChoiceMatch | None:
    explicit = _TIME_RE.search(folded)
    if explicit is not None:
        hh_mm = f"{int(explicit.group(1)):02d}:{explicit.group(2)}"
        hits = [opt.id for opt in clarification.options if opt.params.get("time") == hh_mm]
        return _unique(hits)

    for cues, ranges in _TIME_BUCKETS:
        if any(re.search(rf"\b{re.escape(cue)}\b", folded) for cue in cues):
            hits = [
                opt.id
                for opt in clarification.options
                if (hour := _hour_of(opt.params.get("time"))) is not None
                and _in_ranges(hour, ranges)
            ]
            if len(hits) == 1:
                return ChoiceMatched(hits[0])
            if len(hits) > 1:
                cue_tokens = frozenset(word for cue in cues for word in cue.split())
                narrowed = _match_param_tokens(
                    folded,
                    clarification,
                    allowed_ids=frozenset(hits),
                    extra_skip=cue_tokens,
                )
                return narrowed if isinstance(narrowed, ChoiceMatched) else ChoiceAmbiguous()
            return ChoiceNoMatch()
    return None


def _match_ordinal(folded: str, clarification: Clarification) -> ChoiceMatch | None:
    tokens = [tok for tok in _NON_ALNUM_RE.sub(" ", folded).split() if tok not in _STOP_WORDS]
    if len(tokens) != 1:
        return None
    token = tokens[0]
    count = len(clarification.options)
    if token in _LAST_WORDS:
        return ChoiceMatched(clarification.options[-1].id)
    index = _ORDINAL_MAP.get(token)
    if index is not None and 1 <= index <= count:
        return ChoiceMatched(clarification.options[index - 1].id)
    return None


def _option_candidate_texts(option_id: str, params: dict[str, str]) -> list[str]:
    texts = [params[key] for key in _PARAM_TEXT_KEYS if key in params and params[key].strip()]
    if not _UUID_RE.match(option_id):
        texts.append(option_id)
    return texts


def _match_param_tokens(
    folded: str,
    clarification: Clarification,
    *,
    allowed_ids: frozenset[str] | None = None,
    extra_skip: frozenset[str] = frozenset(),
) -> ChoiceMatch:
    query_tokens = _query_tokens(folded, extra_skip=extra_skip)
    if not query_tokens:
        return ChoiceNoMatch()
    q_norm = " ".join(query_tokens)
    q_set = frozenset(query_tokens)
    exact_hits: list[str] = []
    token_hits: list[str] = []
    for option in clarification.options:
        if allowed_ids is not None and option.id not in allowed_ids:
            continue
        texts = [_normalize(t) for t in _option_candidate_texts(option.id, option.params)]
        texts = [t for t in texts if t]
        if any(t == q_norm for t in texts):
            exact_hits.append(option.id)
            continue
        # Token/word-boundary match (also splits comma-separated summaries cleanly).
        opt_tokens = frozenset(tok for t in texts for tok in t.split())
        if opt_tokens and q_set <= opt_tokens:
            token_hits.append(option.id)
    if exact_hits:
        return _unique(exact_hits)
    return _unique(token_hits)


def _split_items(raw: str) -> tuple[str, ...]:
    cleaned = raw.strip().rstrip(".!")
    parts = [part.strip(" .,!") for part in _ITEM_SPLIT_RE.split(cleaned)]
    return tuple(part for part in parts if part)


def parse_draft_filter(text: str) -> DraftFilterCommand | None:
    """Parse an EN/PL `keep_only` or `exclude` filter command for a pending draft."""
    folded = _fold(text)
    if not folded or "?" in text or has_explicit_exercise_spec(text):
        return None

    exclude = _EXCLUDE_RE.match(folded)
    if exclude is not None:
        items = _split_items(exclude.group(1))
        return DraftFilterCommand(mode="exclude", items=items) if items else None

    wrapped = _KEEP_ONLY_WRAPPED_RE.match(folded)
    if wrapped is not None:
        items = _split_items(wrapped.group(1))
        return DraftFilterCommand(mode="keep_only", items=items) if items else None

    lead = _KEEP_ONLY_LEAD_RE.match(folded)
    if lead is not None:
        rest = lead.group(1).strip()
        if _CONVERSATIONAL_LEAD_RE.match(rest):
            return None
        items = _split_items(rest)
        return DraftFilterCommand(mode="keep_only", items=items) if items else None

    return None


def _match_activity(
    query: str, normalized_candidates: Sequence[tuple[str, ...]]
) -> int | Literal["none", "ambiguous"]:
    """Return unique activity index, `'none'`, or `'ambiguous'`."""
    q_tokens = _query_tokens(_fold(query))
    if not q_tokens:
        return "none"
    q_norm = " ".join(q_tokens)
    q_set = frozenset(q_tokens)
    exact = [i for i, names in enumerate(normalized_candidates) if q_norm in names]
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        return "ambiguous"

    partial = [
        i
        for i, names in enumerate(normalized_candidates)
        if any(q_set <= frozenset(name.split()) for name in names)
    ]
    if len(partial) == 1:
        return partial[0]
    return "ambiguous" if len(partial) > 1 else "none"


def match_draft_activities(
    command: DraftFilterCommand, activity_names: Sequence[tuple[str, ...]]
) -> DraftFilterResult:
    """Match a parsed filter command against the sport plugin's activity candidate names."""
    normalized_candidates = [
        tuple(_normalize(name) for name in names if name.strip()) for names in activity_names
    ]
    matched: set[int] = set()
    for item in command.items:
        hit = _match_activity(item, normalized_candidates)
        if hit == "none":
            return DraftFilterUnmatched(query=item)
        if hit == "ambiguous":
            return DraftFilterAmbiguous(query=item)
        matched.add(hit)

    if command.mode == "exclude":
        excluded = frozenset(matched)
    else:
        excluded = frozenset(range(len(activity_names))) - frozenset(matched)

    if len(excluded) >= len(activity_names):
        return DraftFilterAllExcluded()
    return DraftFilterResolved(excluded_indices=excluded)
