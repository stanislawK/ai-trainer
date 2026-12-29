"""Machine choice card and not-a-machine choice card answers (PRD-0014 B48, ADR-0015, ADR-0037,
ticket #687)."""

import asyncio
from dataclasses import replace
from uuid import UUID

from pydantic import ValidationError

from ai_trainer.application.chat import photo_message_parts
from ai_trainer.application.reply.extract import save
from ai_trainer.application.reply.photo_turn import extract_photo_text, machine_draft_answer
from ai_trainer.application.reply.shared import (
    Answer,
    ReplyDone,
    ReplyFailed,
    ReplyServices,
    find_message,
    reply_context,
)
from ai_trainer.domain.chat import ChatMessage
from ai_trainer.domain.clarification import (
    NEW_MACHINE_OPTION,
    NOT_A_MACHINE_PURPOSE,
    NOT_A_MACHINE_QUESTION_TEMPLATE_ID,
    ClarificationNotFoundError,
    StoredClarification,
    UnknownOptionError,
)
from ai_trainer.domain.feedback import FeedbackKind
from ai_trainer.domain.llm_calls import LlmCallOutcome
from ai_trainer.domain.sports.gym.machines import MachineReading, UnknownMachineError


async def record_choice(
    user_id: UUID,
    question: StoredClarification,
    *,
    template_id: str | None,
    template_version: int | None,
    services: ReplyServices,
) -> None:
    """One `choice_answered` feedback event (ADR-0034): the template of what the answer made,
    and the question's purpose as its only field; never the option picked or any text."""
    if services.feedback is not None:
        await services.feedback.record(
            user_id,
            FeedbackKind.CHOICE_ANSWERED,
            template_id=template_id,
            template_version=template_version,
            fields=(question.purpose,),
        )


async def save_resumed_answer(
    user_id: UUID,
    question: StoredClarification,
    *,
    message: ChatMessage,
    picked: str,
    answer: Answer,
    services: ReplyServices,
    reply_to: ChatMessage | None = None,
) -> tuple[StoredClarification, ReplyDone]:
    """Resolves `question` and saves `answer` under `reply_to` (defaulting to `message`),
    reopening on failure."""
    target = reply_to if reply_to is not None else message

    async def resume() -> tuple[StoredClarification, ReplyDone]:
        resolved = await services.clarifications.resolve(
            user_id,
            question.id,
            "answered",
            option_ids=[picked],
            resolved_at=services.clock.now(),
        )
        asked = await services.chat.list_replies(user_id, target)
        try:
            reply = await save(
                user_id,
                target,
                [answer],
                services,
                after=max((part.created_at for part in asked), default=None),
            )
        except BaseException:
            await asyncio.shield(services.clarifications.reopen(user_id, question.id))
            raise
        return resolved, reply

    resolved, reply = await asyncio.shield(asyncio.ensure_future(resume()))
    await record_choice(
        user_id,
        question,
        template_id=answer.template.id,
        template_version=answer.template.version,
        services=services,
    )
    return resolved, reply


async def resume_machine_choice(
    user_id: UUID,
    message: ChatMessage,
    reading: MachineReading,
    picked: str,
    *,
    timezone: str,
    services: ReplyServices,
) -> Answer | ReplyFailed:
    """Resumes a machine photo turn after the athlete picked a saved machine or New machine on
    the machine choice card (B48, ADR-0037, #687)."""
    resolver = services.machine_resolver
    if resolver is None:
        return ReplyFailed(outcome=LlmCallOutcome.ERROR)
    _, caption = photo_message_parts(message.text)
    user_text = caption or None
    context = replace(
        await reply_context(user_id, message, timezone, services), now=message.created_at
    )
    extracted = await extract_photo_text(context, user_text, reading, services)
    if isinstance(extracted, ReplyFailed):
        return extracted
    sets = None if extracted.first_exercise is None else extracted.first_exercise.sets
    if picked == NEW_MACHINE_OPTION:
        drafted = await resolver.resolve_as_new(user_id, reading, sets=sets)
    else:
        try:
            machine_id = UUID(picked)
        except ValueError:
            raise UnknownOptionError([picked]) from None
        drafted = await resolver.resolve_with_machine(
            user_id, reading, machine_id=machine_id, sets=sets
        )
    return machine_draft_answer(reading, drafted, extracted, timezone=timezone, services=services)


async def answer_photo_choice(
    user_id: UUID,
    question: StoredClarification,
    picked: str,
    *,
    timezone: str,
    services: ReplyServices,
) -> tuple[StoredClarification, ReplyDone] | ReplyFailed:
    """Answers either a `not_a_machine` or a `machine` choice card (#687)."""
    if question.purpose == NOT_A_MACHINE_PURPOSE:
        resolved = await services.clarifications.resolve(
            user_id,
            question.id,
            "answered",
            option_ids=[picked],
            resolved_at=services.clock.now(),
        )
        await record_choice(
            user_id,
            question,
            template_id=NOT_A_MACHINE_QUESTION_TEMPLATE_ID,
            template_version=1,
            services=services,
        )
        return resolved, ReplyDone(messages=[])
    raw_reading = question.clarification.context.get("reading")
    try:
        reading = MachineReading.model_validate(raw_reading)
    except ValidationError:
        raise ClarificationNotFoundError(question.id) from None
    message = await find_message(
        user_id, question.message_id, chat=services.chat, conversations=services.conversations
    )
    try:
        answer = await resume_machine_choice(
            user_id, message, reading, picked, timezone=timezone, services=services
        )
    except UnknownMachineError:
        raise ClarificationNotFoundError(question.id) from None
    if isinstance(answer, ReplyFailed):
        return answer
    return await save_resumed_answer(
        user_id, question, message=message, picked=picked, answer=answer, services=services
    )
