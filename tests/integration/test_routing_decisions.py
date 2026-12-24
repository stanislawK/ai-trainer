"""Routing decisions of allow-listed accounts (ADR-0039, ticket #812): what one reply turn
leaves in `routing_decisions`, on the real gateway, MCP server and tool hook with a scripted
model, and how the rows go away again."""

import asyncio
import io
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import PostgresDsn
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from ai_trainer import cli
from ai_trainer.adapters.conversation_repository import SqlAlchemyConversationRepository
from ai_trainer.adapters.db import build_engine, build_session_factory
from ai_trainer.adapters.routing_decision_repository import SqlAlchemyRoutingDecisionRepository
from ai_trainer.application.machine_photos import AcceptedPhoto, PendingPhotoStore
from ai_trainer.application.ports.llm_gateway import ImageInput
from ai_trainer.application.ports.routing_decisions import RoutingDecisionRepositoryPort
from ai_trainer.application.reply import ReplyDone, ReplyEvent, ReplyServices, start_reply
from ai_trainer.application.retention import purge_expired_conversations
from ai_trainer.application.routing_decisions import RoutingDecisionLog
from ai_trainer.domain.chat import ChatMessage, ChatRole
from ai_trainer.domain.conversation import Intent
from ai_trainer.domain.embeddings import EmbeddingOutcome, QueryTask
from ai_trainer.domain.field_export import StoredDecision
from ai_trainer.domain.knowledge_search import KnowledgeHit
from ai_trainer.domain.llm_calls import LlmCallOutcome
from ai_trainer.domain.routing_decisions import RoutingDecision
from ai_trainer.domain.sports.gym.machines import MachineReading
from ai_trainer.domain.sports.registry import default_sport_registry
from ai_trainer.llm.conversation import LlmConversation, build_prompt_registry
from ai_trainer.llm.gateway import OpenRouterGateway
from ai_trainer.main import create_app
from ai_trainer.mcp.citations import cited_sources
from ai_trainer.mcp.toolset import build_toolset
from ai_trainer.settings import Settings
from tests.chat_support import (
    FROZEN_NOW,
    FixedClock,
    InMemoryChatRepository,
    InMemoryProfile,
    ScriptedConversation,
    ScriptedFastRouter,
    ScriptedQuestionSport,
    ScriptedSafetyScreen,
    reply_services,
)
from tests.integration.test_gym_answer import _DELOAD, _MODEL, _PROMPTS, _SEARCH
from tests.mcp_support import QueryEmbeddings, knowledge_server
from tests.unit.test_llm_gateway import FakeLlmCallsRepository, _settings

type SessionFactory = Callable[[], AsyncSession]
type Row = tuple[object, ...]

_MESSAGE = "my left knee is sore, how often should I deload?"
_QUESTION = Intent(kind="ask_training_question")
_LOG = Intent(kind="log_session", sport="climbing")
_SESSIONS: tuple[str, dict[str, Any]] = ("query_sessions", {})
_COLUMNS = (
    "sequence, stage, stage_outcome, intent_kind, sport, safety_result, tool_name, tool_outcome"
)
_SCREENED = ("safety", "completed", None, None, "no_pain", None, None)
_CHITCHAT = ("router", "completed", "chitchat", None, None, None, None)
_ASKED = ("router", "completed", "ask_training_question", None, None, None, None)
_NO_TOOL = ("tool", "skipped", None, None, None, None, None)

_INSERT_USER = text("INSERT INTO users (id, sub, email) VALUES (:id, :sub, :email)")
_INSERT_CONVERSATION = text(
    "INSERT INTO conversations (id, user_id, title, last_message_at) VALUES (:id, :user, 'x', :at)"
)
_INSERT_MESSAGE = text(
    "INSERT INTO chat_messages (id, user_id, conversation_id, role, text)"
    " VALUES (:id, :user, :conversation, 'user', :text)"
)
_INSERT_ACCOUNT = text("INSERT INTO routing_decision_accounts (user_id) VALUES (:id)")
_INSERT_DECISION = text(
    "INSERT INTO routing_decisions (user_id, conversation_id, message_id, sequence, stage,"
    " stage_outcome, intent_kind, sport, safety_result, tool_name, tool_outcome)"
    " VALUES (:user, :conversation, :message, :sequence, :stage, :stage_outcome, :intent_kind,"
    " :sport, :safety_result, :tool_name, :tool_outcome)"
)


@dataclass
class _Athlete:
    """An athlete's message, in memory for the reply and in PostgreSQL for the foreign keys."""

    user_id: UUID
    chat: InMemoryChatRepository
    message: ChatMessage


async def _athlete(factory: SessionFactory, *, listed: bool = True) -> _Athlete:
    user_id, chat = uuid4(), InMemoryChatRepository()
    message = await chat.add(
        user_id, await chat.conversation_of(user_id), ChatRole.USER, _MESSAGE, FROZEN_NOW
    )
    async with factory() as db:
        await db.execute(
            _INSERT_USER, {"id": user_id, "sub": str(user_id), "email": f"{user_id}@example.com"}
        )
        await db.execute(
            _INSERT_CONVERSATION,
            {"id": message.conversation_id, "user": user_id, "at": FROZEN_NOW},
        )
        await db.execute(
            _INSERT_MESSAGE,
            {
                "id": message.id,
                "user": user_id,
                "conversation": message.conversation_id,
                "text": _MESSAGE,
            },
        )
        if listed:
            await db.execute(_INSERT_ACCOUNT, {"id": user_id})
        await db.commit()
    return _Athlete(user_id, chat, message)


def _decision(athlete: _Athlete, **values: object) -> dict[str, object]:
    """The parameters of a valid router row for the athlete's message, changed by `values`."""
    return {
        "user": athlete.user_id,
        "conversation": athlete.message.conversation_id,
        "message": athlete.message.id,
        "sequence": 1,
        "stage": "router",
        "stage_outcome": "completed",
        "intent_kind": "chitchat",
        "sport": None,
        "safety_result": None,
        "tool_name": None,
        "tool_outcome": None,
        **values,
    }


async def _insert_decision(factory: SessionFactory, athlete: _Athlete, **values: object) -> None:
    async with factory() as db:
        await db.execute(_INSERT_DECISION, _decision(athlete, **values))
        await db.commit()


async def _rows(factory: SessionFactory, user_id: UUID) -> list[Row]:
    async with factory() as db:
        found = await db.execute(
            text(f"SELECT {_COLUMNS} FROM routing_decisions WHERE user_id = :id ORDER BY sequence"),
            {"id": user_id},
        )
        return [tuple(row) for row in found]


def _numbered(*rows: Row) -> list[Row]:
    return [(number, *row) for number, row in enumerate(rows, start=1)]


@dataclass
class _Answering(ScriptedConversation):
    """The scripted conversation, with the real answer specialist: gateway, tools and hook."""

    answers: LlmConversation | None = None

    def stream_answer(self, context: Any, sport_id: str) -> Any:
        assert self.answers is not None
        return self.answers.stream_answer(context, sport_id)


@dataclass
class _Turn:
    """One reply to the athlete's message; each field scripts one part of it."""

    intents: list[Intent] = field(default_factory=lambda: [Intent(kind="chitchat")])
    route_outcome: LlmCallOutcome = LlmCallOutcome.SUCCESS
    chitchat_outcome: LlmCallOutcome = LlmCallOutcome.SUCCESS
    fast_router: ScriptedFastRouter = field(default_factory=ScriptedFastRouter)
    screen: ScriptedSafetyScreen = field(default_factory=ScriptedSafetyScreen)
    tool_calls: Sequence[tuple[str, dict[str, Any]]] = ()
    embeddings: QueryEmbeddings = field(default_factory=QueryEmbeddings)
    # Set while a tool runs: the reader leaves then.
    leave_at: asyncio.Event | None = None
    photo: bool = False
    passages: Sequence[KnowledgeHit] = (_DELOAD,)
    # Every message the model was sent, tool calls and results included.
    model_saw: str = ""

    async def run(
        self,
        factory: SessionFactory,
        athlete: _Athlete,
        *,
        listed: bool = True,
        repository: RoutingDecisionRepositoryPort | None = None,
    ) -> list[ReplyEvent]:
        log = RoutingDecisionLog(
            repository or SqlAlchemyRoutingDecisionRepository(factory),
            user_ids=[athlete.user_id] if listed else [],
            sports=default_sport_registry(),
        )
        gateway = OpenRouterGateway(
            _settings(),
            FakeLlmCallsRepository(),
            toolset=build_toolset(knowledge_server(self.passages, self.embeddings)),
            citations=cited_sources,
        )
        services = replace(self._services(athlete, gateway), decisions=log)
        with gateway.tool_agent.override(model=FunctionModel(stream_function=self._model())):
            reading = asyncio.create_task(self._read(athlete, services))
            if self.leave_at is not None:
                await self.leave_at.wait()
                reading.cancel()
            events = await asyncio.gather(reading, return_exceptions=self.leave_at is not None)
        await log.drain()
        return events[0] if isinstance(events[0], list) else []

    def _services(self, athlete: _Athlete, gateway: OpenRouterGateway) -> ReplyServices:
        conversation = _Answering(
            intents=[self.intents],
            route_outcomes=[self.route_outcome],
            chitchat_outcomes=[self.chitchat_outcome],
            answers=LlmConversation(
                registry=build_prompt_registry(_PROMPTS, default_sport_registry()),
                gateway=gateway,
                sports=default_sport_registry(),
                router_model=_MODEL,
                chitchat_model=_MODEL,
                answer_model=_MODEL,
                extract_model=_MODEL,
                history_turns=10,
            ),
        )
        photos = PendingPhotoStore(clock=FixedClock())
        if self.photo:
            image = ImageInput(data=b"bytes", media_type="image/jpeg")
            photos.put_photo(
                athlete.user_id, athlete.message.id, AcceptedPhoto(image=image, text=None)
            )
        return reply_services(
            athlete.chat,
            conversation=conversation,
            profile=InMemoryProfile(sports={athlete.user_id: ["gym", "climbing"]}),
            fast_router=self.fast_router,
            safety_screen=self.screen,
            question_sport=ScriptedQuestionSport(sport="gym"),
            pending_photos=photos,
            machine_reader=_OneReading(),
        )

    async def _read(self, athlete: _Athlete, services: ReplyServices) -> list[ReplyEvent]:
        stream = await start_reply(
            athlete.user_id, athlete.message.id, timezone="Europe/Warsaw", services=services
        )
        return [event async for event in stream]

    def _model(self) -> Any:
        requests: list[int] = []

        async def script(messages: list[ModelMessage], info: AgentInfo) -> Any:
            requests.append(1)
            self.model_saw += str(messages)
            if len(requests) <= len(self.tool_calls):
                name, args = self.tool_calls[len(requests) - 1]
                yield {0: DeltaToolCall(name=name, json_args=json.dumps(args))}
            else:
                yield "Every fourth week."

        return script


class _OneReading:
    async def read(self, *, user_id: UUID, image: ImageInput) -> MachineReading:
        return MachineReading(is_machine=True, kind="leg press", likely_exercises=["Leg press"])


class _BrokenEmbeddings(QueryEmbeddings):
    async def embed_query(
        self, text: str, *, acting_user_id: UUID, task: QueryTask = QueryTask.QUESTION
    ) -> EmbeddingOutcome:
        raise RuntimeError(f"connection lost while embedding {text}")


class _HangingEmbeddings(QueryEmbeddings):
    def __init__(self) -> None:
        super().__init__()
        self.reached = asyncio.Event()

    async def embed_query(
        self, text: str, *, acting_user_id: UUID, task: QueryTask = QueryTask.QUESTION
    ) -> EmbeddingOutcome:
        self.reached.set()
        await asyncio.Event().wait()
        raise AssertionError("never answers")


async def test_a_listed_users_turn_writes_ordered_rows_with_repeated_intents_and_tool_calls(
    db_session_factory: SessionFactory,
) -> None:
    athlete = await _athlete(db_session_factory)

    events = await _Turn(
        intents=[_LOG, _QUESTION, _LOG], tool_calls=[_SEARCH, _SESSIONS, _SEARCH]
    ).run(db_session_factory, athlete)

    assert isinstance(events[-1], ReplyDone)
    logged = ("router", "completed", "log_session", "climbing", None, None, None)
    found = ("tool", "completed", None, None, None, "search_knowledge", "success")
    # The athlete has no session, so the tool answered with `success` false.
    nothing = ("tool", "completed", None, None, None, "query_sessions", "unsuccessful")
    assert await _rows(db_session_factory, athlete.user_id) == _numbered(
        logged, _ASKED, logged, _SCREENED, found, nothing, found
    )


async def test_a_retried_message_adds_its_second_attempt_after_the_first(
    db_session_factory: SessionFactory,
) -> None:
    """The router's own intents are stored: the safety intent the screen adds is not one."""
    athlete = await _athlete(db_session_factory)

    failing = _Turn(chitchat_outcome=LlmCallOutcome.ERROR, screen=ScriptedSafetyScreen(pain=True))
    await failing.run(db_session_factory, athlete)
    await _Turn().run(db_session_factory, athlete)

    pain = ("safety", "completed", None, None, "pain", None, None)
    assert await _rows(db_session_factory, athlete.user_id) == _numbered(
        _CHITCHAT, pain, _NO_TOOL, _CHITCHAT, _SCREENED, _NO_TOOL
    )


async def test_an_unlisted_users_turn_writes_no_row(db_session_factory: SessionFactory) -> None:
    """Not in the setting, though the account table still holds them: the setting decides."""
    athlete = await _athlete(db_session_factory)

    events = await _Turn(intents=[_QUESTION], tool_calls=[_SEARCH]).run(
        db_session_factory, athlete, listed=False
    )

    assert isinstance(events[-1], ReplyDone)
    assert await _rows(db_session_factory, athlete.user_id) == []


def _router_failed() -> _Turn:
    return _Turn(route_outcome=LlmCallOutcome.TIMEOUT)


def _screen_failed() -> _Turn:
    return _Turn(screen=ScriptedSafetyScreen(pain=None))


def _photo_without_text() -> _Turn:
    return _Turn(photo=True)


def _tool_raised() -> _Turn:
    return _Turn(intents=[_QUESTION], tool_calls=[_SEARCH], embeddings=_BrokenEmbeddings())


def _reader_left() -> _Turn:
    hanging = _HangingEmbeddings()
    return _Turn(
        intents=[_QUESTION], tool_calls=[_SEARCH], embeddings=hanging, leave_at=hanging.reached
    )


_FAILED_TOOL = ("tool", "failed", None, None, None, "search_knowledge", None)


@pytest.mark.parametrize(
    ("turn", "expected"),
    [
        (
            _router_failed,
            [("router", "failed", None, None, None, None, None), _SCREENED, _NO_TOOL],
        ),
        (
            _screen_failed,
            [_CHITCHAT, ("safety", "failed", None, None, None, None, None), _NO_TOOL],
        ),
        (
            _photo_without_text,
            [
                ("router", "skipped", None, None, None, None, None),
                ("safety", "skipped", None, None, None, None, None),
                _NO_TOOL,
            ],
        ),
        (_tool_raised, [_ASKED, _SCREENED, _FAILED_TOOL]),
        (_reader_left, [_ASKED, _SCREENED, _FAILED_TOOL]),
    ],
    ids=["router-failed", "screen-failed", "photo-without-text", "tool-raised", "reader-left"],
)
async def test_skipped_and_failed_stages_store_no_values(
    db_session_factory: SessionFactory, turn: Callable[[], _Turn], expected: list[Row]
) -> None:
    athlete = await _athlete(db_session_factory)

    await turn().run(db_session_factory, athlete)

    assert await _rows(db_session_factory, athlete.user_id) == _numbered(*expected)


async def test_a_split_sport_is_stored_without_the_stand_in_sport(
    db_session_factory: SessionFactory,
) -> None:
    """The routing carries the likeliest sport while the athlete is asked: nobody decided it."""
    athlete = await _athlete(db_session_factory)
    split = ScriptedFastRouter(
        plausible_sports=("climbing", "gym"), single_intent="log_session", intents=None
    )

    await _Turn(fast_router=split).run(db_session_factory, athlete)

    undecided = ("router", "completed", "log_session", None, None, None, None)
    assert await _rows(db_session_factory, athlete.user_id) == _numbered(
        undecided, _SCREENED, _NO_TOOL
    )


_REFUSED: dict[str, dict[str, object]] = {
    "unknown stage": {"stage": "extract"},
    "unknown stage outcome": {"stage_outcome": "cancelled"},
    "unknown intent": {"intent_kind": "my knee hurts"},
    "unknown safety result": {
        "stage": "safety",
        "intent_kind": None,
        "safety_result": "a bit sore",
    },
    "unknown tool outcome": {
        "stage": "tool",
        "intent_kind": None,
        "tool_name": "query_sessions",
        "tool_outcome": "no sessions found",
    },
    "sequence below one": {"sequence": 0},
    "completed router without an intent": {"intent_kind": None},
    "failed router with an intent": {"stage_outcome": "failed"},
    "sport on another intent": {"sport": "gym"},
    "router with a safety result": {"safety_result": "pain"},
    "completed screen without a result": {"stage": "safety", "intent_kind": None},
    "skipped tool with a name": {
        "stage": "tool",
        "stage_outcome": "skipped",
        "intent_kind": None,
        "tool_name": "query_sessions",
    },
    "failed tool without a name": {
        "stage": "tool",
        "stage_outcome": "failed",
        "intent_kind": None,
    },
    "failed tool with an outcome": {
        "stage": "tool",
        "stage_outcome": "failed",
        "intent_kind": None,
        "tool_name": "query_sessions",
        "tool_outcome": "success",
    },
}


async def test_the_table_has_only_the_allowed_columns_and_refuses_other_values(
    db_session_factory: SessionFactory,
) -> None:
    athlete = await _athlete(db_session_factory)
    async with db_session_factory() as db:
        columns = await db.scalars(
            text(
                "SELECT column_name FROM information_schema.columns"
                " WHERE table_name = 'routing_decisions'"
            )
        )
        assert set(columns) == {
            "user_id",
            "conversation_id",
            "message_id",
            *_COLUMNS.split(", "),
        }

    for case, values in _REFUSED.items():
        with pytest.raises(IntegrityError, match="routing_decisions_"):
            await _insert_decision(db_session_factory, athlete, **values)
        assert await _rows(db_session_factory, athlete.user_id) == [], case
    await _insert_decision(db_session_factory, athlete)
    assert await _rows(db_session_factory, athlete.user_id) == _numbered(_CHITCHAT)


async def test_removing_an_account_deletes_its_rows_and_stops_new_ones(
    db_session_factory: SessionFactory,
) -> None:
    # A reply that fails is not replayed, so every run is a new attempt.
    attempt = _Turn(chitchat_outcome=LlmCallOutcome.ERROR)
    removed, kept = await _athlete(db_session_factory), await _athlete(db_session_factory)
    for athlete in (removed, kept):
        await attempt.run(db_session_factory, athlete)
    repository = SqlAlchemyRoutingDecisionRepository(db_session_factory)

    # An ID with no account is ignored: the setting may name a deleted one.
    await repository.sync_accounts([kept.user_id, uuid4()])

    assert await _rows(db_session_factory, removed.user_id) == []
    assert len(await _rows(db_session_factory, kept.user_id)) == 3
    # A process that still has the old setting cannot write either.
    await attempt.run(db_session_factory, removed)
    assert await _rows(db_session_factory, removed.user_id) == []

    await repository.sync_accounts([kept.user_id, removed.user_id])
    await attempt.run(db_session_factory, removed)
    assert len(await _rows(db_session_factory, removed.user_id)) == 3
    assert len(await _rows(db_session_factory, kept.user_id)) == 3


@pytest.fixture
async def committed() -> AsyncIterator[tuple[AsyncEngine, _Athlete]]:
    """A listed athlete on real connections, removed afterwards with all they own."""
    engine = build_engine(str(Settings().database_url))
    athlete = await _athlete(build_session_factory(engine))
    try:
        yield engine, athlete
    finally:
        async with engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM users WHERE id = :id"), {"id": athlete.user_id}
            )
        await engine.dispose()


async def _blocked_by_a_lock(engine: AsyncEngine, task: asyncio.Task[None]) -> None:
    async with asyncio.timeout(10):
        while not task.done():
            async with engine.connect() as connection:
                waiting = await connection.scalar(
                    text(
                        "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock'"
                        " AND (query LIKE '%routing_decision%' OR query LIKE '%FOR KEY SHARE%')"
                        " AND datname = current_database()"
                    )
                )
            if waiting:
                return
            await asyncio.sleep(0.01)
    raise AssertionError("it did not wait for the other transaction")


@pytest.mark.parametrize("first", ["write", "removal"])
async def test_a_write_in_flight_during_removal_leaves_no_row(
    committed: tuple[AsyncEngine, _Athlete], first: str
) -> None:
    engine, athlete = committed
    factory = build_session_factory(engine)
    repository = SqlAlchemyRoutingDecisionRepository(factory)

    async def write() -> None:
        await repository.append(
            athlete.user_id,
            athlete.message.conversation_id,
            athlete.message.id,
            [RoutingDecision(stage="router", stage_outcome="failed")],
        )

    second: Callable[[], Awaitable[None]]
    async with factory() as open_transaction:
        if first == "write":
            await open_transaction.execute(_INSERT_DECISION, _decision(athlete))
            second = lambda: repository.sync_accounts([])  # noqa: E731 -- one call per case
        else:
            await open_transaction.execute(
                text("DELETE FROM routing_decision_accounts WHERE user_id = :id"),
                {"id": athlete.user_id},
            )
            second = write
        waiting = asyncio.ensure_future(second())
        assert isinstance(waiting, asyncio.Task)
        await _blocked_by_a_lock(engine, waiting)
        await open_transaction.commit()

    if first == "write":
        await waiting
    else:
        with pytest.raises(IntegrityError, match="routing_decision_accounts"):
            await waiting
    assert await _rows(factory, athlete.user_id) == []


async def test_deleting_an_account_during_a_write_does_not_deadlock(
    committed: tuple[AsyncEngine, _Athlete],
) -> None:
    engine, athlete = committed
    factory = build_session_factory(engine)
    async with factory() as deletion:
        # What `DELETE FROM users` holds before it cascades to the messages.
        await deletion.execute(
            text("SELECT id FROM users WHERE id = :id FOR UPDATE"), {"id": athlete.user_id}
        )
        write = asyncio.create_task(
            SqlAlchemyRoutingDecisionRepository(factory).append(
                athlete.user_id,
                athlete.message.conversation_id,
                athlete.message.id,
                [RoutingDecision(stage="router", stage_outcome="failed")],
            )
        )
        await _blocked_by_a_lock(engine, write)
        await deletion.execute(text("DELETE FROM users WHERE id = :id"), {"id": athlete.user_id})
        await deletion.commit()

    await write
    assert await _rows(factory, athlete.user_id) == []


@pytest.mark.parametrize(
    "borrowed",
    [("message",), ("conversation",), ("message", "conversation")],
    ids=["another-users-message", "another-users-conversation", "both"],
)
async def test_a_row_cannot_point_at_a_message_or_conversation_that_does_not_match(
    db_session_factory: SessionFactory, borrowed: tuple[str, ...]
) -> None:
    athlete, other = await _athlete(db_session_factory), await _athlete(db_session_factory)
    theirs = {"message": other.message.id, "conversation": other.message.conversation_id}
    mixed = _decision(athlete) | {name: theirs[name] for name in borrowed}

    with pytest.raises(IntegrityError, match="routing_decisions_message"):
        await _insert_decision(db_session_factory, athlete, **{k: mixed[k] for k in borrowed})
    await SqlAlchemyRoutingDecisionRepository(db_session_factory).append(
        athlete.user_id,
        UUID(str(mixed["conversation"])),
        UUID(str(mixed["message"])),
        [RoutingDecision(stage="router", stage_outcome="failed")],
    )

    assert await _rows(db_session_factory, athlete.user_id) == []
    assert await _rows(db_session_factory, other.user_id) == []


async def test_a_row_cannot_point_at_the_users_own_message_in_another_conversation(
    db_session_factory: SessionFactory,
) -> None:
    athlete, elsewhere = await _athlete(db_session_factory), uuid4()
    async with db_session_factory() as db:
        await db.execute(
            _INSERT_CONVERSATION, {"id": elsewhere, "user": athlete.user_id, "at": FROZEN_NOW}
        )
        await db.commit()

    with pytest.raises(IntegrityError, match="routing_decisions_message"):
        await _insert_decision(db_session_factory, athlete, conversation=elsewhere)

    assert await _rows(db_session_factory, athlete.user_id) == []


async def test_the_purge_removes_routing_decisions_with_their_conversation(
    db_session_factory: SessionFactory,
) -> None:
    expired, live = await _athlete(db_session_factory), await _athlete(db_session_factory)
    for athlete in (expired, live):
        await _Turn().run(db_session_factory, athlete)
    async with db_session_factory() as db:
        await db.execute(
            text("UPDATE conversations SET last_message_at = :at WHERE user_id = :id"),
            {"at": FROZEN_NOW - timedelta(days=14, seconds=1), "id": expired.user_id},
        )
        await db.execute(
            text("UPDATE conversations SET last_message_at = :at WHERE user_id = :id"),
            {"at": FROZEN_NOW - timedelta(days=14), "id": live.user_id},
        )
        await db.execute(
            text(
                "INSERT INTO training_sessions (id, user_id, sport_id, occurred_on, timezone,"
                " payload, payload_version, created_at, updated_at) VALUES (:id, :user, 'climbing',"
                " '2026-10-02', 'Europe/Warsaw', '{}', 1, :at, :at)"
            ),
            {"id": uuid4(), "user": expired.user_id, "at": FROZEN_NOW},
        )
        await db.commit()

    await purge_expired_conversations(
        clock=FixedClock(),
        conversations=SqlAlchemyConversationRepository(
            db_session_factory, clock=FixedClock(), retention_days=14
        ),
        retention_days=14,
    )

    assert await _rows(db_session_factory, expired.user_id) == []
    assert len(await _rows(db_session_factory, live.user_id)) == 3
    async with db_session_factory() as db:
        for table in ("training_sessions", "routing_decision_accounts"):
            kept = await db.scalar(
                text(f"SELECT count(*) FROM {table} WHERE user_id = :id"), {"id": expired.user_id}
            )
            assert kept == 1, table


class _BrokenRepository:
    """A write that fails the way a driver would, quoting what it was given."""

    async def sync_accounts(self, user_ids: Sequence[UUID]) -> None:
        raise RuntimeError(f"connection lost for {_MESSAGE}")

    async def append(
        self,
        user_id: UUID,
        conversation_id: UUID,
        message_id: UUID,
        decisions: Sequence[RoutingDecision],
    ) -> None:
        raise RuntimeError(f"connection lost for {_MESSAGE}")

    async def list_for_messages(
        self, user_id: UUID, message_ids: Sequence[UUID], *, active_since: datetime, limit: int
    ) -> Sequence[StoredDecision]:
        raise NotImplementedError


async def test_a_failed_routing_decisions_write_still_sends_the_reply_and_logs_no_chat_text(
    db_session_factory: SessionFactory, caplog: pytest.LogCaptureFixture
) -> None:
    athlete = await _athlete(db_session_factory)

    with caplog.at_level(logging.DEBUG):
        events = await _Turn().run(db_session_factory, athlete, repository=_BrokenRepository())

    assert isinstance(events[-1], ReplyDone)
    (record,) = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert (record.levelname, record.getMessage()) == (
        "WARNING",
        "routing decisions not stored: RuntimeError",
    )
    assert record.exc_info is None
    assert "knee" not in caplog.text


async def test_the_app_syncs_the_accounts_from_its_setting_at_startup(
    committed: tuple[AsyncEngine, _Athlete],
) -> None:
    engine, athlete = committed
    factory = build_session_factory(engine)
    await _insert_decision(factory, athlete)

    listed = create_app(Settings(routing_decision_user_ids=[athlete.user_id]))
    async with listed.router.lifespan_context(listed):
        assert len(await _rows(factory, athlete.user_id)) == 1
    unlisted = create_app(Settings(routing_decision_user_ids=[]))
    async with unlisted.router.lifespan_context(unlisted):
        assert await _rows(factory, athlete.user_id) == []


async def test_the_app_starts_when_the_accounts_cannot_be_synced(
    caplog: pytest.LogCaptureFixture,
) -> None:
    unreachable = Settings(
        database_url=PostgresDsn("postgresql+psycopg://u:p@127.0.0.1:1/none"),
        routing_decision_user_ids=[uuid4()],
    )
    app = create_app(unreachable)

    with caplog.at_level(logging.WARNING):
        async with app.router.lifespan_context(app):
            pass

    assert "routing decision accounts not synced: OperationalError" in caplog.messages


async def test_the_purge_command_removes_the_rows_of_an_unlisted_account(
    committed: tuple[AsyncEngine, _Athlete],
) -> None:
    engine, athlete = committed
    factory = build_session_factory(engine)
    await _insert_decision(factory, athlete)
    output = io.StringIO()

    # The test environment lists no account.
    assert await cli.run(["purge-conversations"], output=output) == 0

    assert await _rows(factory, athlete.user_id) == []
    assert output.getvalue().startswith("purge: result=ok deleted=")


async def test_the_purge_command_fails_when_the_accounts_cannot_be_synced(
    committed: tuple[AsyncEngine, _Athlete], monkeypatch: pytest.MonkeyPatch
) -> None:
    engine, athlete = committed
    factory = build_session_factory(engine)
    async with factory() as db:
        await db.execute(
            text("UPDATE conversations SET last_message_at = '2000-01-01Z' WHERE user_id = :id"),
            {"id": athlete.user_id},
        )
        await db.commit()
    broken = RoutingDecisionLog(_BrokenRepository(), user_ids=[], sports=default_sport_registry())
    monkeypatch.setattr(cli, "build_routing_decisions", lambda *_: broken)
    output = io.StringIO()

    assert await cli.run(["purge-conversations"], output=output) == 1

    assert output.getvalue().startswith(
        "purge: result=failed step=routing_decision_accounts deleted="
    )
    # The conversations are purged all the same.
    async with factory() as db:
        left = await db.scalar(
            text("SELECT count(*) FROM conversations WHERE user_id = :id"),
            {"id": athlete.user_id},
        )
    assert left == 0
