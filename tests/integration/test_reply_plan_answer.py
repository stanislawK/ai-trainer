"""A question about the athlete's own plan, from routing to the saved reply (PRD 0019 B8, B58,
ticket #1087): the real conversation, gateway, MCP server, identity hook and plans repository, with
a scripted model. What the tools hand the model is what the reply can be built from."""

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic_ai.messages import ModelMessage, ModelRequest, ToolReturnPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.plans_repository import SqlAlchemyPlansRepository
from ai_trainer.application.active_plan import ActivePlanReader
from ai_trainer.application.knowledge_search import KnowledgeSearch
from ai_trainer.application.reply import ReplyDone, start_reply
from ai_trainer.application.training_history import TrainingHistory
from ai_trainer.domain.chat import ChatMessage, ChatRole
from ai_trainer.domain.conversation import Intent
from ai_trainer.domain.knowledge import EvidenceTier, SourceLanguage, SourceType
from ai_trainer.domain.knowledge_document import PageLocator
from ai_trainer.domain.knowledge_search import CitedSource, KnowledgeHit
from ai_trainer.domain.plans import NewPlanDraft, PlanBase, TrainingPlan
from ai_trainer.domain.sports.registry import default_sport_registry
from ai_trainer.llm.conversation import LlmConversation, build_prompt_registry
from ai_trainer.llm.gateway import OpenRouterGateway
from ai_trainer.mcp.citations import cited_sources
from ai_trainer.mcp.server import build_mcp_server
from ai_trainer.mcp.toolset import build_toolset
from tests.chat_support import (
    FROZEN_NOW,
    InMemoryChatRepository,
    InMemoryProfile,
    ScriptedFastRouter,
    ScriptedQuestionSport,
    ScriptedSafetyScreen,
    reply_services,
)
from tests.integration.test_mcp_query_sessions import _user
from tests.mcp_support import (
    EMBEDDING_MODEL,
    FixedPassages,
    NoSessions,
    QueryEmbeddings,
    no_exercise_tools,
)
from tests.plan_support import explained_plan
from tests.unit.test_llm_gateway import FakeLlmCallsRepository, _settings

SessionFactory = Callable[[], AsyncSession]
_PROMPTS = Path(__file__).parents[2] / "src" / "ai_trainer" / "llm" / "prompts"
_MODEL = "z-ai/glm-5.3-flash"
_TUESDAY = datetime(2027, 1, 5, 9, 0, tzinfo=UTC)
_REST = KnowledgeHit(
    chunk_id=uuid4(),
    text="Rest 48 hours between hard sessions for the same muscles.",
    heading_path=(),
    language=SourceLanguage.EN,
    source_id=uuid4(),
    title="Recovery between strength sessions",
    author=None,
    evidence_tier=EvidenceTier.PEER_REVIEWED,
    source_type=SourceType.RESEARCH_PAPER,
    source_url=None,
    attribution=None,
    locator=PageLocator(page=4),
    exercise_id=None,
)
type _Call = tuple[str, dict[str, Any]]
_READ_PLAN: _Call = ("get_active_plan", {"sport": "gym", "day": "2027-01-05"})
_SEARCH: _Call = ("search_knowledge", {"query": "rest between sessions", "sport": "gym"})
_CITE: _Call = ("cite_sources", {"chunk_ids": [str(_REST.chunk_id)]})


@dataclass(frozen=True)
class _Clock:
    def now(self) -> datetime:
        return _TUESDAY


@dataclass
class _Turn:
    messages: Sequence[ChatMessage]
    returned: list[dict[str, Any]] = field(default_factory=list)
    offered: set[str] = field(default_factory=set)
    instructions: str = ""


async def _confirmed(
    factory: SessionFactory, user_id: UUID, sport_id: str, title: str, base: TrainingPlan | None
) -> TrainingPlan:
    plans = SqlAlchemyPlansRepository(factory)
    draft = await plans.save_draft(
        user_id,
        NewPlanDraft(
            sport_id=sport_id,
            kind="create" if base is None else "adjust",
            base=None if base is None else PlanBase(plan_id=base.id, version=base.version),
            proposal=explained_plan(title),
        ),
        when=_TUESDAY,
    )
    return await plans.confirm_draft(user_id, draft.id, when=_TUESDAY)


async def _ask(
    factory: SessionFactory,
    user_id: UUID,
    question: str,
    *tool_calls: _Call,
    asked: ScriptedQuestionSport,
    say: str = "Thursday keeps hard days apart.",
    pain: bool = False,
) -> _Turn:
    sports = default_sport_registry()
    server = build_mcp_server(
        TrainingHistory(NoSessions(), sports, NoSessions()),
        *no_exercise_tools(),
        knowledge=KnowledgeSearch(
            embeddings=QueryEmbeddings(),
            repository=FixedPassages([_REST]),
            sports=sports,
            embedding_model=EMBEDDING_MODEL,
            depth=20,
        ),
        plans=ActivePlanReader(SqlAlchemyPlansRepository(factory), sports),
    )
    gateway = OpenRouterGateway(
        _settings(),
        FakeLlmCallsRepository(),
        toolset=build_toolset(server),
        citations=cited_sources,
    )
    conversation = LlmConversation(
        registry=build_prompt_registry(_PROMPTS, sports),
        gateway=gateway,
        sports=sports,
        router_model=_MODEL,
        chitchat_model=_MODEL,
        answer_model=_MODEL,
        extract_model=_MODEL,
        history_turns=10,
    )
    turn = _Turn(messages=())

    async def script(messages: list[ModelMessage], info: AgentInfo) -> Any:
        turn.offered = {tool.name for tool in info.function_tools}
        turn.instructions = info.instructions or ""
        turn.returned = [
            dict(part.content)
            for message in messages
            if isinstance(message, ModelRequest)
            for part in message.parts
            if isinstance(part, ToolReturnPart) and isinstance(part.content, dict)
        ]
        if len(turn.returned) < len(tool_calls):
            name, args = tool_calls[len(turn.returned)]
            yield {0: DeltaToolCall(name=name, json_args=json.dumps(args))}
            return
        yield say

    chat = InMemoryChatRepository()
    message = await chat.add(
        user_id, await chat.conversation_of(user_id), ChatRole.USER, question, FROZEN_NOW
    )
    services = replace(
        reply_services(
            chat,
            profile=InMemoryProfile(sports={user_id: ["gym", "climbing"]}),
            fast_router=ScriptedFastRouter(intents=[Intent(kind="ask_training_question")]),
            question_sport=asked,
            safety_screen=ScriptedSafetyScreen(pain=pain),
            clock=_Clock(),
        ),
        conversation=conversation,
        sports=sports,
    )
    model = FunctionModel(stream_function=script)
    with gateway.tool_agent.override(model=model), gateway.agent.override(model=model):
        stream = await start_reply(user_id, message.id, timezone="Europe/Warsaw", services=services)
        events = [event async for event in stream]
    done = events[-1]
    assert isinstance(done, ReplyDone), done
    turn.messages = done.messages
    return turn


# AC 1
async def test_a_rest_day_question_reads_the_active_plan_and_saves_its_sources(
    db_session_factory: SessionFactory,
) -> None:
    alice = await _user(db_session_factory, f"plan-answer-{uuid4()}")
    first = await _confirmed(db_session_factory, alice, "gym", "Archived gym plan", None)
    await _confirmed(db_session_factory, alice, "gym", "Gym base two", first)
    await _confirmed(db_session_factory, alice, "climbing", "Climbing base", None)

    turn = await _ask(
        db_session_factory,
        alice,
        "Why is Thursday a rest day?",
        _READ_PLAN,
        _SEARCH,
        _CITE,
        asked=ScriptedQuestionSport(sport="gym", about_plan=True),
    )

    (reply,) = turn.messages
    assert (reply.template_id, reply.text) == ("plan.answer", "Thursday keeps hard days apart.")
    assert reply.sports == ("gym",)
    assert reply.sources == (CitedSource.of(_REST),)
    (plan,) = turn.returned[0]["data"]["plans"]
    assert (plan["title"], plan["version"]) == ("Gym base two", 2)
    days = {day["weekday"]: day for day in plan["week"]["days"]}
    assert (days["Thursday"]["date"], days["Thursday"]["rest"]) == ("2027-01-07", True)
    assert (days["Tuesday"]["rest"], days["Saturday"]["rest"]) == (False, False)
    assert days["Tuesday"]["sessions"][0]["claims"][0]["source"] == "Strength twice a week"
    assert "Archived" not in str(turn.returned)


async def test_a_plan_question_with_no_sport_reads_every_active_plan(
    db_session_factory: SessionFactory,
) -> None:
    alice = await _user(db_session_factory, f"plan-answer-{uuid4()}")
    await _confirmed(db_session_factory, alice, "gym", "Gym base", None)
    await _confirmed(db_session_factory, alice, "climbing", "Climbing base", None)

    turn = await _ask(
        db_session_factory,
        alice,
        "Why is Thursday a rest day?",
        ("get_active_plan", {"day": "2027-01-05"}),
        _SEARCH,
        _CITE,
        asked=ScriptedQuestionSport(about_plan=True),
    )

    titles = {plan["title"] for plan in turn.returned[0]["data"]["plans"]}
    assert titles == {"Gym base", "Climbing base"}
    (reply,) = turn.messages
    assert (reply.template_id, reply.sports) == ("plan.answer", ())
    assert reply.sources == (CitedSource.of(_REST),)


@pytest.mark.parametrize(
    ("about_plan", "template_id", "offered"),
    [
        (True, "plan.answer", {"get_active_plan", "search_knowledge", "cite_sources"}),
        (
            False,
            "gym.answer",
            {
                "query_sessions",
                "find_exercise",
                "exercise_history",
                "search_knowledge",
                "cite_sources",
            },
        ),
    ],
)
async def test_each_specialist_is_offered_only_its_own_tools(
    db_session_factory: SessionFactory, about_plan: bool, template_id: str, offered: set[str]
) -> None:
    """`gym.answer` is never offered `get_active_plan` (ADR-0008 amendment 2027-01-01)."""
    alice = await _user(db_session_factory, f"plan-answer-{uuid4()}")

    turn = await _ask(
        db_session_factory,
        alice,
        "Why rest?",
        asked=ScriptedQuestionSport(sport="gym", about_plan=about_plan),
    )

    assert turn.messages[0].template_id == template_id
    assert turn.offered == offered


async def test_pain_with_a_plan_question_is_answered_first(
    db_session_factory: SessionFactory,
) -> None:
    alice = await _user(db_session_factory, f"plan-answer-{uuid4()}")

    turn = await _ask(
        db_session_factory,
        alice,
        "My elbow hurts, why is Thursday a climbing day?",
        asked=ScriptedQuestionSport(sport="climbing", about_plan=True),
        pain=True,
    )

    assert [message.template_id for message in turn.messages] == ["chitchat", "plan.answer"]
