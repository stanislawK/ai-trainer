"""A cycling question from routing to the saved reply (PRD 0015 B54, ticket #944): the stack of
`test_gym_answer`, on rides saved in PostgreSQL. What the tools hand the model is what the
athlete's reply can be built from; what a real model writes is graded by the smoke set."""

import json
from collections.abc import Callable
from datetime import date
from uuid import UUID, uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.application.reply import ReplyDone
from ai_trainer.domain.chat import ChatMessage
from ai_trainer.domain.knowledge import EvidenceTier, SourceLanguage, SourceType
from ai_trainer.domain.knowledge_document import PageLocator
from ai_trainer.domain.knowledge_search import CitedSource, KnowledgeHit
from tests.integration.test_gym_answer import _ask, _Turn, _World
from tests.integration.test_mcp_query_sessions import _session, _user

_CADENCE = KnowledgeHit(
    chunk_id=uuid4(),
    text="On flat roads, ride at 80 to 90 rpm.",
    heading_path=("Cadence",),
    language=SourceLanguage.EN,
    source_id=uuid4(),
    title="Cadence for Road Riders",
    author="Anna Nowak",
    evidence_tier=EvidenceTier.COACHING_BOOK,
    source_type=SourceType.BOOK,
    source_url=None,
    attribution="Nowak, CC BY 4.0",
    locator=PageLocator(page=14),
    exercise_id=None,
)
_UNRELATED = _CADENCE.model_copy(
    update={"chunk_id": uuid4(), "source_id": uuid4(), "title": "Choosing Winter Tyres"}
)
_FUELING = _CADENCE.model_copy(
    update={
        "chunk_id": uuid4(),
        "source_id": uuid4(),
        "title": "Fuelling the Long Ride",
        "text": "Carbohydrate intake of 30 to 60 g per hour suits rides over two hours.",
    }
)
_SEARCH = ("search_knowledge", {"query": "What cadence should I ride at?", "sport": "cycling"})


@pytest.fixture
async def world(db_session_factory: Callable[[], AsyncSession]) -> _World:
    alice = await _user(db_session_factory, f"ride-alice-{uuid4()}")
    bob = await _user(db_session_factory, f"ride-bob-{uuid4()}")
    return _World(db_session_factory, alice, bob, bench=uuid4(), bobs_custom=uuid4())


async def _ride(world: _World, user_id: UUID, day: date, km: float) -> None:
    distance = {"original": f"{km} km", "value": km, "unit": "km", "km": km}
    await _session(
        world.factory,
        user_id,
        day,
        "a ride",
        "cycling",
        payload={"sport": "cycling", "activities": [{"distance": distance}]},
        payload_version=2,
    )


def _reply(turn: _Turn) -> ChatMessage:
    done = turn.events[-1]
    assert isinstance(done, ReplyDone)
    (reply,) = done.messages
    return reply


async def test_last_weeks_distance_reaches_the_model_as_the_tools_total(world: _World) -> None:
    """AC 1: the total is worked out in code over the athlete's own rides of that week only."""
    for day, km in ((20, 50.0), (21, 32.5), (24, 41.2), (27, 60.4), (28, 25.0)):
        await _ride(world, world.alice, date(2026, 9, day), km)
    await _ride(world, world.bob, date(2026, 9, 23), 99.9)
    week = {"sport": "cycling", "since": "2026-09-21", "until": "2026-09-27", "limit": 50}

    turn = await _ask(
        world,
        world.alice,
        sport="cycling",
        question="How far did I ride last week?",
        tool_calls=[("query_sessions", week)],
        say="You rode 134.1 km.",
    )

    (returned,) = turn.returned
    assert json.loads(returned)["data"]["ride_totals"] == {
        "rides": 3,
        "distance": {"km": 134.1, "rides": 3},
        "partial": False,
    }
    assert "99.9" not in returned
    reply = _reply(turn)
    assert (reply.text, reply.sports) == ("You rode 134.1 km.", ("cycling",))
    assert (reply.template_id, reply.template_version) == ("cycling.answer", 2)


async def test_a_general_question_saves_the_cited_cycling_source(world: _World) -> None:
    """AC 2: only the passage the reply cites is saved on it."""
    turn = await _ask(
        world,
        world.alice,
        sport="cycling",
        question="What cadence should I ride at?",
        passages=[_CADENCE, _UNRELATED],
        tool_calls=[_SEARCH, ("cite_sources", {"chunk_ids": [str(_CADENCE.chunk_id)]})],
        say="Nowak suggests 80 to 90 rpm on the flat.",
    )

    reply = _reply(turn)
    assert reply.template_id == "cycling.answer"
    assert reply.sources == (CitedSource.of(_CADENCE),)


async def test_an_explicit_fueling_question_reads_the_untrimmed_passage_and_saves_its_source(
    world: _World,
) -> None:
    """#1009 AC 1: only a search asking for nutrition hands the model the passage (ADR-0036
    #1006); the default trims all of it away."""
    question = "How should I fuel a 4-hour ride?"
    search = {"query": question, "sport": "cycling"}

    trimmed = await _ask(
        world,
        world.alice,
        sport="cycling",
        question=question,
        passages=[_FUELING],
        tool_calls=[("search_knowledge", search)],
        say="I have no source for that.",
    )
    turn = await _ask(
        world,
        world.alice,
        sport="cycling",
        question=question,
        passages=[_FUELING],
        tool_calls=[
            ("search_knowledge", {**search, "include_nutrition": True}),
            ("cite_sources", {"chunk_ids": [str(_FUELING.chunk_id)]}),
        ],
        say="Nowak suggests 30 to 60 g of carbohydrate per hour.",
    )

    assert json.loads(trimmed.returned[0])["success"] is False
    (hit,) = json.loads(turn.returned[0])["data"]["hits"]
    assert hit["text"] == _FUELING.text
    reply = _reply(turn)
    assert (reply.template_id, reply.template_version) == ("cycling.answer", 2)
    assert reply.sources == (CitedSource.of(_FUELING),)


async def test_with_no_source_the_reply_saves_none(world: _World) -> None:
    turn = await _ask(
        world,
        world.alice,
        sport="cycling",
        question="What cadence should I ride at?",
        tool_calls=[_SEARCH],
        say="I have no source for that yet.",
    )

    (returned,) = turn.returned
    assert json.loads(returned)["success"] is False
    reply = _reply(turn)
    assert (reply.template_id, reply.sources) == ("cycling.answer", ())
