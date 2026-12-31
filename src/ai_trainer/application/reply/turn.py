"""One reply turn (PRD-0003 F1, B13, B14, G3): the message routed while a Jev safety screen
runs alongside (ADR-0020), its parts planned safety first, streamed in message order, and saved
only once all of it came through, so a retry after a failure always streams a fresh reply. A
message already answered replays what was saved."""

import asyncio
import logging
from collections.abc import AsyncGenerator, Coroutine, Mapping, Sequence
from contextlib import aclosing
from uuid import UUID

from ai_trainer.application.chat import is_photo_message
from ai_trainer.application.machine_photos import AcceptedPhoto, CachedMachineReading
from ai_trainer.application.ports.conversation import ReplyContext
from ai_trainer.application.reply.chat_resolution import (
    has_open_resolution_target,
    resolve_open_turn,
)
from ai_trainer.application.reply.clarification import ask_sport
from ai_trainer.application.reply.extract import draft_failed, extract, save
from ai_trainer.application.reply.photo_turn import run_photo_turn
from ai_trainer.application.reply.replay import replayed
from ai_trainer.application.reply.route import question_sport, routed_message, screened_message
from ai_trainer.application.reply.shared import (
    _QUESTION_KINDS,
    PART_BREAK,
    Answer,
    InFlightTurn,
    ReplyChunk,
    ReplyDone,
    ReplyEvent,
    ReplyFailed,
    ReplyPart,
    ReplyPhase,
    ReplyServices,
    answerable,
    extractable,
    find_message,
    plan_reply,
    reply_context,
    stream_reply_part,
    with_screened_safety,
)
from ai_trainer.application.reply.sport_correction import recover_arrival, rejected_card
from ai_trainer.application.reply.venue_proposal import arrived, propose_venue
from ai_trainer.application.routing_decisions import TurnDecisions
from ai_trainer.domain.chat import ChatMessage
from ai_trainer.domain.conversation import LOG_KIND, Intent
from ai_trainer.domain.llm_calls import LlmCallOutcome
from ai_trainer.domain.open_card_reply import is_card_rejection

# What a part streams: its text, then its answer once it came through, or the failure.
type _PartEvent = ReplyChunk | ReplyFailed | Answer

logger = logging.getLogger(__name__)


async def find_saved_reply(
    user_id: UUID, message_id: UUID, *, services: ReplyServices
) -> ReplyDone:
    """What was saved for the athlete's own message, with its pending drafts; no messages if
    its reply never finished: the answer to Stop arriving just after the last token."""
    message = await find_message(
        user_id, message_id, chat=services.chat, conversations=services.conversations
    )
    saved = await services.chat.list_replies(user_id, message)
    return await replayed(user_id, message, saved, services)


async def start_reply(
    user_id: UUID, message_id: UUID, *, timezone: str, services: ReplyServices
) -> AsyncGenerator[ReplyEvent]:
    """Checks the message is the user's before anything streams, then returns the reply's
    events. A message already answered replays its saved reply with no model call."""
    message = await find_message(
        user_id, message_id, chat=services.chat, conversations=services.conversations
    )
    return _reply(user_id, message, timezone, services)


async def _reply(
    user_id: UUID, message: ChatMessage, timezone: str, services: ReplyServices
) -> AsyncGenerator[ReplyEvent]:
    while True:
        saved = await services.chat.list_replies(user_id, message)
        if saved:
            yield await replayed(user_id, message, saved, services)
            return
        turn, is_leader = services.turn_locks.acquire(user_id, message.id)
        if not is_leader:
            await turn.done.wait()
            if turn.failure is not None:
                yield turn.failure
                return
            continue
        failure: ReplyFailed | None = None
        log = services.decisions
        decisions = log.open(user_id) if log is not None else TurnDecisions(keep=False)
        try:
            async with aclosing(
                _fresh_reply(user_id, message, timezone, services, turn=turn, decisions=decisions)
            ) as events:
                async for event in events:
                    if isinstance(event, ReplyDone) and event.drafts:
                        # From sending the log to its draft card (G14); a replay is not a turn.
                        elapsed = services.clock.now() - message.created_at
                        services.metrics.log_turn(elapsed.total_seconds())
                    if isinstance(event, ReplyFailed):
                        failure = event
                    yield event
        finally:
            services.turn_locks.finish(user_id, message.id, turn, failure=failure)
            if log is not None:
                log.store(user_id, message, decisions)
        return


def _pop_photo_input(
    user_id: UUID, message: ChatMessage, services: ReplyServices
) -> tuple[AcceptedPhoto | None, CachedMachineReading | None]:
    if services.pending_photos is None:
        return None, None
    pending = services.pending_photos.pop_photo(user_id, message.id)
    if pending is not None:
        return pending, None
    return None, services.pending_photos.pop_reading(user_id, message.id)


async def _fresh_reply(
    user_id: UUID,
    message: ChatMessage,
    timezone: str,
    services: ReplyServices,
    *,
    turn: InFlightTurn,
    decisions: TurnDecisions,
) -> AsyncGenerator[ReplyEvent]:
    pending, cached = _pop_photo_input(user_id, message, services)
    if pending is not None or cached is not None:
        async with aclosing(
            run_photo_turn(
                user_id,
                message,
                timezone,
                services,
                pending=pending,
                cached=cached,
                decisions=decisions,
            )
        ) as photo_events:
            async for photo_event in photo_events:
                yield photo_event
        return
    if is_photo_message(message.text):
        yield ReplyFailed(outcome=LlmCallOutcome.ERROR, photo_lost=True)
        return
    context = await reply_context(user_id, message, timezone, services, tool_calls=decisions)
    should_try_resolution = not is_card_rejection(
        message.text
    ) and await has_open_resolution_target(user_id, message.conversation_id, services)
    # Started before the router is awaited, so the screen adds no wait when the router is
    # slower; cancelled with the reply if the reader leaves while routing.
    screening = asyncio.ensure_future(screened_message(user_id, message.text, services, decisions))
    try:
        resolved = await _try_open_card(
            user_id,
            message,
            timezone=timezone,
            services=services,
            screening=screening,
            turn=turn,
            should_try_resolution=should_try_resolution,
        )
        if resolved is not None:
            yield resolved
            return
        arrival = arrived(message.text, services)
        if arrival is not None and not await screening:
            yield await _saved_question(propose_venue(user_id, message, *arrival, services), turn)
            return
        yield ReplyPhase("routing")
        routing = await routed_message(context, services, decisions)
        # Awaited even when routing failed, so the screen's call is recorded as it ended.
        pain = await screening
    finally:
        screening.cancel()
    if routing.outcome is not LlmCallOutcome.SUCCESS:
        yield ReplyFailed(outcome=routing.outcome)
        return

    if routing.sport_choice and not pain:
        yield await _saved_question(
            ask_sport(user_id, message, routing.sport_choice, services), turn
        )
        return

    yield ReplyPhase("replying")

    intents = with_screened_safety(routing.intents, pain=pain)
    async with aclosing(
        _stream_planned_reply(user_id, message, context, intents, services=services, turn=turn)
    ) as events:
        async for event in events:
            yield event


async def _stream_planned_reply(
    user_id: UUID,
    message: ChatMessage,
    context: ReplyContext,
    intents: Sequence[Intent],
    *,
    services: ReplyServices,
    turn: InFlightTurn,
) -> AsyncGenerator[ReplyEvent]:
    answers: list[Answer] = []
    loggable = extractable(services.sports)
    # Every extraction starts now, before a question's sport is read and so that a log of two
    # sports waits only as long as the slower one (G14); each part still streams in its place.
    extractions = _start_extractions(context, intents, loggable, services)
    try:
        asked = await _resolve_asked_sport(context, intents, services)
        plan = plan_reply(
            intents, loggable, answering=answerable(services.sports), asked_sport=asked
        )
        async with aclosing(_answer(context, plan, extractions, services)) as events:
            async for event in events:
                if isinstance(event, Answer):
                    answers.append(event)
                    continue
                yield event
                if isinstance(event, ReplyFailed):
                    return
    finally:
        for extraction in extractions.values():
            extraction.cancel()

    # Saved in its own task: a reader who leaves now can't cut a reply off halfway through.
    yield await _shielded_save(user_id, message, answers, services, turn)


async def _resolve_asked_sport(
    context: ReplyContext, intents: Sequence[Intent], services: ReplyServices
) -> str | None:
    # Only a message with a question pays for this.
    if any(intent.kind in _QUESTION_KINDS for intent in intents):
        return await question_sport(context, services)
    return None


def _start_extractions(
    context: ReplyContext,
    intents: Sequence[Intent],
    loggable: frozenset[str],
    services: ReplyServices,
) -> dict[str, asyncio.Future[Answer | ReplyFailed]]:
    return {
        sport: asyncio.ensure_future(extract(context, sport, services))
        for sport in dict.fromkeys(
            intent.sport
            for intent in intents
            if intent.kind == LOG_KIND and intent.sport in loggable
        )
    }


async def _try_open_card(
    user_id: UUID,
    message: ChatMessage,
    *,
    timezone: str,
    services: ReplyServices,
    screening: asyncio.Future[bool | None],
    turn: InFlightTurn,
    should_try_resolution: bool,
) -> ReplyDone | ReplyFailed | None:
    """The reply to a message about a card open in its chat: a rejected exercise card first
    (#1027), then an answer typed in words (#956); none for any other message."""
    rejected = await rejected_card(user_id, message, services)
    if rejected is not None and not await screening:
        recovered = await _saved_question(
            recover_arrival(user_id, message, rejected, services), turn
        )
        if recovered is not None:
            return recovered
    if not should_try_resolution:
        return None
    return await _try_open_resolution(
        user_id, message, timezone=timezone, services=services, screening=screening
    )


async def _try_open_resolution(
    user_id: UUID,
    message: ChatMessage,
    *,
    timezone: str,
    services: ReplyServices,
    screening: asyncio.Future[bool | None],
) -> ReplyDone | ReplyFailed | None:
    # Safety screen always runs first so pain/injury bypasses open-card resolution (G3).
    pain = await screening
    if pain:
        return None
    return await resolve_open_turn(
        user_id,
        message,
        timezone=timezone,
        services=services,
        safety_unknown=(pain is None),
    )


async def _saved_question[Asked: (ReplyDone, ReplyDone | None)](
    asked: Coroutine[None, None, Asked], turn: InFlightTurn
) -> Asked:
    """Saved in its own task, as the reply is: a reader who leaves now still finds the card."""
    asking = asyncio.ensure_future(asked)
    turn.pending_save = asking
    return await asyncio.shield(asking)


async def _shielded_save(
    user_id: UUID,
    message: ChatMessage,
    answers: Sequence[Answer],
    services: ReplyServices,
    turn: InFlightTurn,
) -> ReplyDone | ReplyFailed:
    saving = asyncio.ensure_future(save(user_id, message, answers, services))
    turn.pending_save = saving
    try:
        return await asyncio.shield(saving)
    except Exception:
        logger.exception("failed to save reply")
        return ReplyFailed(outcome=LlmCallOutcome.ERROR)


async def _answer(
    context: ReplyContext,
    plan: Sequence[ReplyPart],
    extractions: Mapping[str, asyncio.Future[Answer | ReplyFailed]],
    services: ReplyServices,
) -> AsyncGenerator[_PartEvent]:
    """Each part of the plan streamed in its place, the extractions already started. A
    `ReplyFailed` ends the reply, and the reader stops there: a failed chitchat's at once, and a
    failed extraction's only when nothing the models made came through; else the extraction is
    kept as a line its Retry can turn into the draft (ticket #161)."""
    failures: list[ReplyFailed] = []
    answered = came_through = False
    try:
        for part in plan:
            if answered:
                yield ReplyChunk(PART_BREAK)
            if part.specialist in ("chitchat", "answer"):
                async with aclosing(stream_reply_part(context, part, services)) as stream:
                    async for event in stream:
                        yield event
                        if isinstance(event, Answer):
                            answered = came_through = True
                continue
            answer, failure, made = await _fixed(part, extractions, services)
            if failure is not None:
                failures.append(failure)
            answered, came_through = True, came_through or made
            yield ReplyChunk(answer.text)
            yield answer
    finally:
        for extraction in extractions.values():
            extraction.cancel()
    if failures and not came_through:
        # Nothing the models made came through: the reply fails whole, and a retry streams a
        # fresh one (ADR-0008).
        yield failures[0]


async def _fixed(
    part: ReplyPart,
    extractions: Mapping[str, asyncio.Future[Answer | ReplyFailed]],
    services: ReplyServices,
) -> tuple[Answer, ReplyFailed | None, bool]:
    """A part that is not streamed: the "not yet" line, or the sport's extraction as it ended,
    with the line saved in its place when it failed; and whether a model made it."""
    if part.specialist == "not_yet":
        fixed = services.conversation.not_yet()
        return Answer(fixed.text, fixed.template, part.sports), None, False
    answer = await extractions[part.sports[0]]
    if isinstance(answer, ReplyFailed):
        return draft_failed(part.sports[0], services), answer, False
    return answer, None, True
