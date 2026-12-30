"""How a question reaches a sport's answer specialist (PRD 0011 B40, G3, ADR-0008 amendment at
#421's plan gate): Jev names the sport, an athlete's only sport stands in when it can't, and
otherwise the question gets "not yet", with no guess and no card."""

import asyncio
import contextlib
from collections.abc import Sequence
from dataclasses import dataclass, field
from uuid import UUID, uuid4

from ai_trainer.application.ports.conversation import Extraction, ReplyContext
from ai_trainer.application.reply import (
    PART_BREAK,
    ReplyChunk,
    ReplyDone,
    ReplyEvent,
    ReplyFailed,
    start_reply,
)
from ai_trainer.domain.chat import ChatMessage, ChatRole
from ai_trainer.domain.conversation import Intent, IntentKind
from ai_trainer.domain.knowledge import EvidenceTier, SourceType
from ai_trainer.domain.knowledge_document import PageLocator
from ai_trainer.domain.knowledge_search import CitedSource
from ai_trainer.domain.llm_calls import LlmCallOutcome
from ai_trainer.domain.venues import Venue
from tests.chat_support import (
    FROZEN_NOW,
    NOT_YET_TEXT,
    InMemoryChatRepository,
    InMemoryProfile,
    ScriptedConversation,
    ScriptedQuestionSport,
    reply_services,
)

_ANSWER = "Your bench is 45 kg."
_ASK = [Intent(kind="ask_training_question")]


async def _reply(
    text: str,
    intents: list[Intent],
    *,
    picked: str | None = None,
    sports: list[str] | None = None,
    conversation: ScriptedConversation | None = None,
    question_sport: ScriptedQuestionSport | None = None,
    chat: InMemoryChatRepository | None = None,
) -> tuple[list[ReplyEvent], ScriptedConversation, ScriptedQuestionSport, UUID, ChatMessage]:
    chat, user_id = chat or InMemoryChatRepository(), uuid4()
    conversation = conversation or ScriptedConversation()
    conversation.intents = [intents]
    question_sport = question_sport or ScriptedQuestionSport(sport=picked)
    message = await chat.add(
        user_id, await chat.conversation_of(user_id), ChatRole.USER, text, FROZEN_NOW
    )
    services = reply_services(
        chat,
        profile=InMemoryProfile(sports={user_id: sports or []}),
        conversation=conversation,
        question_sport=question_sport,
    )
    events = await start_reply(user_id, message.id, timezone="Europe/Warsaw", services=services)
    return [event async for event in events], conversation, question_sport, user_id, message


def _streamed(events: list[ReplyEvent]) -> str:
    return "".join(event.text for event in events if isinstance(event, ReplyChunk))


def _done(events: list[ReplyEvent]) -> ReplyDone:
    assert isinstance(events[-1], ReplyDone)
    return events[-1]


async def test_a_bench_question_streams_from_the_gym_specialist_and_is_saved() -> None:
    events, conversation, asked, user_id, _ = await _reply(
        "How is my bench going?", _ASK, picked="gym"
    )

    assert asked.asked == ["How is my bench going?"]
    assert [sport for _, sport in conversation.answered] == ["gym"]
    assert conversation.answered[0][0].user_id == user_id
    assert conversation.chitchatted == []
    assert [event.text for event in events if isinstance(event, ReplyChunk)] == [
        "Your bench ",
        "is 45 kg.",
    ]
    (reply,) = _done(events).messages
    assert (reply.text, reply.sports) == (_ANSWER, ("gym",))
    assert (reply.template_id, reply.template_version) == ("gym.answer", 1)


async def test_a_report_of_one_exercise_goes_to_the_specialist_too() -> None:
    events, conversation, _, _, _ = await _reply(
        "How is my bench going?", [Intent(kind="request_report")], picked="gym"
    )

    assert [sport for _, sport in conversation.answered] == ["gym"]
    assert _done(events).messages[0].template_id == "gym.answer"


async def test_a_question_and_a_report_in_one_message_share_one_answer() -> None:
    events, conversation, asked, _, _ = await _reply(
        "How often should I deload, and how is my bench?",
        [Intent(kind="ask_training_question"), Intent(kind="request_report")],
        picked="gym",
    )

    assert len(asked.asked) == 1
    assert len(conversation.answered) == 1
    assert len(_done(events).messages) == 1


async def test_a_deload_question_goes_to_the_gym_specialist() -> None:
    _, conversation, _, _, _ = await _reply(
        "How often should I deload?", _ASK, picked="gym", sports=["gym", "climbing"]
    )

    assert [sport for _, sport in conversation.answered] == ["gym"]


async def test_a_climbing_question_gets_not_yet_with_its_sport() -> None:
    events, conversation, _, _, _ = await _reply(
        "How often should I hangboard?", _ASK, picked="climbing", sports=["gym", "climbing"]
    )

    assert conversation.answered == []
    (reply,) = _done(events).messages
    assert (reply.text, reply.sports, reply.template_id) == (
        NOT_YET_TEXT,
        ("climbing",),
        "not_yet",
    )


async def test_a_cycling_question_goes_to_the_cycling_specialist() -> None:
    """Even from an athlete who picked only gym: the question names the sport."""
    events, conversation, _, _, _ = await _reply(
        "What cadence should I ride at?", _ASK, picked="cycling", sports=["gym"]
    )

    assert [sport for _, sport in conversation.answered] == ["cycling"]
    (reply,) = _done(events).messages
    assert (reply.template_id, reply.sports) == ("cycling.answer", ("cycling",))


async def test_a_gym_only_athletes_unplaced_question_goes_to_the_specialist() -> None:
    _, conversation, _, _, _ = await _reply("And last week?", _ASK, sports=["gym"])

    assert [sport for _, sport in conversation.answered] == ["gym"]


async def test_a_question_naming_no_sport_from_a_climbing_athlete_gets_not_yet() -> None:
    events, conversation, _, _, _ = await _reply("And last week?", _ASK, sports=["climbing"])

    assert conversation.answered == []
    (reply,) = _done(events).messages
    assert (reply.template_id, reply.sports) == ("not_yet", ("climbing",))


async def test_a_multi_sport_athletes_unplaced_question_gets_not_yet() -> None:
    events, conversation, _, _, _ = await _reply(
        "How was my week?", _ASK, sports=["gym", "climbing"]
    )

    assert conversation.answered == []
    (reply,) = _done(events).messages
    assert (reply.template_id, reply.sports) == ("not_yet", ())


async def test_a_question_from_an_athlete_with_no_sports_gets_not_yet() -> None:
    events, conversation, _, _, _ = await _reply("And last week?", _ASK, sports=[])

    assert conversation.answered == []
    assert _done(events).messages[0].template_id == "not_yet"


async def test_pain_with_a_gym_question_is_answered_first() -> None:
    events, conversation, _, _, _ = await _reply(
        "My shoulder hurts, how is my bench going?",
        [Intent(kind="wellbeing_or_injury"), Intent(kind="ask_training_question")],
        picked="gym",
    )

    assert len(conversation.chitchatted) == 1
    assert len(conversation.answered) == 1
    assert _streamed(events) == f"Hey! Good to hear from you.{PART_BREAK}{_ANSWER}"
    assert [reply.template_id for reply in _done(events).messages] == ["chitchat", "gym.answer"]


async def test_pain_with_a_cycling_question_is_answered_first() -> None:
    events, _, _, _, _ = await _reply(
        "How far did I ride last week? My knee hurts",
        [Intent(kind="ask_training_question"), Intent(kind="wellbeing_or_injury")],
        picked="cycling",
    )

    assert [reply.template_id for reply in _done(events).messages] == ["chitchat", "cycling.answer"]


async def test_pain_the_router_listed_last_still_comes_before_the_answer() -> None:
    events, _, _, _, _ = await _reply(
        "How is my bench going? My shoulder hurts",
        [Intent(kind="ask_training_question"), Intent(kind="wellbeing_or_injury")],
        picked="gym",
    )

    assert [reply.template_id for reply in _done(events).messages] == ["chitchat", "gym.answer"]


_DELOAD_SOURCE = CitedSource(
    source_id=uuid4(),
    title="Periodization",
    author="Tudor Bompa",
    evidence_tier=EvidenceTier.COACHING_BOOK,
    source_type=SourceType.BOOK,
    attribution=None,
    locator=PageLocator(page=12),
)


async def test_answer_saves_its_cited_sources() -> None:
    """PRD B8, ADR-0036 #428: the sources the reply cited are saved on it, so a reload shows
    them as the stream's end did."""
    chat = InMemoryChatRepository()
    conversation = ScriptedConversation(answer_sources=(_DELOAD_SOURCE,))

    events, _, _, user_id, _ = await _reply(
        "How often should I deload?", _ASK, picked="gym", conversation=conversation, chat=chat
    )

    (reply,) = _done(events).messages
    assert reply.sources == (_DELOAD_SOURCE,)
    (saved,) = await chat.list_replies(user_id, await _asked(chat, user_id))
    assert saved.sources == (_DELOAD_SOURCE,)


async def _asked(chat: InMemoryChatRepository, user_id: UUID) -> ChatMessage:
    return next(m for uid, m in chat.rows if uid == user_id and m.role is ChatRole.USER)


async def test_safety_part_comes_before_a_cited_answer() -> None:
    """G3: pain is answered first, and only the answer part carries the sources."""
    conversation = ScriptedConversation(answer_sources=(_DELOAD_SOURCE,))

    events, _, _, _, _ = await _reply(
        "My knee hurts. How often should I deload?",
        [Intent(kind="ask_training_question"), Intent(kind="wellbeing_or_injury")],
        picked="gym",
        conversation=conversation,
    )

    safety, answer = _done(events).messages
    assert (safety.template_id, safety.sources) == ("chitchat", ())
    assert (answer.template_id, answer.sources) == ("gym.answer", (_DELOAD_SOURCE,))


async def test_a_log_and_a_question_get_a_draft_and_an_answer() -> None:
    events, conversation, _, _, _ = await _reply(
        "Climbed 3 6A, how is my bench going?",
        [Intent(kind="log_session", sport="climbing"), Intent(kind="ask_training_question")],
        picked="gym",
    )

    assert [sport for _, sport in conversation.extracted] == ["climbing"]
    assert [sport for _, sport in conversation.answered] == ["gym"]
    assert len(_done(events).messages) == 2


async def test_a_logs_extraction_starts_before_the_questions_sport_is_read() -> None:
    """G14: a log and a question in one message; the log never waits on Jev."""
    release = asyncio.Event()
    conversation = ScriptedConversation()
    question = ScriptedQuestionSport(sport="gym", answer_after=release)

    replying = asyncio.ensure_future(
        _reply(
            "Climbed 3 6A, how is my bench going?",
            [Intent(kind="log_session", sport="climbing"), Intent(kind="ask_training_question")],
            conversation=conversation,
            question_sport=question,
        )
    )
    started = conversation.extract_started.setdefault("climbing", asyncio.Event())
    await asyncio.wait_for(started.wait(), timeout=1)

    assert question.asked
    assert not replying.done()
    release.set()
    events, _, _, _, _ = await replying
    assert len(_done(events).messages) == 2


@dataclass
class _Stalling(ScriptedConversation):
    """Records each extraction cancelled before it answered."""

    cancelled: list[str] = field(default_factory=list)

    async def extract(
        self,
        context: ReplyContext,
        sport_id: str,
        *,
        recent: Sequence[str] = (),
        answers: Sequence[str] = (),
        may_ask: bool = True,
        gyms: Sequence[Venue] = (),
    ) -> Extraction:
        try:
            return await super().extract(
                context, sport_id, recent=recent, answers=answers, may_ask=may_ask, gyms=gyms
            )
        except asyncio.CancelledError:
            self.cancelled.append(sport_id)
            raise


async def test_a_reader_who_leaves_while_the_sport_is_read_cancels_the_extraction() -> None:
    conversation = _Stalling(extract_waits={"climbing": asyncio.Event()})
    question = ScriptedQuestionSport(sport="gym", answer_after=asyncio.Event())

    replying = asyncio.ensure_future(
        _reply(
            "Climbed 3 6A, how is my bench going?",
            [Intent(kind="log_session", sport="climbing"), Intent(kind="ask_training_question")],
            conversation=conversation,
            question_sport=question,
        )
    )
    started = conversation.extract_started.setdefault("climbing", asyncio.Event())
    await asyncio.wait_for(started.wait(), timeout=1)
    replying.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await replying
    await asyncio.sleep(0)

    assert conversation.cancelled == ["climbing"]


async def test_a_log_turn_never_asks_which_sport_a_question_is_about() -> None:
    """G14: a log pays for no question it doesn't hold."""
    _, _, asked, _, _ = await _reply(
        "Climbed 3 6A", [Intent(kind="log_session", sport="climbing")], picked="gym"
    )

    assert asked.asked == []


async def test_a_plan_request_never_asks_either() -> None:
    kind: IntentKind = "request_plan"
    events, _, asked, _, _ = await _reply("Plan my week", [Intent(kind=kind)], picked="gym")

    assert asked.asked == []
    assert _done(events).messages[0].template_id == "not_yet"


async def test_a_failed_answer_ends_the_reply_and_saves_nothing() -> None:
    conversation = ScriptedConversation(answer_outcomes=[LlmCallOutcome.ERROR])
    chat = InMemoryChatRepository()

    events, _, _, user_id, message = await _reply(
        "How is my bench going?", _ASK, picked="gym", conversation=conversation, chat=chat
    )

    assert events[-1] == ReplyFailed(outcome=LlmCallOutcome.ERROR)
    assert not any(isinstance(event, ReplyDone) for event in events)
    assert chat.all_of(user_id) == [message]


async def test_a_rate_limited_answer_ends_the_reply_as_rate_limited() -> None:
    conversation = ScriptedConversation(answer_outcomes=[LlmCallOutcome.RATE_LIMITED])

    events, _, _, _, _ = await _reply(
        "How is my bench going?", _ASK, picked="gym", conversation=conversation
    )

    assert events[-1] == ReplyFailed(outcome=LlmCallOutcome.RATE_LIMITED)
