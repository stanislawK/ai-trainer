"""Unit tests for the self-chat export use case (ADR-0038, #805)."""

import threading
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

import pytest

from ai_trainer.application import field_export
from ai_trainer.application.chat import format_photo_message
from ai_trainer.application.field_export import FieldExport
from ai_trainer.domain.chat import ChatRole
from ai_trainer.domain.field_export import (
    FIELD_MAX_CONVERSATIONS,
    FIELD_MAX_TURNS,
    StoredTurn,
)
from ai_trainer.domain.users import NewUser, User, UserStatus

NOW = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)
SINCE = date(2026, 12, 20)
RETENTION_DAYS = 14


class FakeClock:
    def now(self) -> datetime:
        return NOW


class FakeUsers:
    def __init__(self, user: User | None) -> None:
        self._user = user

    async def get(self, user_id: UUID) -> User | None:
        return self._user if self._user is not None and self._user.id == user_id else None

    async def get_by_sub(self, sub: str) -> User | None:
        raise NotImplementedError

    async def create(self, new_user: NewUser) -> User:
        raise NotImplementedError

    async def list_all(self) -> Sequence[User]:
        raise NotImplementedError

    async def delete(self, user_id: UUID) -> None:
        raise NotImplementedError


class FakeChats:
    """Applies the port's limits to rows already in its order."""

    def __init__(self, rows: Sequence[StoredTurn] = ()) -> None:
        self._rows = rows
        self.reads: list[tuple[UUID, datetime]] = []

    async def list_turns(
        self, user_id: UUID, *, active_since: datetime, conversation_limit: int, turn_limit: int
    ) -> Sequence[StoredTurn]:
        self.reads.append((user_id, active_since))
        kept = list(dict.fromkeys(row.conversation_id for row in self._rows))[:conversation_limit]
        return [row for row in self._rows if row.conversation_id in kept][:turn_limit]


def _user(name: str | None = "Ada Testowa") -> User:
    return User(
        id=uuid4(),
        sub="field",
        email="field@example.com",
        name=name,
        locale="en",
        status=UserStatus.ACTIVE,
        created_at=NOW,
    )


def _conversation(
    turns: int, *, texts: Sequence[tuple[ChatRole, str]] | None = None
) -> list[StoredTurn]:
    """A conversation's rows, newest first, texts `turn 0` (the oldest) and up."""
    conversation_id = uuid4()
    written = texts or [(ChatRole.USER, f"turn {n}") for n in range(turns)]
    rows = [
        StoredTurn(
            conversation_id=conversation_id,
            started_at=NOW - timedelta(days=1),
            last_message_at=NOW,
            role=role,
            text=text,
            sports=("gym",) if role is ChatRole.ASSISTANT else (),
            template_id="gym.answer" if role is ChatRole.ASSISTANT else None,
            template_version=3 if role is ChatRole.ASSISTANT else None,
            created_at=NOW - timedelta(days=1) + timedelta(seconds=n),
        )
        for n, (role, text) in enumerate(written)
    ]
    return rows[::-1]


def _export(
    chats: FakeChats, user: User, *, allowed: bool = True, exists: bool = True
) -> FieldExport:
    return FieldExport(
        chats=chats,
        users=FakeUsers(user if exists else None),
        clock=FakeClock(),
        retention_days=RETENTION_DAYS,
        allowed_user_ids=[user.id] if allowed else [uuid4()],
    )


async def test_not_allow_listed_never_reads_chats() -> None:
    """AC2."""
    user, chats = _user(), FakeChats(_conversation(2))

    result = await _export(chats, user, allowed=False).chats(user.id, since=SINCE)

    assert (result.conversations, result.truncated) == ((), False)
    assert chats.reads == []


async def test_an_owner_deleted_meanwhile_exports_nothing() -> None:
    """Without the user row the name can't be scrubbed."""
    user, chats = _user(), FakeChats(_conversation(2))

    result = await _export(chats, user, exists=False).chats(user.id, since=SINCE)

    assert result.conversations == ()
    assert chats.reads == []


@pytest.mark.parametrize(
    ("since", "active_since"),
    [
        (SINCE, datetime(2026, 12, 20, tzinfo=UTC)),
        (date(2026, 11, 1), NOW - timedelta(days=RETENTION_DAYS)),
        (date.min, NOW - timedelta(days=RETENTION_DAYS)),
    ],
    ids=["utc-midnight", "retention", "first-date"],
)
async def test_the_window_starts_at_utc_midnight_and_never_before_retention(
    since: date, active_since: datetime
) -> None:
    user, chats = _user(), FakeChats()

    await _export(chats, user).chats(user.id, since=since)

    assert chats.reads == [(user.id, active_since)]


async def test_turns_come_oldest_first_scrubbed_with_their_template() -> None:
    user = _user()
    rows = _conversation(
        2,
        texts=[
            (ChatRole.USER, "Ada here, ada@example.com"),
            (ChatRole.ASSISTANT, "Nice work, ADA! Call 600 000 123."),
        ],
    )

    result = await _export(FakeChats(rows), user).chats(user.id, since=SINCE)

    (conversation,) = result.conversations
    assert conversation.id == rows[0].conversation_id
    assert (conversation.started_at, conversation.last_message_at) == (
        NOW - timedelta(days=1),
        NOW,
    )
    asked, answered = conversation.turns
    assert (asked.role, asked.text) == (ChatRole.USER, "[name] here, [email]")
    assert (asked.sports, asked.template_id, asked.template_version) == ((), None, None)
    assert (answered.role, answered.text) == (
        ChatRole.ASSISTANT,
        "Nice work, [name]! Call [phone].",
    )
    assert (answered.sports, answered.template_id, answered.template_version) == (
        ("gym",),
        "gym.answer",
        3,
    )
    assert asked.created_at < answered.created_at


async def test_a_photo_turn_is_its_label_only() -> None:
    """The caption is dropped, and a name that is a word of the label doesn't change it."""
    user = _user(name="Photo Machine")
    rows = _conversation(
        3,
        texts=[
            (ChatRole.USER, format_photo_message("what is this at my gym?")),
            (ChatRole.USER, format_photo_message(None)),
            (ChatRole.ASSISTANT, "A leg press.\nPhoto of a machine"),
        ],
    )

    result = await _export(FakeChats(rows), user).chats(user.id, since=SINCE)

    assert [turn.text for turn in result.conversations[0].turns] == [
        "Photo of a machine",
        "Photo of a machine",
        "A leg press.\n[name] of a [name]",
    ]


@pytest.mark.parametrize(("extra", "truncated"), [(0, False), (1, True)], ids=["at", "over"])
async def test_the_conversation_cap_keeps_the_newest(extra: int, truncated: bool) -> None:
    user = _user()
    conversations = [_conversation(1) for _ in range(FIELD_MAX_CONVERSATIONS + extra)]
    rows = [row for conversation in conversations for row in conversation]

    result = await _export(FakeChats(rows), user).chats(user.id, since=SINCE)

    assert [c.id for c in result.conversations] == [
        c[0].conversation_id for c in conversations[:FIELD_MAX_CONVERSATIONS]
    ]
    assert result.truncated is truncated


@pytest.mark.parametrize(
    ("second", "kept", "truncated"),
    [(400, 2, False), (401, 1, True), (900, 1, True)],
    ids=["fits", "one-over", "far-over"],
)
async def test_a_conversation_that_does_not_fit_whole_is_left_out(
    second: int, kept: int, truncated: bool
) -> None:
    user = _user()
    sizes = [FIELD_MAX_TURNS - 400, second]
    rows = [row for size in sizes for row in _conversation(size)]

    result = await _export(FakeChats(rows), user).chats(user.id, since=SINCE)

    assert [len(c.turns) for c in result.conversations] == sizes[:kept]
    assert result.truncated is truncated


async def test_a_newest_conversation_over_the_cap_keeps_its_latest_turns() -> None:
    user = _user()
    rows = [*_conversation(FIELD_MAX_TURNS + 5), *_conversation(1)]

    result = await _export(FakeChats(rows), user).chats(user.id, since=SINCE)

    (conversation,) = result.conversations
    assert len(conversation.turns) == FIELD_MAX_TURNS
    assert conversation.turns[0].text == "turn 5"
    assert conversation.turns[-1].text == f"turn {FIELD_MAX_TURNS + 4}"
    assert result.truncated is True


async def test_the_scrub_runs_off_the_event_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    """A full export takes seconds to scrub, and other requests must not wait for it."""
    threads: list[int] = []

    def scrub(text: str, *, name: str | None) -> str:
        threads.append(threading.get_ident())
        return text

    monkeypatch.setattr(field_export, "scrub_personal_data", scrub)
    user = _user()

    await _export(FakeChats(_conversation(2)), user).chats(user.id, since=SINCE)

    assert len(threads) == 2
    assert threading.get_ident() not in threads


def test_a_failed_check_never_quotes_the_text() -> None:
    row = _conversation(1)[0]

    with pytest.raises(ValueError, match="role") as error:
        StoredTurn.model_validate({**row.model_dump(), "role": "private words"})

    assert "private words" not in str(error.value)
