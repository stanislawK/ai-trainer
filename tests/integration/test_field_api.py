"""The self-chat export route (ADR-0038, #805, #806, #813). Every name, address and number is
invented."""

import io
import json
import logging
from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from sqlalchemy import Engine, event, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.admin_api_read_repository import SqlAlchemyAdminApiReadsRepository
from ai_trainer.adapters.admin_token_repository import SqlAlchemyAdminTokensRepository
from ai_trainer.adapters.clock import UtcClock
from ai_trainer.adapters.db import build_engine, build_session_factory
from ai_trainer.adapters.feedback_repository import SqlAlchemyFeedbackEventsRepository
from ai_trainer.adapters.field_chat_repository import SqlAlchemyFieldChatRepository
from ai_trainer.adapters.log_records import configure_logging
from ai_trainer.adapters.orm import ChatMessageOrm, ConversationOrm
from ai_trainer.adapters.ride_import_repository import SqlAlchemyRideImportRepository
from ai_trainer.adapters.routing_decision_repository import SqlAlchemyRoutingDecisionRepository
from ai_trainer.adapters.session_draft_repository import SqlAlchemySessionDraftRepository
from ai_trainer.adapters.sessions_repository import SqlAlchemySessionsRepository
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.application.admin_api_reads import AdminApiReadRecorder
from ai_trainer.application.admin_tokens import AdminTokens, TokenAuthenticator
from ai_trainer.application.chat import format_photo_message
from ai_trainer.application.drafts import discard_draft, edit_draft, undo_log
from ai_trainer.application.feedback import FeedbackRecorder
from ai_trainer.application.field_export import FieldExport
from ai_trainer.application.ports.conversation import FixedReply, TemplateRef
from ai_trainer.application.ports.cycling_platform import RideImport, RideImports
from ai_trainer.domain.admin_tokens import TokenScope
from ai_trainer.domain.chat import ChatMessage, ChatRole, Conversation
from ai_trainer.domain.conversation import Intent
from ai_trainer.domain.field_export import FIELD_MAX_CONVERSATIONS, FIELD_MAX_TURNS
from ai_trainer.domain.routing_decisions import RoutingDecision
from ai_trainer.domain.sessions import NewSession
from ai_trainer.domain.sports.cycling.imports import PlatformRide, ride_to_draft
from ai_trainer.domain.sports.registry import default_sport_registry
from ai_trainer.domain.training import SessionDraft, StoredDraft
from ai_trainer.domain.users import NewUser, User, UserStatus
from ai_trainer.main import create_app
from ai_trainer.settings import Settings
from ai_trainer.web.active_user_gate import ActiveUserGateMiddleware
from ai_trainer.web.api.field import ApiFieldChats, build_field_api_router
from ai_trainer.web.auth import SESSION_COOKIE_NAME
from ai_trainer.web.templating import build_templates
from tests.activity_support import STORES
from tests.chat_support import THREE_6A_TWO_6B, InMemoryChatRepository
from tests.integration.test_gym_answer import _DELOAD
from tests.integration.test_request_logs import log_lines
from tests.integration.test_request_tracing import UNREACHABLE_ENDPOINT, _finished
from tests.integration.test_routing_decisions import _Athlete, _Turn

__all__ = ["log_lines"]

NOW = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)
CHATS = "/api/admin/field/chats"
SINCE = {"since": "2026-12-20"}
SENTINEL = "SENTINEL-805 my left knee hurt"
REPLY_SENTINEL = "SENTINEL-805 rest it today"
NOTE_SENTINEL = "SENTINEL-806 skin split on the crux"
CLIMB = SessionDraft(
    occurred_on=date(2026, 12, 23),
    date_source="assumed_today",
    timezone="Europe/Warsaw",
    rpe=6,
    payload=THREE_6A_TWO_6B.to_payload().model_dump(mode="json"),
)
# The payload a draft exports: the envelope without `timezone`, which hints at a location.
CLIMB_EXPORTED = {
    "occurred_on": "2026-12-23",
    "date_source": "assumed_today",
    "started_at": None,
    "duration_min": None,
    "rpe": 6,
    "feeling": None,
    "notes": None,
    "payload": CLIMB.payload,
}
NO_DECISION = {"intents": None, "safety_result": None, "tool_names": None}


def _step(stage: str, stage_outcome: str = "completed", **values: str) -> RoutingDecision:
    return RoutingDecision.model_validate(
        {"stage": stage, "stage_outcome": stage_outcome, **values}
    )


CHITCHAT = _step("router", intent_kind="chitchat")
NO_PAIN = _step("safety", safety_result="no_pain")
NO_TOOL = _step("tool", "skipped")


class _Clock:
    def __init__(self) -> None:
        self.at = NOW

    def now(self) -> datetime:
        return self.at


@dataclass
class _Api:
    client: TestClient
    factory: Callable[[], AsyncSession]
    clock: _Clock
    owner: User
    issuer: AdminTokens
    # Read on every request, so a test can take the owner's rights away.
    admin_emails: list[str]
    allowed: set[UUID]
    # Whose stored routing decisions may be read (`ROUTING_DECISION_USER_IDS`).
    decided: set[UUID]

    async def bearer(
        self, user: User | None = None, *, scope: TokenScope = TokenScope.FIELD_READ, days: int = 30
    ) -> dict[str, str]:
        issued = await self.issuer.issue((user or self.owner).id, days=days, scopes=[scope])
        return {"Authorization": f"Bearer {issued.secret}"}


async def _user(factory: Callable[[], AsyncSession], *, name: str = "Żaneta Łątkowska") -> User:
    sub = f"field-{uuid4()}"
    return await SqlAlchemyUsersRepository(factory).create(
        NewUser(
            sub=sub, email=f"{sub}@example.com", name=name, locale="en", status=UserStatus.ACTIVE
        )
    )


@pytest.fixture
async def api(db_session_factory: Callable[[], AsyncSession]) -> _Api:
    """The route behind the session gate, its owner an allow-listed admin."""
    factory = db_session_factory
    users = SqlAlchemyUsersRepository(factory)
    tokens = SqlAlchemyAdminTokensRepository(factory)
    clock = _Clock()
    owner = await _user(factory)
    admin_emails, allowed, decided = [owner.email], {owner.id}, {owner.id}
    app = FastAPI()
    app.include_router(
        build_field_api_router(
            authenticator=TokenAuthenticator(
                tokens=tokens, users=users, clock=clock, admin_emails=admin_emails
            ),
            export=FieldExport(
                chats=SqlAlchemyFieldChatRepository(factory),
                decisions=SqlAlchemyRoutingDecisionRepository(factory),
                users=users,
                clock=clock,
                retention_days=14,
                allowed_user_ids=allowed,
                decision_user_ids=decided,
            ),
            read_audit=AdminApiReadRecorder(
                reads=SqlAlchemyAdminApiReadsRepository(factory), clock=clock
            ),
        )
    )
    app.add_middleware(
        ActiveUserGateMiddleware,
        users=users,
        sessions=SqlAlchemySessionsRepository(factory),
        clock=clock,
        templates=build_templates(),
        admin_emails=admin_emails,
    )
    return _Api(
        client=TestClient(app),
        factory=factory,
        clock=clock,
        owner=owner,
        issuer=AdminTokens(tokens=tokens, clock=clock),
        admin_emails=admin_emails,
        allowed=allowed,
        decided=decided,
    )


async def _conversation(
    factory: Callable[[], AsyncSession],
    user: User,
    texts: Sequence[str],
    *,
    last: datetime = NOW,
    title: str = "A title",
) -> UUID:
    """A conversation of alternating athlete and app turns, the last of them at `last`."""
    conversation_id = uuid4()
    start = last - timedelta(seconds=len(texts))
    async with factory() as session:
        session.add(
            ConversationOrm(
                id=conversation_id,
                user_id=user.id,
                title=title,
                created_at=start,
                last_message_at=last,
            )
        )
        await session.flush()
        session.add_all(
            ChatMessageOrm(
                user_id=user.id,
                conversation_id=conversation_id,
                role="assistant" if n % 2 else "user",
                text=body,
                sports=["gym"] if n % 2 else None,
                template_id="gym.answer" if n % 2 else None,
                template_version=3 if n % 2 else None,
                created_at=start + timedelta(seconds=n + 1),
            )
            for n, body in enumerate(texts)
        )
        await session.commit()
    return conversation_id


async def _message_id(
    factory: Callable[[], AsyncSession], conversation_id: UUID, position: int = 0
) -> UUID:
    """The conversation's turn at `position`, from the oldest."""
    async with factory() as session:
        found = await session.scalar(
            text(
                "SELECT id FROM chat_messages WHERE conversation_id = :id "
                "ORDER BY created_at LIMIT 1 OFFSET :position"
            ),
            {"id": conversation_id, "position": position},
        )
    assert isinstance(found, UUID)
    return found


async def _list_account(factory: Callable[[], AsyncSession], user: User) -> None:
    async with factory() as session:
        await session.execute(
            text(
                "INSERT INTO routing_decision_accounts (user_id) VALUES (:id) "
                "ON CONFLICT DO NOTHING"
            ),
            {"id": user.id},
        )
        await session.commit()


async def _decide(
    factory: Callable[[], AsyncSession],
    user: User,
    conversation_id: UUID,
    *steps: RoutingDecision,
    position: int = 0,
) -> UUID:
    """Stores one attempt's decisions on the athlete's turn at `position`."""
    await _list_account(factory, user)
    message_id = await _message_id(factory, conversation_id, position)
    await SqlAlchemyRoutingDecisionRepository(factory).append(
        user.id, conversation_id, message_id, steps
    )
    return message_id


def _decision_fields(turn: dict[str, object]) -> dict[str, object]:
    return {name: turn[name] for name in NO_DECISION}


async def _add_draft(
    factory: Callable[[], AsyncSession],
    user: User,
    conversation_id: UUID,
    draft: SessionDraft = CLIMB,
    *,
    sport_id: str = "climbing",
) -> StoredDraft:
    """A draft made from the conversation's first turn, the athlete's log."""
    async with factory() as session:
        message_id = await session.scalar(
            text(
                "SELECT id FROM chat_messages WHERE conversation_id = :id AND role = 'user' "
                "ORDER BY created_at LIMIT 1"
            ),
            {"id": conversation_id},
        )
    assert isinstance(message_id, UUID)
    return await SqlAlchemySessionDraftRepository(factory, stores=STORES).add(
        user.id,
        conversation_id,
        message_id,
        sport_id,
        draft,
        payload_version=1,
        created_at=NOW,
    )


async def _act(
    factory: Callable[[], AsyncSession], user: User, draft: StoredDraft, *steps: str
) -> None:
    """What the athlete does on the draft's card, through the app's use cases."""
    drafts = SqlAlchemySessionDraftRepository(factory, stores=STORES)
    clock = _Clock()
    feedback = FeedbackRecorder(SqlAlchemyFeedbackEventsRepository(factory), clock=clock)
    for step in steps:
        match step:
            case "edit":
                await edit_draft(
                    user.id,
                    draft.id,
                    {"rpe": "8"},
                    drafts=drafts,
                    sports=default_sport_registry(),
                    feedback=feedback,
                )
            case "confirm":
                await drafts.confirm(user.id, draft.id, confirmed_at=NOW)
            case "discard":
                await discard_draft(
                    user.id, draft.id, drafts=drafts, clock=clock, feedback=feedback
                )
            case "undo":
                await undo_log(user.id, draft.id, drafts=drafts, clock=clock, feedback=feedback)
            case _:
                raise AssertionError(step)


async def _audit(api: _Api) -> list[tuple[str, dict[str, object], str, int | None]]:
    async with api.factory() as session:
        rows = await session.execute(
            text(
                "SELECT route, parameters, outcome, row_count FROM admin_api_reads "
                "WHERE user_id = :user_id ORDER BY created_at, id"
            ),
            {"user_id": api.owner.id},
        )
        return [(row[0], row[1], row[2], row[3]) for row in rows.all()]


async def test_export_returns_only_the_token_owners_conversations_when_both_users_are_allow_listed(
    api: _Api,
) -> None:
    """AC1."""
    other = await _user(api.factory, name="Bob Testowy")
    api.allowed.add(other.id)
    api.admin_emails.append(other.email)
    mine = await _conversation(api.factory, api.owner, ["my squats"])
    theirs = await _conversation(api.factory, other, ["their deadlifts"])

    own = api.client.get(CHATS, params=SINCE, headers=await api.bearer())
    # No parameter names another user.
    asked = api.client.get(
        CHATS, params={**SINCE, "user_id": str(other.id)}, headers=await api.bearer()
    )
    others = api.client.get(CHATS, params=SINCE, headers=await api.bearer(other))

    assert [r.status_code for r in (own, asked, others)] == [200, 200, 200]
    for response in (own, asked):
        assert [c["id"] for c in response.json()["conversations"]] == [str(mine)]
        assert "their deadlifts" not in response.text
    assert [c["id"] for c in others.json()["conversations"]] == [str(theirs)]
    assert "my squats" not in others.text


async def test_owner_not_on_the_allow_list_gets_an_empty_list(api: _Api) -> None:
    """AC2: the read is still audited."""
    await _conversation(api.factory, api.owner, ["my squats"])
    api.allowed.clear()

    response = api.client.get(CHATS, params=SINCE, headers=await api.bearer())

    assert response.status_code == 200
    assert response.json() == {"conversations": [], "truncated": False}
    assert await _audit(api) == [(CHATS, SINCE, "ok", 0)]


async def test_every_exported_text_is_scrubbed(api: _Api) -> None:
    """AC3: the athlete's texts and the app's; the title, a copy of the first message, is not
    returned at all."""
    await _conversation(
        api.factory,
        api.owner,
        ["I am ZANETA, zaneta@example.com", "Hi Żaneta, I noted +48 600 000 123"],
        title="I am ZANETA",
    )

    response = api.client.get(CHATS, params=SINCE, headers=await api.bearer())

    (conversation,) = response.json()["conversations"]
    assert [turn["text"] for turn in conversation["turns"]] == [
        "I am [name], [email]",
        "Hi [name], I noted [phone]",
    ]
    assert "zaneta" not in response.text.casefold()


async def test_a_conversation_comes_back_whole_with_exactly_the_contract_fields(
    api: _Api,
) -> None:
    """Its first turns are older than `since`; the last message is not."""
    conversation_id = await _conversation(
        api.factory,
        api.owner,
        [format_photo_message("my gym's press"), "A leg press."],
        last=datetime(2026, 12, 20, 0, 0, 0, tzinfo=UTC),
    )

    response = api.client.get(CHATS, params=SINCE, headers=await api.bearer())

    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {
        "conversations": [
            {
                "id": str(conversation_id),
                "started_at": "2026-12-19T23:59:58Z",
                "last_message_at": "2026-12-20T00:00:00Z",
                "turns": [
                    {
                        "role": "user",
                        "text": "Photo of a machine",
                        "sports": [],
                        "template_id": None,
                        "template_version": None,
                        "created_at": "2026-12-19T23:59:59Z",
                        "drafts": [],
                        **NO_DECISION,
                    },
                    {
                        "role": "assistant",
                        "text": "A leg press.",
                        "sports": ["gym"],
                        "template_id": "gym.answer",
                        "template_version": 3,
                        "created_at": "2026-12-20T00:00:00Z",
                        "drafts": [],
                        **NO_DECISION,
                    },
                ],
            }
        ],
        "truncated": False,
    }


async def test_a_confirmed_draft_carries_the_proposal_and_the_confirmed_payload(
    api: _Api,
) -> None:
    """#806 AC1: on the athlete's turn it was extracted from."""
    conversation = await _conversation(api.factory, api.owner, ["3 6A and 2 6B", "Nice!"])
    draft = await _add_draft(api.factory, api.owner, conversation)
    await _act(api.factory, api.owner, draft, "edit", "confirm")

    response = api.client.get(CHATS, params=SINCE, headers=await api.bearer())

    (exported,) = response.json()["conversations"]
    assert [turn["drafts"] for turn in exported["turns"]] == [
        [
            {
                "proposed_payload": CLIMB_EXPORTED,
                "confirmed_payload": {**CLIMB_EXPORTED, "rpe": 8},
                "edited": True,
                "discarded": False,
            }
        ],
        [],
    ]
    assert "Europe/Warsaw" not in response.text


@pytest.mark.parametrize(
    ("steps", "edited", "discarded"),
    [
        ([], False, False),
        (["edit"], True, False),
        (["discard"], False, True),
        (["edit", "discard"], True, True),
        (["confirm", "undo"], False, False),
    ],
    ids=["pending", "edited", "discarded", "edited-discarded", "undone"],
)
async def test_an_unconfirmed_draft_carries_the_proposal_only(
    api: _Api, steps: list[str], edited: bool, discarded: bool
) -> None:
    """#806 AC2: a log the athlete took back is no approved label either."""
    conversation = await _conversation(api.factory, api.owner, ["3 6A and 2 6B"])
    draft = await _add_draft(api.factory, api.owner, conversation)
    await _act(api.factory, api.owner, draft, *steps)

    response = api.client.get(CHATS, params=SINCE, headers=await api.bearer())

    assert response.json()["conversations"][0]["turns"][0]["drafts"] == [
        {
            "proposed_payload": CLIMB_EXPORTED,
            "confirmed_payload": None,
            "edited": edited,
            "discarded": discarded,
        }
    ]


async def test_an_edit_before_a_sport_change_does_not_mark_the_new_proposal_edited(
    api: _Api,
) -> None:
    """#806 review: the athlete corrected the old sport's draft, not the one extracted again."""
    conversation = await _conversation(api.factory, api.owner, ["3 6A and 2 6B"])
    draft = await _add_draft(api.factory, api.owner, conversation)
    await _act(api.factory, api.owner, draft, "edit")
    await SqlAlchemySessionDraftRepository(api.factory, stores=STORES).change_sport(
        api.owner.id, draft.id, "climbing", CLIMB, payload_version=1, extends_session_id=None
    )
    headers = await api.bearer()

    def edited() -> bool:
        body = api.client.get(CHATS, params=SINCE, headers=headers).json()
        (exported,) = body["conversations"][0]["turns"][0]["drafts"]
        return bool(exported["edited"])

    assert edited() is False
    events = await SqlAlchemyFeedbackEventsRepository(api.factory).list_for_user(api.owner.id)
    assert [(event.kind, event.draft_id) for event in events] == [("draft_edited", None)]

    await _act(api.factory, api.owner, draft, "edit")
    assert edited() is True


async def test_a_turn_without_a_draft_has_no_drafts(api: _Api) -> None:
    """#806 AC3."""
    await _conversation(api.factory, api.owner, ["how do I warm up?", "Start easy."])

    response = api.client.get(CHATS, params=SINCE, headers=await api.bearer())

    (conversation,) = ApiFieldChats.model_validate_json(response.content).conversations
    assert [turn.drafts for turn in conversation.turns] == [[], []]


async def test_an_email_in_a_note_is_scrubbed_in_both_payloads(api: _Api) -> None:
    """#806 AC4: the owner's name and a string inside the sport's payload too."""
    conversation = await _conversation(api.factory, api.owner, ["3 6A and 2 6B"])
    (climb, *_) = THREE_6A_TWO_6B.to_payload().model_dump(mode="json")["activities"]
    noted = CLIMB.model_copy(
        update={
            "notes": "With Żaneta, write to partner@example.com",
            "payload": {
                "sport": "climbing",
                "activities": [{**climb, "route": {"name": "me@example.com", "crag": None}}],
            },
        }
    )
    draft = await _add_draft(api.factory, api.owner, conversation, noted)
    await _act(api.factory, api.owner, draft, "edit", "confirm")

    response = api.client.get(CHATS, params=SINCE, headers=await api.bearer())

    (exported,) = response.json()["conversations"][0]["turns"][0]["drafts"]
    for name in ("proposed_payload", "confirmed_payload"):
        assert exported[name]["notes"] == "With [name], write to [email]"
        assert exported[name]["payload"]["activities"][0]["route"]["name"] == "[email]"
    assert "@example.com" not in response.text


async def test_two_sports_in_one_message_are_two_drafts_of_its_turn(api: _Api) -> None:
    conversation = await _conversation(api.factory, api.owner, ["3 6A, then a 45 min ride"])
    ride = CLIMB.model_copy(
        update={"payload": {"sport": "cycling", "activities": [{"moving_time_min": 45}]}}
    )
    await _add_draft(api.factory, api.owner, conversation)
    await _add_draft(api.factory, api.owner, conversation, ride, sport_id="cycling")

    response = api.client.get(CHATS, params=SINCE, headers=await api.bearer())

    (turn,) = response.json()["conversations"][0]["turns"]
    assert {d["proposed_payload"]["payload"]["sport"] for d in turn["drafts"]} == {
        "climbing",
        "cycling",
    }


async def test_another_users_drafts_never_appear(api: _Api) -> None:
    other = await _user(api.factory, name="Bob Testowy")
    api.allowed.add(other.id)
    api.admin_emails.append(other.email)
    mine = await _conversation(api.factory, api.owner, ["3 6A and 2 6B"])
    theirs = await _conversation(api.factory, other, ["3 6A and 2 6B"])
    await _add_draft(api.factory, api.owner, mine)
    their_draft = await _add_draft(
        api.factory, other, theirs, CLIMB.model_copy(update={"notes": "their note"})
    )
    await _act(api.factory, other, their_draft, "edit", "confirm")

    own = api.client.get(CHATS, params=SINCE, headers=await api.bearer())
    others = api.client.get(CHATS, params=SINCE, headers=await api.bearer(other))

    (draft,) = own.json()["conversations"][0]["turns"][0]["drafts"]
    assert (draft["confirmed_payload"], draft["edited"]) == (None, False)
    assert "their note" not in own.text
    assert "their note" in others.text


async def test_a_users_drafts_are_read_only_with_their_own_id(api: _Api) -> None:
    """The repository itself: another user's message ID finds nothing."""
    other = await _user(api.factory, name="Bob Testowy")
    draft = await _add_draft(
        api.factory, other, await _conversation(api.factory, other, ["3 6A and 2 6B"])
    )
    repository = SqlAlchemyFieldChatRepository(api.factory)

    assert await repository.list_drafts(api.owner.id, [draft.message_id], limit=10) == []
    (read,) = await repository.list_drafts(other.id, [draft.message_id], limit=10)
    assert read.message_id == draft.message_id


async def test_a_draft_stored_before_the_proposal_was_kept_has_none(api: _Api) -> None:
    conversation = await _conversation(api.factory, api.owner, ["3 6A and 2 6B"])
    draft = await _add_draft(api.factory, api.owner, conversation)
    await _act(api.factory, api.owner, draft, "confirm")
    async with api.factory() as session:
        await session.execute(
            text("UPDATE session_drafts SET proposed_draft = NULL WHERE id = :id"),
            {"id": draft.id},
        )
        await session.commit()

    response = api.client.get(CHATS, params=SINCE, headers=await api.bearer())

    (exported,) = response.json()["conversations"][0]["turns"][0]["drafts"]
    assert exported["proposed_payload"] is None
    assert exported["confirmed_payload"] == CLIMB_EXPORTED


async def test_an_imported_ride_has_no_proposal(api: _Api) -> None:
    """No model proposed it (ADR-0040), so it must not read as a proposal the athlete accepted."""
    ride = PlatformRide(
        provider="intervals_icu",
        external_id="i1",
        occurred_on=date(2026, 12, 20),
        moving_time_s=3600,
    )
    draft = ride_to_draft(ride, "Europe/Warsaw")
    assert draft is not None
    imports = RideImports(
        provider="intervals_icu",
        sport_id="cycling",
        payload_version=2,
        rides=[RideImport(external_id="i1", draft=draft)],
        request="Import rides from Intervals.icu",
        reply=FixedReply(text="Here.", template=TemplateRef("rides_imported", 1)),
    )
    await SqlAlchemyRideImportRepository(api.factory).add_new(api.owner.id, imports, now=NOW)

    response = api.client.get(CHATS, params=SINCE, headers=await api.bearer())

    request, reply = response.json()["conversations"][0]["turns"]
    assert request["drafts"] == [
        {
            "proposed_payload": None,
            "confirmed_payload": None,
            "edited": False,
            "discarded": False,
        }
    ]
    assert reply["drafts"] == []


async def test_a_reply_carries_the_stored_decision_of_the_message_it_answers(api: _Api) -> None:
    """#813 AC1."""
    conversation = await _conversation(
        api.factory, api.owner, ["hi", "Hello.", "log both, my knee hurts", "Logged."]
    )
    await _decide(api.factory, api.owner, conversation, CHITCHAT, NO_PAIN, NO_TOOL)
    await _decide(
        api.factory,
        api.owner,
        conversation,
        _step("router", intent_kind="log_session", sport="gym"),
        _step("router", intent_kind="log_session", sport="climbing"),
        _step("safety", safety_result="pain"),
        _step("tool", tool_name="find_exercise", tool_outcome="success"),
        _step("tool", "failed", tool_name="query_sessions"),
        _step("tool", tool_name="find_exercise", tool_outcome="unsuccessful"),
        position=2,
    )

    response = api.client.get(CHATS, params=SINCE, headers=await api.bearer())

    turns = response.json()["conversations"][0]["turns"]
    assert [_decision_fields(turn) for turn in turns] == [
        NO_DECISION,
        {
            "intents": [{"kind": "chitchat", "sport": None}],
            "safety_result": "no_pain",
            "tool_names": [],
        },
        NO_DECISION,
        {
            "intents": [
                {"kind": "log_session", "sport": "gym"},
                {"kind": "log_session", "sport": "climbing"},
            ],
            "safety_result": "pain",
            "tool_names": ["find_exercise", "query_sessions", "find_exercise"],
        },
    ]


async def test_a_turn_without_a_stored_decision_has_null_decision_fields(api: _Api) -> None:
    """#813 AC2: a message older than the feature, in a chat that went on after it."""
    conversation = await _conversation(api.factory, api.owner, ["old", "Reply.", "new", "Reply."])
    await _decide(api.factory, api.owner, conversation, CHITCHAT, NO_PAIN, NO_TOOL, position=2)

    response = api.client.get(CHATS, params=SINCE, headers=await api.bearer())

    assert response.status_code == 200
    ApiFieldChats.model_validate_json(response.text)
    turns = response.json()["conversations"][0]["turns"]
    assert _decision_fields(turns[1]) == NO_DECISION
    assert turns[3]["intents"] == [{"kind": "chitchat", "sport": None}]


async def test_the_decision_fields_hold_no_tool_argument_or_result(api: _Api) -> None:
    """#813 AC3: a real tool call, stored as the app stores it."""
    argument, result = "SENTINEL-813 argument", "SENTINEL-813 result"
    asked = "how often should I deload?"
    conversation = await _conversation(api.factory, api.owner, [asked, "Every fourth week."])
    await _list_account(api.factory, api.owner)
    message = ChatMessage(
        id=await _message_id(api.factory, conversation),
        conversation_id=conversation,
        role=ChatRole.USER,
        text=asked,
        created_at=NOW,
    )
    chat = InMemoryChatRepository()
    chat.conversations.rows.append(
        (
            api.owner.id,
            Conversation(id=conversation, title="A title", created_at=NOW, last_message_at=NOW),
        )
    )
    chat.rows.append((api.owner.id, message))
    turn = _Turn(
        intents=[Intent(kind="ask_training_question")],
        tool_calls=[("search_knowledge", {"query": argument, "sport": "gym"})],
        passages=[_DELOAD.model_copy(update={"text": result})],
    )
    await turn.run(api.factory, _Athlete(api.owner.id, chat, message))
    assert argument in turn.model_saw
    assert result in turn.model_saw

    response = api.client.get(CHATS, params=SINCE, headers=await api.bearer())

    reply = response.json()["conversations"][0]["turns"][1]
    assert _decision_fields(reply) == {
        "intents": [{"kind": "ask_training_question", "sport": None}],
        "safety_result": "no_pain",
        "tool_names": ["search_knowledge"],
    }
    assert set(reply) == {
        "role",
        "text",
        "sports",
        "template_id",
        "template_version",
        "created_at",
        "drafts",
        *NO_DECISION,
    }
    assert "SENTINEL" not in response.text


async def test_another_users_decisions_are_never_read(api: _Api) -> None:
    """The repository itself: another user's message ID finds nothing (ADR-0039 invariant 2)."""
    other = await _user(api.factory, name="Bob Testowy")
    theirs = await _decide(
        api.factory,
        other,
        await _conversation(api.factory, other, ["hi", "Hello."]),
        CHITCHAT,
        NO_PAIN,
    )
    repository = SqlAlchemyRoutingDecisionRepository(api.factory)
    since = NOW - timedelta(days=14)

    mine = await repository.list_for_messages(api.owner.id, [theirs], active_since=since, limit=10)
    own = await repository.list_for_messages(other.id, [theirs], active_since=since, limit=10)

    assert mine == []
    # The latest step first.
    assert [(row.message_id, row.decision) for row in own] == [
        (theirs, NO_PAIN),
        (theirs, CHITCHAT),
    ]


async def test_decisions_need_current_membership_of_the_routing_allow_list(api: _Api) -> None:
    """The rows are still there: the setting decides, not what the last start left behind."""
    conversation = await _conversation(api.factory, api.owner, ["hi", "Hello."])
    await _decide(api.factory, api.owner, conversation, CHITCHAT, NO_PAIN, NO_TOOL)
    headers = await api.bearer()

    listed = api.client.get(CHATS, params=SINCE, headers=headers).json()
    api.decided.clear()
    removed = api.client.get(CHATS, params=SINCE, headers=headers).json()

    assert listed["conversations"][0]["turns"][1]["safety_result"] == "no_pain"
    reply = removed["conversations"][0]["turns"][1]
    assert (reply["text"], _decision_fields(reply)) == ("Hello.", NO_DECISION)


async def test_decisions_follow_the_retention_window(api: _Api) -> None:
    """Before any purge, at the repository too: the read has its own filter (ADR-0039)."""
    start = NOW - timedelta(days=14)
    older = start - timedelta(seconds=1)
    boundary, expired, continued = [
        await _conversation(api.factory, api.owner, ["hi", "Hello."], last=last)
        for last in (start, older, older)
    ]
    async with api.factory() as session:
        await session.execute(
            text("UPDATE conversations SET last_message_at = :now WHERE id = :id"),
            {"now": NOW, "id": continued},
        )
        await session.commit()
    messages = {
        chat: await _decide(api.factory, api.owner, chat, CHITCHAT, NO_PAIN, NO_TOOL)
        for chat in (boundary, expired, continued)
    }

    rows = await SqlAlchemyRoutingDecisionRepository(api.factory).list_for_messages(
        api.owner.id, list(messages.values()), active_since=start, limit=100
    )
    response = api.client.get(CHATS, params={"since": "2026-01-01"}, headers=await api.bearer())

    assert {row.message_id for row in rows} == {messages[boundary], messages[continued]}
    assert [
        (chat["id"], chat["turns"][1]["safety_result"]) for chat in response.json()["conversations"]
    ] == [(str(continued), "no_pain"), (str(boundary), "no_pain")]


async def test_a_stored_tool_the_app_no_longer_has_is_left_out(api: _Api) -> None:
    """A renamed tool, or one from a release rolled back, must not fail the whole export."""
    conversation = await _conversation(api.factory, api.owner, ["hi", "Hello."])
    message_id = await _decide(
        api.factory,
        api.owner,
        conversation,
        CHITCHAT,
        NO_PAIN,
        _step("tool", tool_name="find_exercise", tool_outcome="success"),
        _step("tool", tool_name="query_sessions", tool_outcome="success"),
    )
    async with api.factory() as session:
        await session.execute(
            text(
                "UPDATE routing_decisions SET tool_name = 'retired_tool' "
                "WHERE message_id = :id AND tool_name = 'find_exercise'"
            ),
            {"id": message_id},
        )
        await session.commit()

    response = api.client.get(CHATS, params=SINCE, headers=await api.bearer())

    assert response.status_code == 200
    assert _decision_fields(response.json()["conversations"][0]["turns"][1]) == {
        "intents": [{"kind": "chitchat", "sport": None}],
        "safety_result": "no_pain",
        "tool_names": ["query_sessions"],
    }


async def test_only_conversations_active_since_the_date_and_inside_retention_are_returned(
    api: _Api,
) -> None:
    """An expired conversation is hidden before the purge has run (ADR-0021 invariant 3)."""
    retention_start = NOW - timedelta(days=14)
    await _conversation(
        api.factory, api.owner, ["expired"], last=retention_start - timedelta(seconds=1)
    )
    await _conversation(api.factory, api.owner, ["oldest kept"], last=retention_start)
    await _conversation(api.factory, api.owner, ["newest"], last=NOW)
    headers = await api.bearer()

    def texts(since: str) -> list[str]:
        response = api.client.get(CHATS, params={"since": since}, headers=headers)
        assert response.status_code == 200
        return [c["turns"][0]["text"] for c in response.json()["conversations"]]

    assert texts("2026-01-01") == ["newest", "oldest kept"]
    assert texts("2026-12-10") == ["newest"]
    assert texts("2026-12-24") == []


async def test_the_caps_hold_in_sql(api: _Api) -> None:
    """A conversation with no message yet neither shows nor takes a place under the cap."""
    await _conversation(api.factory, api.owner, [], last=NOW)
    ids = [
        await _conversation(api.factory, api.owner, ["hi"], last=NOW - timedelta(minutes=n + 1))
        for n in range(FIELD_MAX_CONVERSATIONS + 1)
    ]
    headers = await api.bearer()

    capped = api.client.get(CHATS, params=SINCE, headers=headers).json()

    assert [c["id"] for c in capped["conversations"]] == [str(i) for i in ids[:-1]]
    assert capped["truncated"] is True

    long = await _conversation(
        api.factory,
        api.owner,
        [f"turn {n}" for n in range(FIELD_MAX_TURNS + 1)],
        last=NOW + timedelta(minutes=1),
    )
    cut = api.client.get(CHATS, params=SINCE, headers=headers).json()

    (conversation,) = cut["conversations"]
    assert conversation["id"] == str(long)
    assert len(conversation["turns"]) == FIELD_MAX_TURNS
    assert conversation["turns"][0]["text"] == "turn 1"
    assert conversation["turns"][-1]["text"] == f"turn {FIELD_MAX_TURNS}"
    assert cut["truncated"] is True


async def test_only_a_live_field_read_token_of_an_active_admin_is_accepted(api: _Api) -> None:
    await _conversation(api.factory, api.owner, ["my squats"])
    headers = await api.bearer()

    def status(sent: dict[str, str], **query: str) -> int:
        response = api.client.get(CHATS, params={**SINCE, **query}, headers=sent)
        assert "my squats" not in response.text or response.status_code == 200
        return response.status_code

    assert status(headers) == 200
    assert status(await api.bearer(scope=TokenScope.OPS_READ)) == 403
    assert status(await api.bearer(scope=TokenScope.KNOWLEDGE)) == 403
    assert status({}) == 401
    assert status(headers, token="anything") == 400

    revoked = await api.issuer.issue(api.owner.id, days=5, scopes=[TokenScope.FIELD_READ])
    await api.issuer.revoke(api.owner.id, revoked.token.id)
    assert status({"Authorization": f"Bearer {revoked.secret}"}) == 401

    expiring = await api.bearer(days=1)
    api.clock.at = NOW + timedelta(days=2)
    assert status(expiring) == 401
    assert status(headers) == 200

    api.admin_emails.clear()
    assert status(headers) == 403
    api.admin_emails.append(api.owner.email)
    async with api.factory() as session:
        await session.execute(
            text("UPDATE users SET status = 'disabled' WHERE id = :id"), {"id": api.owner.id}
        )
        await session.commit()
    assert status(headers) == 403


async def test_a_session_cookie_alone_is_refused(api: _Api) -> None:
    session = await SqlAlchemySessionsRepository(api.factory).create(
        NewSession(user_id=api.owner.id, expires_at=NOW + timedelta(days=1))
    )
    api.client.cookies.set(SESSION_COOKIE_NAME, str(session.id))

    response = api.client.get(CHATS, params=SINCE)

    assert response.status_code == 401
    assert response.json() == {"detail": "Not authenticated."}


@pytest.mark.parametrize(
    "since",
    [None, "", "yesterday", "2026-13-01", "20261220", "1766188800", "2026-12-20T00:00:00Z"],
    ids=["missing", "empty", "word", "month-13", "compact", "epoch", "datetime"],
)
async def test_a_bad_since_is_422_and_audited_as_refused_without_its_value(
    api: _Api, since: str | None
) -> None:
    params = {} if since is None else {"since": since}

    response = api.client.get(CHATS, params=params, headers=await api.bearer())

    assert response.status_code == 422
    assert await _audit(api) == [(CHATS, {}, "refused", None)]


async def test_audit_row_holds_no_chat_text(api: _Api) -> None:
    """AC4: one row, with the date asked for and how many conversations came back."""
    conversation = await _conversation(api.factory, api.owner, [SENTINEL, REPLY_SENTINEL])
    await _add_draft(
        api.factory, api.owner, conversation, CLIMB.model_copy(update={"notes": NOTE_SENTINEL})
    )

    response = api.client.get(CHATS, params={**SINCE, "note": SENTINEL}, headers=await api.bearer())

    assert SENTINEL in response.text
    assert NOTE_SENTINEL in response.text
    assert await _audit(api) == [(CHATS, SINCE, "ok", 1)]
    async with api.factory() as session:
        row = await session.scalar(
            text("SELECT to_jsonb(r)::text FROM admin_api_reads r WHERE user_id = :user_id"),
            {"user_id": api.owner.id},
        )
    assert "SENTINEL" not in str(row)


@pytest.fixture
async def committed_owner() -> AsyncIterator[tuple[User, str]]:
    """An admin with a chat, a draft and a `field:read` token, committed because `create_app`
    opens its own engine and reads the real clock; deleting the user cascades to the rest."""
    engine = build_engine(str(Settings().database_url))
    factory = build_session_factory(engine)
    user = await _user(factory)
    try:
        conversation = await _conversation(
            factory, user, [SENTINEL, REPLY_SENTINEL], last=UtcClock().now()
        )
        await _add_draft(
            factory, user, conversation, CLIMB.model_copy(update={"notes": NOTE_SENTINEL})
        )
        issued = await AdminTokens(
            tokens=SqlAlchemyAdminTokensRepository(factory), clock=UtcClock()
        ).issue(user.id, days=1, scopes=[TokenScope.FIELD_READ])
        yield user, issued.secret
    finally:
        await SqlAlchemyUsersRepository(factory).delete(user.id)
        await engine.dispose()


@contextmanager
def _chat_read_fails_quoting_a_message(user: User) -> Iterator[None]:
    """PostgreSQL itself refuses the chat read, and its error quotes the stored text, as a
    driver error can: the worst case for a log line and a span."""

    def refuse(
        conn: object, cursor: object, statement: str, params: object, context: object, many: bool
    ) -> tuple[str, object]:
        if "chat_messages" not in statement:
            return statement, params
        # The statement is a span attribute itself, so it names the user, not the text.
        return f"SELECT CAST(text AS integer) FROM chat_messages WHERE user_id = '{user.id}'", {}

    event.listen(Engine, "before_cursor_execute", refuse, retval=True)
    try:
        yield
    finally:
        event.remove(Engine, "before_cursor_execute", refuse)


def _span_text(span: ReadableSpan) -> str:
    return json.dumps(
        [
            span.name,
            span.status.description,
            dict(span.attributes or {}),
            [[e.name, dict(e.attributes or {})] for e in span.events],
        ],
        default=str,
    )


async def test_no_log_line_or_span_attribute_contains_chat_text(
    committed_owner: tuple[User, str], log_lines: io.StringIO
) -> None:
    """AC4, through the real composition root: production's JSON logs at DEBUG, the most the app
    can be set to write, and the spans as its scrubbing exporter sends them."""
    user, token = committed_owner
    configure_logging(Settings(log_format="json", log_level="DEBUG"), stream=log_lines)
    exporter = InMemorySpanExporter()
    settings = Settings(
        otel_enabled=True,
        otel_exporter_otlp_endpoint=UNREACHABLE_ENDPOINT,
        admin_emails=[user.email],
        field_export_user_ids=[user.id],
    )
    client = TestClient(
        create_app(settings, span_exporter=exporter, metric_reader=InMemoryMetricReader())
    )
    since = (UtcClock().now() - timedelta(days=2)).date().isoformat()
    headers = {"Authorization": f"Bearer {token}"}

    served = client.get(CHATS, params={"since": since}, headers=headers)
    with _chat_read_fails_quoting_a_message(user), pytest.raises(DBAPIError) as failure:
        client.get(CHATS, params={"since": since}, headers=headers)
    # What Uvicorn writes for an error that escapes the app.
    logging.getLogger("uvicorn.error").error(
        "Exception in ASGI application\n", exc_info=failure.value
    )

    # Both reads really carried the text.
    assert served.status_code == 200
    assert SENTINEL in served.text
    assert REPLY_SENTINEL in served.text
    assert NOTE_SENTINEL in served.text
    assert "SENTINEL-805" in str(failure.value)

    lines = [json.loads(line) for line in log_lines.getvalue().splitlines()]
    access = [line for line in lines if line["logger"] == "ai_trainer.access"]
    assert [(line["route"], line["status"]) for line in access] == [(CHATS, 200), (CHATS, 500)]
    assert [line["exc_type"] for line in lines if line["logger"] == "uvicorn.error"]
    assert "SENTINEL" not in log_lines.getvalue()

    spans = _finished(exporter)
    exported = [_span_text(span) for span in spans]
    assert any("chat_messages" in span for span in exported), exported
    assert any(not span.status.is_ok for span in spans)
    for span in exported:
        assert "SENTINEL" not in span


def test_field_api_is_get_only_and_in_the_openapi_schema() -> None:
    """AC5."""
    app = create_app(Settings())

    paths = {
        path: set(methods)
        for path, methods in app.openapi()["paths"].items()
        if path.startswith("/api/admin/field")
    }

    assert paths == {CHATS: {"get"}}
    turn = app.openapi()["components"]["schemas"]["ApiFieldTurn"]
    assert set(NO_DECISION) <= set(turn["properties"])
    client = TestClient(app)
    assert client.get(CHATS, params=SINCE).status_code == 401
    assert client.post(CHATS, params=SINCE).status_code == 405
