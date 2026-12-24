"""Unit tests for the self-chat export use case (ADR-0038, #805, #806, #813)."""

import threading
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from pydantic import JsonValue

from ai_trainer.application import field_export
from ai_trainer.application.chat import format_photo_message
from ai_trainer.application.field_export import FieldExport
from ai_trainer.domain.chat import ChatRole
from ai_trainer.domain.field_export import (
    FIELD_MAX_CONVERSATIONS,
    FIELD_MAX_DECISIONS,
    FIELD_MAX_DRAFTS,
    FIELD_MAX_TURNS,
    ExportedIntent,
    ExportedTurn,
    StoredDecision,
    StoredFieldDraft,
    StoredTurn,
    scrub_json,
)
from ai_trainer.domain.routing_decisions import RoutingDecision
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

    def __init__(
        self, rows: Sequence[StoredTurn] = (), drafts: Sequence[StoredFieldDraft] = ()
    ) -> None:
        self._rows = rows
        self._drafts = drafts
        self.reads: list[tuple[UUID, datetime]] = []
        self.draft_reads: list[tuple[UUID, list[UUID]]] = []

    async def list_turns(
        self, user_id: UUID, *, active_since: datetime, conversation_limit: int, turn_limit: int
    ) -> Sequence[StoredTurn]:
        self.reads.append((user_id, active_since))
        kept = list(dict.fromkeys(row.conversation_id for row in self._rows))[:conversation_limit]
        return [row for row in self._rows if row.conversation_id in kept][:turn_limit]

    async def list_drafts(
        self, user_id: UUID, message_ids: Sequence[UUID], *, limit: int
    ) -> Sequence[StoredFieldDraft]:
        self.draft_reads.append((user_id, list(message_ids)))
        return [draft for draft in self._drafts if draft.message_id in message_ids][:limit]


class FakeDecisions:
    """Holds each message's steps in the order they were stored, and reads them in the port's."""

    def __init__(self, *stored: tuple[UUID, Sequence[RoutingDecision]]) -> None:
        self._stored = stored
        self.reads: list[tuple[UUID, list[UUID], datetime]] = []

    async def sync_accounts(self, user_ids: Sequence[UUID]) -> None:
        raise NotImplementedError

    async def append(
        self,
        user_id: UUID,
        conversation_id: UUID,
        message_id: UUID,
        decisions: Sequence[RoutingDecision],
    ) -> None:
        raise NotImplementedError

    async def list_for_messages(
        self, user_id: UUID, message_ids: Sequence[UUID], *, active_since: datetime, limit: int
    ) -> Sequence[StoredDecision]:
        self.reads.append((user_id, list(message_ids), active_since))
        return [
            StoredDecision(message_id=message_id, decision=step)
            for message_id, steps in self._stored
            for step in reversed(steps)
            if message_id in message_ids
        ][:limit]


def _step(stage: str, stage_outcome: str = "completed", **values: str) -> RoutingDecision:
    return RoutingDecision.model_validate(
        {"stage": stage, "stage_outcome": stage_outcome, **values}
    )


CHITCHAT = _step("router", intent_kind="chitchat")
QUESTION = _step("router", intent_kind="ask_training_question")
NO_PAIN = _step("safety", safety_result="no_pain")
PAIN = _step("safety", safety_result="pain")
NO_TOOL = _step("tool", "skipped")
SEARCH = _step("tool", tool_name="search_knowledge", tool_outcome="success")


def _decided(turn: ExportedTurn) -> tuple[object, object, object]:
    kinds = None if turn.intents is None else [intent.kind for intent in turn.intents]
    return kinds, turn.safety_result, turn.tool_names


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
            id=uuid4(),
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


def _draft(message_id: UUID, *, notes: str | None = None) -> StoredFieldDraft:
    document: dict[str, JsonValue] = {
        "occurred_on": "2026-12-23",
        "timezone": "Europe/Warsaw",
        "notes": notes,
        "payload": {"sport": "climbing"},
    }
    return StoredFieldDraft(
        message_id=message_id,
        proposed=document,
        confirmed=None,
        edited=False,
        discarded=False,
    )


def _export(
    chats: FakeChats,
    user: User,
    *,
    allowed: bool = True,
    exists: bool = True,
    decisions: FakeDecisions | None = None,
    decided: bool = True,
) -> FieldExport:
    return FieldExport(
        chats=chats,
        decisions=decisions or FakeDecisions(),
        users=FakeUsers(user if exists else None),
        clock=FakeClock(),
        retention_days=RETENTION_DAYS,
        allowed_user_ids=[user.id] if allowed else [uuid4()],
        decision_user_ids=[user.id] if decided else [uuid4()],
    )


async def test_not_allow_listed_never_reads_chats() -> None:
    """AC2."""
    user, chats = _user(), FakeChats(_conversation(2))

    result = await _export(chats, user, allowed=False).chats(user.id, since=SINCE)

    assert (result.conversations, result.truncated) == ((), False)
    assert (chats.reads, chats.draft_reads) == ([], [])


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


async def test_drafts_join_their_own_turn_scrubbed_in_the_order_they_were_made() -> None:
    user = _user()
    rows = _conversation(3)
    newest, middle, oldest = rows
    drafts = [_draft(oldest.id, notes="second, ada@example.com"), _draft(oldest.id, notes="first")]
    chats = FakeChats(rows, [_draft(newest.id, notes="Ada"), *drafts])

    result = await _export(chats, user).chats(user.id, since=SINCE)

    notes = [
        [draft.proposed_payload and draft.proposed_payload["notes"] for draft in turn.drafts]
        for turn in result.conversations[0].turns
    ]
    assert notes == [["first", "second, [email]"], [], ["[name]"]]
    assert result.truncated is False
    assert chats.draft_reads == [(user.id, [newest.id, middle.id, oldest.id])]


@pytest.mark.parametrize(("extra", "truncated"), [(0, False), (1, True)], ids=["at", "over"])
async def test_the_draft_cap_keeps_the_newest_and_says_so(extra: int, truncated: bool) -> None:
    user = _user()
    (row,) = _conversation(1)
    drafts = [_draft(row.id, notes=f"draft {n}") for n in range(FIELD_MAX_DRAFTS + extra)]

    result = await _export(FakeChats([row], drafts), user).chats(user.id, since=SINCE)

    exported = result.conversations[0].turns[0].drafts
    assert len(exported) == FIELD_MAX_DRAFTS
    assert exported[-1].proposed_payload is not None
    assert exported[-1].proposed_payload["notes"] == "draft 0"
    assert result.truncated is truncated


async def test_drafts_are_read_only_for_the_turns_that_are_exported() -> None:
    """A conversation the turn cap leaves out takes no place under the draft cap."""
    user = _user()
    kept, dropped = _conversation(FIELD_MAX_TURNS), _conversation(1)
    chats = FakeChats([*kept, *dropped])

    result = await _export(chats, user).chats(user.id, since=SINCE)

    assert result.truncated is True
    assert chats.draft_reads == [(user.id, [row.id for row in kept])]


EXCHANGE = [(ChatRole.USER, "hi"), (ChatRole.ASSISTANT, "Hello.")]


async def test_decisions_need_current_membership_of_the_routing_allow_list() -> None:
    """ADR-0039 invariant 2: the table is not read for anyone else."""
    user = _user()
    answered, asked = _conversation(2, texts=EXCHANGE)
    rows = [answered, asked]
    decisions = FakeDecisions((asked.id, [CHITCHAT, NO_PAIN, NO_TOOL]))

    unlisted = await _export(FakeChats(rows), user, decisions=decisions, decided=False).chats(
        user.id, since=SINCE
    )
    reads = list(decisions.reads)
    listed = await _export(FakeChats(rows), user, decisions=decisions).chats(user.id, since=SINCE)

    assert reads == []
    assert _decided(unlisted.conversations[0].turns[1]) == (None, None, None)
    assert _decided(listed.conversations[0].turns[1]) == (["chitchat"], "no_pain", ())
    assert decisions.reads == [
        (user.id, [answered.id, asked.id], datetime(2026, 12, 20, tzinfo=UTC))
    ]


async def test_only_the_last_attempt_is_exported() -> None:
    user = _user()
    answered, asked = _conversation(2, texts=EXCHANGE)
    log = _step("router", intent_kind="log_session", sport="gym")
    first, last = [CHITCHAT, PAIN, SEARCH, SEARCH], [log, QUESTION, NO_PAIN, SEARCH]
    decisions = FakeDecisions((asked.id, [*first, *last]))

    result = await _export(FakeChats([answered, asked]), user, decisions=decisions).chats(
        user.id, since=SINCE
    )

    turn = result.conversations[0].turns[1]
    assert turn.intents == (
        ExportedIntent(kind="log_session", sport="gym"),
        ExportedIntent(kind="ask_training_question", sport=None),
    )
    assert (turn.safety_result, turn.tool_names) == ("no_pain", ("search_knowledge",))


@pytest.mark.parametrize("outcome", ["skipped", "failed"])
async def test_skipped_and_failed_stages_export_no_invented_value(outcome: str) -> None:
    """Empty, not null: a decision is stored."""
    user = _user()
    answered, asked = _conversation(2, texts=EXCHANGE)
    steps = [_step("router", outcome), _step("safety", outcome), NO_TOOL]

    result = await _export(
        FakeChats([answered, asked]), user, decisions=FakeDecisions((asked.id, steps))
    ).chats(user.id, since=SINCE)

    assert _decided(result.conversations[0].turns[1]) == ([], None, ())


async def test_every_part_of_a_reply_carries_the_decision() -> None:
    """The next message's reply doesn't, when nothing is stored for that message."""
    user = _user()
    rows = _conversation(5, texts=[*EXCHANGE, (ChatRole.ASSISTANT, "More."), *EXCHANGE])
    decisions = FakeDecisions((rows[-1].id, [CHITCHAT, NO_PAIN, NO_TOOL]))

    result = await _export(FakeChats(rows), user, decisions=decisions).chats(user.id, since=SINCE)

    nothing, decided = (None, None, None), (["chitchat"], "no_pain", ())
    assert [_decided(turn) for turn in result.conversations[0].turns] == [
        nothing,
        decided,
        decided,
        nothing,
        nothing,
    ]


@pytest.mark.parametrize("extra", [0, 1], ids=["at", "over"])
async def test_the_decision_cap_drops_the_cut_message_and_says_so(extra: int) -> None:
    user = _user()
    rows = _conversation(4, texts=[*EXCHANGE, *EXCHANGE])
    _, newer, _, older = rows
    latest = [CHITCHAT, NO_PAIN, NO_TOOL]
    tools = [SEARCH] * (FIELD_MAX_DECISIONS - len(latest) - 2 + extra)
    decisions = FakeDecisions((newer.id, latest), (older.id, [QUESTION, PAIN, *tools]))

    result = await _export(FakeChats(rows), user, decisions=decisions).chats(user.id, since=SINCE)

    turns = result.conversations[0].turns
    assert (turns[1].safety_result, turns[3].safety_result) == (
        None if extra else "pain",
        "no_pain",
    )
    assert (turns[1].tool_names is None) is bool(extra)
    assert result.truncated is bool(extra)


def test_scrub_json_cleans_every_string_but_ids_dates_and_keys() -> None:
    uuid = "00441234-5678-4901-8234-567890123456"
    mixed: list[JsonValue] = ["ada@example.com", 5, 2.5, True, None]
    rows: list[JsonValue] = [{"note": "call 600 000 123"}, mixed]
    value: JsonValue = {
        "Ada": "Ada",
        "id": uuid,
        "day": "2026-12-23",
        "at": "2026-12-23T18:30:00.123456+01:00",
        "rows": rows,
        "id_and_more": f"{uuid} Ada",
    }
    clean_mixed: list[JsonValue] = ["[email]", 5, 2.5, True, None]
    clean_rows: list[JsonValue] = [{"note": "call [phone]"}, clean_mixed]

    assert scrub_json(value, name="Ada Testowa") == {
        "Ada": "[name]",
        "id": uuid,
        "day": "2026-12-23",
        "at": "2026-12-23T18:30:00.123456+01:00",
        "rows": clean_rows,
        "id_and_more": scrub_json(f"{uuid} Ada", name="Ada Testowa"),
    }
    assert "[name]" in str(scrub_json(f"{uuid} Ada", name="Ada Testowa"))


@pytest.mark.parametrize("text", ["0600-00-0123", "600000123", "2026-13-45 600000123"])
def test_scrub_json_still_replaces_a_number_that_only_looks_like_a_date(text: str) -> None:
    assert "[phone]" in str(scrub_json(text, name=None))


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
