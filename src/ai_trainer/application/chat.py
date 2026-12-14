import unicodedata
from collections.abc import Sequence
from uuid import UUID
from zoneinfo import ZoneInfo

from ai_trainer.application.ports.chat import ChatRepositoryPort, ConversationRepositoryPort
from ai_trainer.application.ports.clock import ClockPort
from ai_trainer.domain.chat import ChatMessage, ChatRole, Conversation, conversation_title

MAX_MESSAGE_LENGTH = 4000
HISTORY_LIMIT = 50
CONVERSATION_LIST_LIMIT = 100
PHOTO_MESSAGE_LABEL = "Photo of a machine"


class EmptyMessageError(Exception):
    """Raised when a message has no text once surrounding whitespace is removed."""


class MessageTooLongError(Exception):
    """Raised when a message is longer than `MAX_MESSAGE_LENGTH` characters."""


class ConversationNotFoundError(Exception):
    """Raised for a conversation that doesn't exist or isn't the user's (ADR-0021)."""


def _has_visible_text(text: str) -> bool:
    """Whether any character is neither a separator nor a control or format character, so a
    message of zero-width spaces counts as empty."""
    return any(unicodedata.category(char)[0] not in "ZC" for char in text)


async def open_conversation(
    user_id: UUID, conversation_id: UUID, *, conversations: ConversationRepositoryPort
) -> Conversation:
    """The athlete's own conversation; another user's or an unknown one is not found (ADR-0021)."""
    conversation = await conversations.get(user_id, conversation_id)
    if conversation is None:
        raise ConversationNotFoundError
    return conversation


async def latest_conversation(
    user_id: UUID,
    *,
    conversations: ConversationRepositoryPort,
    clock: ClockPort,
    timezone: str,
) -> Conversation | None:
    """The conversation `/` opens: the one the athlete was last active in, but only when that
    activity falls on today's date in their `timezone`, today read from the `Clock` port. An
    earlier day, or no conversation yet, is `None` and `/` shows an empty chat (ADR-0021,
    ADR-0014)."""
    recent = await conversations.list_recent(user_id, 1)
    if not recent:
        return None
    zone = ZoneInfo(timezone)
    if recent[0].last_message_at.astimezone(zone).date() != clock.now().astimezone(zone).date():
        return None
    return recent[0]


async def list_conversations(
    user_id: UUID, *, conversations: ConversationRepositoryPort
) -> Sequence[Conversation]:
    """The athlete's conversations inside the retention window, latest activity first, for the
    conversation list (B25, F17). The window bounds it; the cap only guards the page."""
    return await conversations.list_recent(user_id, CONVERSATION_LIST_LIMIT)


async def send_message(
    user_id: UUID,
    conversation_id: UUID | None,
    text: str,
    *,
    clock: ClockPort,
    chat: ChatRepositoryPort,
    conversations: ConversationRepositoryPort,
) -> ChatMessage:
    """Stores the athlete's message in their conversation `conversation_id` and moves its last
    activity forward (PRD-0004 F1, B24). With no conversation, the message starts one, titled
    from it (ADR-0021). Browsers submit line breaks as CRLF, so they are stored as LF; the limit
    counts the trimmed text, and a rejected message stores nothing."""
    trimmed = text.replace("\r\n", "\n").strip()
    if not _has_visible_text(trimmed):
        raise EmptyMessageError
    if len(trimmed) > MAX_MESSAGE_LENGTH:
        raise MessageTooLongError
    now = clock.now()
    if conversation_id is None:
        conversation = await conversations.create(user_id, conversation_title(trimmed), now)
    else:
        conversation = await open_conversation(
            user_id, conversation_id, conversations=conversations
        )
    message = await chat.add(user_id, conversation.id, ChatRole.USER, trimmed, now)
    await conversations.touch(user_id, conversation.id, now)
    return message


def normalize_photo_text(text: str | None) -> str | None:
    """Trimmed user text accompanying a machine photo, or `None` when no visible text exists."""
    if text is None:
        return None
    trimmed = text.replace("\r\n", "\n").strip()
    return trimmed if _has_visible_text(trimmed) else None


def format_photo_message(text: str | None) -> str:
    """The saved text of a photo turn: trimmed text above `PHOTO_MESSAGE_LABEL`, or
    `PHOTO_MESSAGE_LABEL` alone (ADR-0037)."""
    trimmed = normalize_photo_text(text)
    return PHOTO_MESSAGE_LABEL if trimmed is None else f"{trimmed}\n{PHOTO_MESSAGE_LABEL}"


def photo_message_parts(text: str) -> tuple[bool, str]:
    """`(True, caption)` for a machine photo message (`caption` empty when no text accompanied
    it), else `(False, text)`."""
    if text == PHOTO_MESSAGE_LABEL:
        return True, ""
    suffix = f"\n{PHOTO_MESSAGE_LABEL}"
    if text.endswith(suffix):
        return True, text[: -len(suffix)]
    return False, text


def is_photo_message(text: str) -> bool:
    """Whether `text` is a saved machine photo message (label alone or text + label)."""
    return photo_message_parts(text)[0]


async def send_photo_message(
    user_id: UUID,
    conversation_id: UUID | None,
    text: str | None,
    *,
    clock: ClockPort,
    chat: ChatRepositoryPort,
    conversations: ConversationRepositoryPort,
) -> ChatMessage:
    """Stores a photo turn's text-only user message (`PHOTO_MESSAGE_LABEL` plus optional text,
    never bytes) and updates `last_message_at` (ADR-0037, ADR-0021). Starts a conversation when
    `conversation_id` is `None`."""
    trimmed = normalize_photo_text(text)
    if trimmed is not None and len(trimmed) > MAX_MESSAGE_LENGTH:
        raise MessageTooLongError
    now = clock.now()
    saved_text = format_photo_message(trimmed)
    if conversation_id is None:
        conversation = await conversations.create(user_id, conversation_title(saved_text), now)
    else:
        conversation = await open_conversation(
            user_id, conversation_id, conversations=conversations
        )
    message = await chat.add(user_id, conversation.id, ChatRole.USER, saved_text, now)
    await conversations.touch(user_id, conversation.id, now)
    return message


async def list_history(
    user_id: UUID, conversation_id: UUID, *, repository: ChatRepositoryPort
) -> Sequence[ChatMessage]:
    """The conversation's latest `HISTORY_LIMIT` messages, oldest first (PRD-0004 B13)."""
    return await repository.list_recent(user_id, conversation_id, HISTORY_LIMIT)
