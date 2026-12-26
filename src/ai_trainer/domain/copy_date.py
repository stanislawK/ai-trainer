"""European day-first and natural EN/PL past-date parser (PRD 0015 G15, ADR-0014, ticket #953)."""

import re
from datetime import date, timedelta

_PL_ASCII = str.maketrans("ąćęłńóśźż", "acelnoszz")

_RELATIVE_DAYS: dict[str, int] = {
    "yesterday": 1,
    "day before yesterday": 2,
    "wczoraj": 1,
    "przedwczoraj": 2,
}

_MONTHS: dict[str, int] = {
    # English full & abbreviated
    "january": 1,
    "jan": 1,
    "february": 2,
    "feb": 2,
    "march": 3,
    "mar": 3,
    "april": 4,
    "apr": 4,
    "may": 5,
    "june": 6,
    "jun": 6,
    "july": 7,
    "jul": 7,
    "august": 8,
    "aug": 8,
    "september": 9,
    "sep": 9,
    "sept": 9,
    "october": 10,
    "oct": 10,
    "november": 11,
    "nov": 11,
    "december": 12,
    "dec": 12,
    # Polish nominative, genitive, and abbreviations (diacritics already stripped)
    "styczen": 1,
    "stycznia": 1,
    "sty": 1,
    "luty": 2,
    "lutego": 2,
    "lut": 2,
    "marzec": 3,
    "marca": 3,
    "kwiecien": 4,
    "kwietnia": 4,
    "kwi": 4,
    "maj": 5,
    "maja": 5,
    "czerwiec": 6,
    "czerwca": 6,
    "cze": 6,
    "lipiec": 7,
    "lipca": 7,
    "lip": 7,
    "sierpien": 8,
    "sierpnia": 8,
    "sie": 8,
    "wrzesien": 9,
    "wrzesnia": 9,
    "wrz": 9,
    "pazdziernik": 10,
    "pazdziernika": 10,
    "paz": 10,
    "listopad": 11,
    "listopada": 11,
    "lis": 11,
    "grudzien": 12,
    "grudnia": 12,
    "gru": 12,
}

_ISO_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_DMY_RE = re.compile(r"^(\d{1,2})[./-](\d{1,2})(?:[./-](\d{2}|\d{4}))?$")
_DAY_MONTH_RE = re.compile(r"^(\d{1,2})(?:\.|st|nd|rd|th)?(?:\s+of)?\s+([a-z]+)(?:,?\s+(\d{4}))?$")
_MONTH_DAY_RE = re.compile(r"^([a-z]+)\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(\d{4}))?$")


def _safe_date(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _most_recent_past(day: int, month: int, today: date) -> date | None:
    """Most recent strictly past occurrence (`candidate < today`), rolling back across years
    (up to 8 years so Feb 29 always finds the latest past leap year)."""
    for year in range(today.year, today.year - 9, -1):
        candidate = _safe_date(year, month, day)
        if candidate is not None and candidate < today:
            return candidate
    return None


def _resolve(day: int, month: int, year_text: str | None, today: date) -> date | None:
    if year_text is None:
        return _most_recent_past(day, month, today)
    year = int(year_text)
    if len(year_text) == 2:
        year += 2000
    return _safe_date(year, month, day)


def parse_past_date(text: str, *, today: date) -> date | None:
    """Resolves a European day-first or natural EN/PL past-date expression against `today`
    (derived from `Clock.now()`, never wall clock). Partial dates without a year resolve to the
    most recent strictly past occurrence (`candidate < today`)."""
    cleaned = " ".join(text.strip().lower().rstrip(".,?!").split()).translate(_PL_ASCII)
    if not cleaned:
        return None
    if cleaned in _RELATIVE_DAYS:
        return today - timedelta(days=_RELATIVE_DAYS[cleaned])
    if match := _ISO_RE.match(cleaned):
        return _safe_date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    if match := _DMY_RE.match(cleaned):
        return _resolve(int(match.group(1)), int(match.group(2)), match.group(3), today)
    if match := _DAY_MONTH_RE.match(cleaned):
        month = _MONTHS.get(match.group(2))
        if month is not None:
            return _resolve(int(match.group(1)), month, match.group(3), today)
    if match := _MONTH_DAY_RE.match(cleaned):
        month = _MONTHS.get(match.group(1))
        if month is not None:
            return _resolve(int(match.group(2)), month, match.group(3), today)
    return None
