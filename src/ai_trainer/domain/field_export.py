"""What the self-chat export returns, its caps and its scrub (ADR-0038, #805, #806, #813)."""

import re
import unicodedata
from collections.abc import Mapping
from datetime import datetime
from functools import lru_cache
from uuid import UUID

from pydantic import BaseModel, ConfigDict, JsonValue

from ai_trainer.domain.chat import ChatRole
from ai_trainer.domain.conversation import IntentKind
from ai_trainer.domain.routing_decisions import RoutingDecision, SafetyResult, ToolName

FIELD_MAX_CONVERSATIONS = 50
FIELD_MAX_TURNS = 1000
FIELD_MAX_DRAFTS = 1000
FIELD_MAX_DECISIONS = 5000
# What a draft's document exports. `timezone` stays out: it hints at a location (ADR-0038).
_DRAFT_FIELDS = (
    "occurred_on",
    "date_source",
    "started_at",
    "duration_min",
    "rpe",
    "feeling",
    "notes",
    "payload",
)


class _ChatText(BaseModel):
    # A failed check must not quote the text it was given: its error can reach a log.
    model_config = ConfigDict(frozen=True, hide_input_in_errors=True)


class StoredTurn(_ChatText):
    """One chat turn as stored, unscrubbed, with the conversation it belongs to."""

    id: UUID
    conversation_id: UUID
    started_at: datetime
    last_message_at: datetime
    role: ChatRole
    text: str
    sports: tuple[str, ...]
    template_id: str | None
    template_version: int | None
    created_at: datetime


class StoredFieldDraft(_ChatText):
    """A draft as stored, unscrubbed, with the athlete's turn it was extracted from. `proposed`
    is `None` for a draft made before the proposal was kept and for an imported ride, `confirmed`
    for one with no saved session: pending, discarded, undone, or its session deleted."""

    message_id: UUID
    proposed: dict[str, JsonValue] | None
    confirmed: dict[str, JsonValue] | None
    edited: bool
    discarded: bool


class StoredDecision(_ChatText):
    """One stored routing decision, with the athlete's turn it was made for (ADR-0039)."""

    message_id: UUID
    decision: RoutingDecision


class ExportedIntent(_ChatText):
    """`sport` is `None` when the router gave none, or when the athlete was asked to pick."""

    kind: IntentKind
    sport: str | None


class ExportedDraft(_ChatText):
    """What the app proposed and what the athlete confirmed, both scrubbed."""

    proposed_payload: dict[str, JsonValue] | None
    confirmed_payload: dict[str, JsonValue] | None
    edited: bool
    discarded: bool


class ExportedTurn(_ChatText):
    """One turn with its text scrubbed; a photo turn's text is its label only. `drafts` are those
    extracted from it, oldest first: a message can log two sports.

    A reply's `intents`, `safety_result` and `tool_names` are what the app decided in its last
    attempt at the athlete's message it answers; all are `None` when nothing is stored for it. An
    empty tuple is a stored decision whose step gave nothing (#813)."""

    role: ChatRole
    text: str
    sports: tuple[str, ...]
    template_id: str | None
    template_version: int | None
    created_at: datetime
    drafts: tuple[ExportedDraft, ...] = ()
    intents: tuple[ExportedIntent, ...] | None = None
    safety_result: SafetyResult | None = None
    tool_names: tuple[ToolName, ...] | None = None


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


# A whole string of these is kept: the phone pattern can match the digits inside one.
_UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.IGNORECASE)
_ISO_DATE_TIME = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
    r"(?:T[0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]{1,6})?)?(?:Z|[+-][0-9]{2}:[0-9]{2})?)?"
)


def scrub_json(value: JsonValue, *, name: str | None) -> JsonValue:
    """`value` with every string in it scrubbed, at any depth, except one that is wholly a UUID
    or an ISO date or time (#806). Keys are schema names and stay."""
    if isinstance(value, str):
        if _UUID.fullmatch(value) or _ISO_DATE_TIME.fullmatch(value):
            return value
        return scrub_personal_data(value, name=name)
    if isinstance(value, list):
        return [scrub_json(item, name=name) for item in value]
    if isinstance(value, dict):
        return {key: scrub_json(item, name=name) for key, item in value.items()}
    return value


def scrub_draft(
    document: Mapping[str, JsonValue] | None, *, name: str | None
) -> dict[str, JsonValue] | None:
    """A stored draft's document as the export returns it: its allowed fields, scrubbed."""
    if document is None:
        return None
    return {
        field: scrub_json(document[field], name=name)
        for field in _DRAFT_FIELDS
        if field in document
    }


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
