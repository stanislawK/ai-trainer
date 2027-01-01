"""Machine photo turn orchestration (PRD-0014 B47-B48, ADR-0008, ADR-0037, #686)."""

import asyncio
import logging
from collections.abc import AsyncGenerator, Mapping, Sequence
from contextlib import aclosing
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from ai_trainer.application.chat import normalize_photo_text
from ai_trainer.application.machine_photos import AcceptedPhoto, CachedMachineReading
from ai_trainer.application.machine_resolution import MachineChoice, MachineDrafted
from ai_trainer.application.ports.conversation import ReplyContext, TemplateRef
from ai_trainer.application.reply.extract import draft_failed, recent_context, save
from ai_trainer.application.reply.parts import AskedAbout, ReplyPart, plan_reply
from ai_trainer.application.reply.route import route_photo_message
from ai_trainer.application.reply.shared import (
    PART_BREAK,
    Answer,
    ReplyChunk,
    ReplyEvent,
    ReplyFailed,
    ReplyPhase,
    ReplyServices,
    answerable,
    extractable,
    reply_context,
    stream_reply_part,
)
from ai_trainer.application.routing_decisions import TurnDecisions
from ai_trainer.domain.chat import ChatMessage
from ai_trainer.domain.clarification import MACHINE_PURPOSE
from ai_trainer.domain.llm_calls import LlmCallOutcome
from ai_trainer.domain.sports.base import DateSource, ExtractionQuestion
from ai_trainer.domain.sports.gym.machines import MachineReadFailed, MachineReading
from ai_trainer.domain.sports.gym.names import GYM_SPORT_ID
from ai_trainer.domain.sports.gym.payload import Exercise, GymPayload
from ai_trainer.domain.training import DRAFT_FAILED_TEMPLATE_ID, SessionDraft

logger = logging.getLogger(__name__)

_READ_OUTCOMES: Mapping[Literal["timeout", "rate_limited", "error"], LlmCallOutcome] = {
    "timeout": LlmCallOutcome.TIMEOUT,
    "rate_limited": LlmCallOutcome.RATE_LIMITED,
    "error": LlmCallOutcome.ERROR,
}


@dataclass(frozen=True, slots=True)
class _ExtractedLog:
    occurred_on: date
    date_source: DateSource
    duration_min: int | None
    rpe: int | None
    first_exercise: Exercise | None
    template: TemplateRef
    payload_version: int


@dataclass(frozen=True, slots=True)
class _PhotoContext:
    user_id: UUID
    message: ChatMessage
    context: ReplyContext
    reading: MachineReading
    user_text: str | None


def format_machine_reading(reading: MachineReading) -> str:
    """Plain-text summary of a `MachineReading` for specialist prompts and chat history
    (ADR-0008, ADR-0037). Never contains image bytes."""
    if not reading.is_machine or reading.kind is None:
        return "Machine photo: not a gym machine."
    machine = " ".join(part for part in (reading.brand, reading.model, reading.kind) if part)
    parts = [f"Machine photo: {machine}"]
    if reading.description:
        parts.append(reading.description)
    if reading.likely_exercises:
        parts.append(f"Likely exercises: {', '.join(reading.likely_exercises)}")
    return " — ".join(parts)


def _context_message(user_text: str | None, reading: MachineReading) -> str:
    summary = format_machine_reading(reading)
    return f"{user_text}\n{summary}" if user_text else summary


def _cache_reading(
    services: ReplyServices,
    user_id: UUID,
    message_id: UUID,
    reading: MachineReading,
    user_text: str | None,
) -> None:
    if services.pending_photos is not None:
        services.pending_photos.put_reading(user_id, message_id, reading, user_text)


async def _read_photo(
    user_id: UUID, pending: AcceptedPhoto, services: ReplyServices
) -> MachineReading | ReplyFailed:
    reader = services.machine_reader
    if reader is None:
        return ReplyFailed(outcome=LlmCallOutcome.ERROR)
    result = await reader.read(user_id=user_id, image=pending.image)
    if isinstance(result, MachineReadFailed):
        return ReplyFailed(outcome=_READ_OUTCOMES[result.reason])
    return result


def _merge_exercise_modifiers(payload: GymPayload, extracted: Exercise | None) -> GymPayload:
    if extracted is None:
        return payload
    head = payload.activities[0].model_copy(
        update={
            "rir": extracted.rir,
            "implements": extracted.implements,
            "per_side": extracted.per_side,
        }
    )
    return payload.model_copy(update={"activities": [head, *payload.activities[1:]]})


async def extract_photo_text(
    context: ReplyContext,
    user_text: str | None,
    reading: MachineReading,
    services: ReplyServices,
) -> _ExtractedLog | ReplyFailed:
    spec = services.sports.get(GYM_SPORT_ID).extraction
    assert spec is not None  # gym plugin always declares extraction
    if user_text is None or not reading.is_machine or not reading.likely_exercises:
        return _ExtractedLog(
            occurred_on=context.now.astimezone(ZoneInfo(context.timezone)).date(),
            date_source="assumed_today",
            duration_min=None,
            rpe=None,
            first_exercise=None,
            template=TemplateRef(id=spec.template_id, version=spec.version),
            payload_version=spec.payload_version,
        )
    extract_ctx = replace(context, message=_context_message(user_text, reading))
    recent = await recent_context(context.user_id, GYM_SPORT_ID, services)
    extraction = await services.conversation.extract(
        extract_ctx, GYM_SPORT_ID, recent=recent, may_ask=False
    )
    if extraction.output is None:
        return ReplyFailed(outcome=extraction.outcome)
    assert not isinstance(extraction.output, ExtractionQuestion)
    envelope = extraction.output.envelope()
    payload = extraction.output.to_payload()
    assert isinstance(payload, GymPayload)
    return _ExtractedLog(
        occurred_on=extraction.output.occurred_on,
        date_source=extraction.output.date_source,
        duration_min=envelope.duration_min,
        rpe=envelope.rpe,
        first_exercise=payload.activities[0],
        template=extraction.template,
        payload_version=spec.payload_version,
    )


def machine_draft_answer(
    reading: MachineReading,
    drafted: MachineDrafted,
    extracted: _ExtractedLog,
    *,
    timezone: str,
    services: ReplyServices,
) -> Answer:
    payload = _merge_exercise_modifiers(drafted.payload, extracted.first_exercise)
    draft = SessionDraft(
        occurred_on=extracted.occurred_on,
        date_source=extracted.date_source,
        timezone=timezone,
        duration_min=extracted.duration_min,
        rpe=extracted.rpe,
        payload=payload.model_dump(mode="json"),
    )
    intro = services.conversation.draft_ready()
    return Answer(
        _context_message(intro.text, reading),
        extracted.template,
        (GYM_SPORT_ID,),
        draft=(GYM_SPORT_ID, draft, extracted.payload_version),
        pre_settled=True,
        pre_settled_question=drafted.clarification,
    )


async def resolve_photo_log(
    context: ReplyContext,
    reading: MachineReading,
    user_text: str | None,
    services: ReplyServices,
) -> Answer | ReplyFailed:
    """Runs gym text extraction (when present) and machine-first resolution (`ResolveMachine`)
    for a machine reading, returning the draft/choice answer with reading context (ADR-0037)."""
    resolver = services.machine_resolver
    if resolver is None:
        return ReplyFailed(outcome=LlmCallOutcome.ERROR)
    extracted = await extract_photo_text(context, user_text, reading, services)
    if isinstance(extracted, ReplyFailed):
        return extracted
    sets = None if extracted.first_exercise is None else extracted.first_exercise.sets
    resolved = await resolver.resolve(
        context.user_id, reading, timezone=context.timezone, sets=sets
    )
    if isinstance(resolved, MachineChoice):
        fixed = (
            services.conversation.machine_question()
            if resolved.purpose == MACHINE_PURPOSE
            else services.conversation.not_a_machine_question()
        )
        question = (
            resolved.clarification.model_copy(
                update={"context": {"reading": reading.model_dump(mode="json")}}
            )
            if resolved.purpose == MACHINE_PURPOSE
            else resolved.clarification
        )
        return Answer(
            _context_message(fixed.text, reading),
            fixed.template,
            (GYM_SPORT_ID,),
            question=question,
            question_purpose=resolved.purpose,
        )
    return machine_draft_answer(
        reading, resolved, extracted, timezone=context.timezone, services=services
    )


async def _fixed_photo_part(
    part: ReplyPart, photo: _PhotoContext, services: ReplyServices
) -> tuple[Answer, ReplyFailed | None, bool]:
    if part.specialist == "not_yet":
        fixed = services.conversation.not_yet()
        return (
            Answer(_context_message(fixed.text, photo.reading), fixed.template, part.sports),
            None,
            False,
        )
    result = await resolve_photo_log(photo.context, photo.reading, photo.user_text, services)
    if isinstance(result, ReplyFailed):
        failed = draft_failed(GYM_SPORT_ID, services)
        return replace(failed, text=_context_message(failed.text, photo.reading)), result, False
    return result, None, True


@dataclass(slots=True)
class _PlanState:
    answers: list[Answer] = field(default_factory=list)
    failures: list[ReplyFailed] = field(default_factory=list)
    answered: bool = False
    came_through: bool = False
    aborted: bool = False


async def _run_streaming_part(
    specialist_ctx: ReplyContext,
    part: ReplyPart,
    photo: _PhotoContext,
    services: ReplyServices,
    state: _PlanState,
) -> AsyncGenerator[ReplyChunk | ReplyFailed]:
    if state.answered:
        yield ReplyChunk(PART_BREAK)
    async with aclosing(stream_reply_part(specialist_ctx, part, services)) as stream:
        async for event in stream:
            if isinstance(event, Answer):
                state.answered = state.came_through = True
                state.answers.append(
                    replace(event, text=_context_message(event.text, photo.reading))
                )
            elif isinstance(event, ReplyFailed):
                _cache_reading(
                    services, photo.user_id, photo.message.id, photo.reading, photo.user_text
                )
                state.aborted = True
                yield event
            else:
                yield event


async def _run_fixed_part(
    part: ReplyPart,
    photo: _PhotoContext,
    services: ReplyServices,
    state: _PlanState,
) -> AsyncGenerator[ReplyChunk]:
    answer, failure, made = await _fixed_photo_part(part, photo, services)
    if failure is not None:
        state.failures.append(failure)
    state.came_through = state.came_through or made
    if failure is None or state.came_through:
        if state.answered:
            yield ReplyChunk(PART_BREAK)
        yield ReplyChunk(answer.text)
        state.answered = True
    state.answers.append(answer)


async def _execute_photo_plan(
    photo: _PhotoContext, plan: Sequence[ReplyPart], services: ReplyServices
) -> AsyncGenerator[ReplyEvent]:
    specialist_ctx = replace(
        photo.context, message=_context_message(photo.user_text, photo.reading)
    )
    state = _PlanState()
    for part in plan:
        stream = (
            _run_streaming_part(specialist_ctx, part, photo, services, state)
            if part.specialist in ("chitchat", "answer")
            else _run_fixed_part(part, photo, services, state)
        )
        async with aclosing(stream) as events:
            async for event in events:
                yield event
        if state.aborted:
            return
    if state.failures:
        _cache_reading(services, photo.user_id, photo.message.id, photo.reading, photo.user_text)
        if not state.came_through:
            yield state.failures[0]
            return
    saving = asyncio.ensure_future(save(photo.user_id, photo.message, state.answers, services))
    try:
        done = await asyncio.shield(saving)
    except Exception:
        logger.exception("failed to save photo reply")
        _cache_reading(services, photo.user_id, photo.message.id, photo.reading, photo.user_text)
        yield ReplyFailed(outcome=LlmCallOutcome.ERROR)
        return
    if any(part.template_id == DRAFT_FAILED_TEMPLATE_ID for part in done.messages):
        _cache_reading(services, photo.user_id, photo.message.id, photo.reading, photo.user_text)
    yield done


async def run_photo_turn(
    user_id: UUID,
    message: ChatMessage,
    timezone: str,
    services: ReplyServices,
    *,
    pending: AcceptedPhoto | None = None,
    cached: CachedMachineReading | None = None,
    decisions: TurnDecisions | None = None,
) -> AsyncGenerator[ReplyEvent]:
    """Runs a machine photo reply turn: reads the image once (dropping bytes immediately),
    routes directly to gym without asking, executes the planned parts, and records the text
    reading in chat history (ADR-0037)."""
    yield ReplyPhase("routing")
    if cached is not None:
        reading = cached.reading
        user_text = normalize_photo_text(cached.user_text)
    elif pending is not None:
        user_text = normalize_photo_text(pending.text)
        try:
            read = await _read_photo(user_id, pending, services)
        finally:
            pending = None
        if isinstance(read, ReplyFailed):
            yield read
            return
        reading = read
    else:
        yield ReplyFailed(outcome=LlmCallOutcome.ERROR)
        return

    context = await reply_context(user_id, message, timezone, services, tool_calls=decisions)
    routing = await route_photo_message(user_text, context, services, decisions)
    if routing.outcome is not LlmCallOutcome.SUCCESS:
        _cache_reading(services, user_id, message.id, reading, user_text)
        yield ReplyFailed(outcome=routing.outcome)
        return

    yield ReplyPhase("replying")
    plan = plan_reply(
        routing.intents,
        extractable(services.sports),
        answering=answerable(services.sports),
        asked=AskedAbout(sport=GYM_SPORT_ID),
    )
    photo = _PhotoContext(
        user_id=user_id,
        message=message,
        context=context,
        reading=reading,
        user_text=user_text,
    )
    async with aclosing(_execute_photo_plan(photo, plan, services)) as events:
        async for event in events:
            yield event
