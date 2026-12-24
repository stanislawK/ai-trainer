"""What the self-chat export returns, its caps and its scrub (ADR-0038, #805)."""

import re
import unicodedata
from datetime import datetime
from functools import lru_cache
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from ai_trainer.domain.chat import ChatRole

FIELD_MAX_CONVERSATIONS = 50
FIELD_MAX_TURNS = 1000


class _ChatText(BaseModel):
    # A failed check must not quote the text it was given: its error can reach a log.
    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)


class StoredTurn(_ChatText):
    """One chat turn as stored, unscrubbed, with the conversation it belongs to."""

    conversation_id: UUID
    started_at: datetime
    last_message_at: datetime
    role: ChatRole
    text: str
    sports: tuple[str, ...]
    template_id: str | None
    template_version: int | None
    created_at: datetime


class ExportedTurn(_ChatText):
    """One turn with its text scrubbed; a photo turn's text is its label only."""

    role: ChatRole
    text: str
    sports: tuple[str, ...]
    template_id: str | None
    template_version: int | None
    created_at: datetime


class ExportedConversation(_ChatText):
    """One conversation, its turns oldest first."""

    id: UUID
    started_at: datetime
    last_message_at: datetime
    turns: tuple[ExportedTurn, ...]


class ChatExport(_ChatText):
    """The owner's conversations, latest activity first; `truncated` when a cap left some out."""

    conversations: tuple[ExportedConversation, ...] = ()
    truncated: bool = False


# The lookbehind starts a match only where an address can start, so a long text with no `@` is
# read once. The last label starts with a letter, so "5x5@82.5kg" stays.
_EMAIL = re.compile(
    r"(?<![\w.!#$%&'*+/=?^`{|}~-])[\w.!#$%&'*+/=?^`{|}~-]+@[\w-]+(?:\.[\w-]+)*\.[^\W\d_][\w-]+"
)
# A hyphen, or a dash a keyboard or a contact card puts in its place.
_DASHES = r"\-\u2010-\u2015\u2212"
# What may stand between two digits of one number: "600 000 123", "+44 (0)20 7946", "171/123".
_GAP = rf"[ \t\u00a0\u202f./(){_DASHES}]{{0,3}}"
_GROUP_GAP = rf"[ \t\u00a0\u202f./(){_DASHES}]{{1,3}}"
# "01.12.2026", or "01.12.26" when no further group follows it, as in "06.12.34.56.78".
_DATE = (
    rf"\d{{2}}([./{_DASHES}])\d{{2}}\1"
    rf"(?:(?:19|20)\d{{2}}(?!\d)|\d{{2}}(?![\d./{_DASHES}]))"
)
# Over-removal is the safe side: the set list "100 100 100" reads as a number and is replaced.
_PHONE = re.compile(
    rf"(?<!\d)(?:\+|00){_GAP}\d(?:{_GAP}\d){{7,14}}(?!\d)"  # international
    rf"|(?<!\d)(?<!\d[./{_DASHES}])(?!{_DATE})0(?:{_GAP}\d){{8,10}}(?!\d)"  # national, from 0
    r"|(?<!\d)\d{9,11}(?!\d)"
    rf"|(?<!\d)\d{{3}}{_GROUP_GAP}\d{{3}}{_GROUP_GAP}\d{{3}}(?!\d)"
    rf"|(?<!\d)\d{{2}}{_GROUP_GAP}\d{{3}}{_GROUP_GAP}\d{{2}}{_GROUP_GAP}\d{{2}}(?!\d)"
    # "600 00 01 23", from 6 to 9 only: "100 12 10 10" is a load and its reps.
    rf"|(?<!\d)[6-9]\d{{2}}(?:{_GROUP_GAP}\d{{2}}){{3}}(?!\d)"
)
# Letters whose stroke or ligature NFKD keeps.
_PLAIN_LETTERS = str.maketrans(
    {
        "ł": "l",
        "ø": "o",
        "đ": "d",
        "ð": "d",
        "ħ": "h",
        "\u0131": "i",
        "æ": "ae",
        "œ": "oe",
        "þ": "th",
    }
)
_MIN_NAME_LETTERS = 2
# Name particles that are also ordinary words: replaced inside the whole name, never alone.
_NAME_PARTICLES = frozenset(
    [
        "af",
        "al",
        "av",
        "bin",
        "da",
        "das",
        "de",
        "del",
        "della",
        "den",
        "der",
        "des",
        "di",
        "do",
        "dos",
        "du",
        "el",
        "la",
        "le",
        "ten",
        "ter",
        "van",
        "von",
        "zu",
    ]
)


def scrub_personal_data(text: str, *, name: str | None) -> str:
    """`text` with emails, phone numbers and the user's `name` replaced by `[email]`, `[phone]`
    and `[name]` (ADR-0038, #805). Best effort: an inflected name ("Janem") stays, and the
    owner reads every transcript before it is kept."""
    # Composed first, so a letter typed as a base and a mark is one letter to the patterns.
    composed = unicodedata.normalize("NFC", text)
    without_contacts = _PHONE.sub("[phone]", _EMAIL.sub("[email]", composed))
    pattern = _name_pattern(name or "")
    return without_contacts if pattern is None else _replace_name(without_contacts, pattern)


@lru_cache(maxsize=4096)
def _folded(char: str) -> str:
    """`char` without case or diacritics; it can be several letters (ß) or none (a mark)."""
    decomposed = unicodedata.normalize("NFKD", char.casefold())
    plain = "".join(c for c in decomposed if not unicodedata.combining(c))
    return plain.translate(_PLAIN_LETTERS)


def _name_pattern(name: str) -> re.Pattern[str] | None:
    """Matches the whole name or any part of it as whole words in folded text; `None` when the
    name has too few letters to tell it from an ordinary word."""
    parts = re.findall(r"[^\W_]+", "".join(map(_folded, name)))
    if sum(char.isalpha() for part in parts for char in part) < _MIN_NAME_LETTERS:
        return None
    long_parts = [
        part
        for position, part in enumerate(parts)
        if sum(map(str.isalpha, part)) >= _MIN_NAME_LETTERS
        # In first place it is a given name ("Al").
        and (position == 0 or part not in _NAME_PARTICLES)
    ]
    # The whole name first, then longer parts, so one name is one `[name]`.
    choices = [r"[\W_]+".join(parts), *sorted(long_parts, key=len, reverse=True)]
    return re.compile(rf"(?<![^\W_])(?:{'|'.join(choices)})(?![^\W_])")


def _replace_name(text: str, pattern: re.Pattern[str]) -> str:
    """Searches the folded text and cuts the original one, through each folded letter's index."""
    letters = [(folded, index) for index, char in enumerate(text) for folded in _folded(char)]
    kept: list[str] = []
    end = 0
    for match in pattern.finditer("".join(folded for folded, _ in letters)):
        kept += [text[end : letters[match.start()][1]], "[name]"]
        end = letters[match.end() - 1][1] + 1
    return "".join([*kept, text[end:]])
