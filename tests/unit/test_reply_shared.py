"""The reply context carries the athlete's limits from their profile (PRD 0013 B46, ADR-0028
Consequences, ticket #629), read for the acting user only; `plan_reply` and `stream_reply_part`
pass `answer_follows` when an answer part runs in the same turn (#1005)."""

from collections.abc import AsyncGenerator
from uuid import uuid4

import pytest

from ai_trainer.application.ports.conversation import ReplyContext
from ai_trainer.application.ports.llm_gateway import LlmStreamEvent
from ai_trainer.application.reply.parts import AskedAbout, ReplyPart, plan_reply
from ai_trainer.application.reply.shared import (
    Answer,
    ReplyChunk,
    reply_context,
    stream_reply_part,
)
from ai_trainer.domain.athlete_profile import AthleteProfile
from ai_trainer.domain.chat import ChatRole
from ai_trainer.domain.conversation import Intent
from tests.chat_support import (
    FROZEN_NOW,
    InMemoryChatRepository,
    InMemoryProfile,
    ScriptedConversation,
    reply_services,
)


async def test_reply_context_reads_the_athletes_limits() -> None:
    chat, user_id, other = InMemoryChatRepository(), uuid4(), uuid4()
    message = await chat.add(
        user_id, await chat.conversation_of(user_id), ChatRole.USER, "Bench?", FROZEN_NOW
    )
    profile = InMemoryProfile(
        profiles={
            user_id: AthleteProfile(limits="sore left shoulder"),
            other: AthleteProfile(limits="someone else's knee"),
        }
    )

    context = await reply_context(
        user_id, message, "Europe/Warsaw", reply_services(chat, profile=profile)
    )

    assert context.limits == "sore left shoulder"


async def test_reply_context_without_profile_has_no_limits() -> None:
    chat, user_id = InMemoryChatRepository(), uuid4()
    message = await chat.add(
        user_id, await chat.conversation_of(user_id), ChatRole.USER, "Bench?", FROZEN_NOW
    )

    context = await reply_context(user_id, message, "Europe/Warsaw", reply_services(chat))

    assert context.limits is None


def _context(message: str = "My shoulder hurts, how do I warm up?") -> ReplyContext:
    return ReplyContext(
        user_id=uuid4(),
        conversation_id=uuid4(),
        message=message,
        history=[],
        athlete_sports=["gym"],
        goals=[],
        now=FROZEN_NOW,
        timezone="Europe/Warsaw",
    )


def test_plan_reply_sets_answer_follows_for_chitchat_with_answer() -> None:
    intents = [
        Intent(kind="wellbeing_or_injury"),
        Intent(kind="ask_training_question"),
    ]

    parts = plan_reply(
        intents,
        frozenset({"gym"}),
        answering=frozenset({"gym"}),
        asked=AskedAbout(sport="gym"),
    )

    assert parts == [
        ReplyPart("chitchat", (), answer_follows=True),
        ReplyPart("answer", ("gym",)),
    ]


def test_plan_reply_orders_safety_chitchat_before_answer_with_boundary_flag() -> None:
    intents = [
        Intent(kind="ask_training_question"),
        Intent(kind="wellbeing_or_injury"),
    ]

    parts = plan_reply(
        intents,
        frozenset({"gym"}),
        answering=frozenset({"gym"}),
        asked=AskedAbout(sport="gym"),
    )

    assert parts == [
        ReplyPart("chitchat", (), answer_follows=True),
        ReplyPart("answer", ("gym",)),
    ]


def test_plan_reply_leaves_answer_follows_false_without_answer() -> None:
    parts = plan_reply(
        [Intent(kind="wellbeing_or_injury")],
        frozenset({"gym"}),
        answering=frozenset({"gym"}),
        asked=AskedAbout(sport="gym"),
    )

    assert parts == [ReplyPart("chitchat", (), answer_follows=False)]


@pytest.mark.parametrize("sport", ["climbing", None])
def test_plan_reply_sends_a_plan_question_to_the_plan_specialist_after_safety(
    sport: str | None,
) -> None:
    """Neither a sport nor that sport's own answer template is needed (ticket #1087)."""
    parts = plan_reply(
        [Intent(kind="ask_training_question"), Intent(kind="wellbeing_or_injury")],
        frozenset({"gym"}),
        answering=frozenset({"gym"}),
        asked=AskedAbout(sport=sport, plan=True),
    )

    assert parts == [
        ReplyPart("chitchat", (), answer_follows=True),
        ReplyPart("plan_answer", (sport,) if sport else ()),
    ]


async def test_stream_reply_part_forwards_answer_follows_to_chitchat() -> None:
    seen: list[bool] = []

    class RecordingConversation(ScriptedConversation):
        async def stream_chitchat(
            self, context: ReplyContext, *, answer_follows: bool = False
        ) -> AsyncGenerator[LlmStreamEvent]:
            seen.append(answer_follows)
            async for event in super().stream_chitchat(context):
                yield event

    conversation = RecordingConversation(chunks=["Please see a physio."])
    services = reply_services(InMemoryChatRepository(), conversation=conversation)

    events = [
        event
        async for event in stream_reply_part(
            _context(), ReplyPart("chitchat", (), answer_follows=True), services
        )
    ]

    assert seen == [True]
    assert [e.text for e in events if isinstance(e, ReplyChunk)] == ["Please see a physio."]
    assert isinstance(events[-1], Answer)
