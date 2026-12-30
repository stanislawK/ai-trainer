"""A failed draft's Retry (B1, B14, ticket #161): a log of several sports keeps a sport whose
extraction failed beside a part that came through as a line, and its Retry runs that sport's
extraction again and turns the line into the draft."""

import asyncio
from dataclasses import dataclass, replace
from uuid import UUID

from ai_trainer.application.chat import is_photo_message
from ai_trainer.application.machine_photos import CachedMachineReading
from ai_trainer.application.reply.extract import extract, store_draft
from ai_trainer.application.reply.photo_turn import resolve_photo_log
from ai_trainer.application.reply.shared import (
    Answer,
    FailedPartNotFoundError,
    ReplyFailed,
    ReplyServices,
    find_message,
    reply_context,
)
from ai_trainer.domain.chat import ChatMessage, ChatRole
from ai_trainer.domain.clarification import StoredClarification
from ai_trainer.domain.llm_calls import LlmCallOutcome
from ai_trainer.domain.training import DRAFT_FAILED_TEMPLATE_ID, StoredDraft


@dataclass(frozen=True, slots=True)
class RetriedDraft:
    """A failed draft's part as the retry rewrote it, the draft's intro line, and the pending
    draft it now introduces."""

    part: ChatMessage
    draft: StoredDraft


@dataclass(frozen=True, slots=True)
class RetriedChoice:
    """A failed photo draft's part rewritten into a machine choice card (ADR-0037, #686)."""

    part: ChatMessage
    clarification: StoredClarification


async def _failed_part(
    user_id: UUID, part_id: UUID, services: ReplyServices
) -> tuple[ChatMessage, ChatMessage]:
    """The user's failed draft's part and the log it replies to: the user message the reply's
    parts follow. Raises `FailedPartNotFoundError` for any other part, and
    `MessageNotFoundError` for a log past its conversation's retention."""
    part = await services.chat.get(user_id, part_id)
    if (
        part is None
        or part.role is not ChatRole.ASSISTANT
        or part.template_id != DRAFT_FAILED_TEMPLATE_ID
        or len(part.sports) != 1
    ):
        raise FailedPartNotFoundError(part_id)
    before = part
    while earlier := await services.chat.list_before(user_id, before, 1):
        before = earlier[0]
        if before.role is ChatRole.USER:
            log = await find_message(
                user_id, before.id, chat=services.chat, conversations=services.conversations
            )
            return part, log
    raise FailedPartNotFoundError(part_id)


@dataclass(frozen=True, slots=True)
class RetryFailed:
    """The retried extraction failed again: the part as it stays, to show its row again."""

    part: ChatMessage
    outcome: LlmCallOutcome


async def _retry_answer(
    user_id: UUID, message: ChatMessage, sport_id: str, *, timezone: str, services: ReplyServices
) -> tuple[Answer | ReplyFailed, CachedMachineReading | None]:
    # Read as of when the log was sent, as its first extraction was (ADR-0014).
    context = replace(
        await reply_context(user_id, message, timezone, services), now=message.created_at
    )
    if not is_photo_message(message.text):
        return await extract(context, sport_id, services, may_ask=False), None
    cached = (
        None
        if services.pending_photos is None
        else services.pending_photos.pop_reading(user_id, message.id)
    )
    if cached is None:
        return ReplyFailed(outcome=LlmCallOutcome.ERROR), None
    result = await resolve_photo_log(context, cached.reading, cached.user_text, services)
    if isinstance(result, ReplyFailed) and services.pending_photos is not None:
        services.pending_photos.put_reading(user_id, message.id, cached.reading, cached.user_text)
    return result, cached


async def retry_draft(
    user_id: UUID, part_id: UUID, *, timezone: str, services: ReplyServices
) -> RetriedDraft | RetriedChoice | RetryFailed:
    """A failed draft's Retry (ticket #161): runs its sport's extraction (or cached photo log
    resolution) again on its log, as of when the log was sent, and turns the part into the
    draft's intro line and card (or choice card) in place. Raises `FailedPartNotFoundError` for
    a part that isn't the user's failed draft, and `MessageNotFoundError` for an expired log."""
    failed, message = await _failed_part(user_id, part_id, services)
    sport_id = failed.sports[0]
    answer, cached_photo = await _retry_answer(
        user_id, message, sport_id, timezone=timezone, services=services
    )
    if isinstance(answer, ReplyFailed):
        return RetryFailed(part=failed, outcome=answer.outcome)

    async def save() -> RetriedDraft | RetriedChoice:
        part = await services.chat.replace_part(
            user_id,
            part_id,
            expected_template_id=DRAFT_FAILED_TEMPLATE_ID,
            text=answer.text,
            template_id=answer.template.id,
            template_version=answer.template.version,
        )
        if part is None:
            raise FailedPartNotFoundError(part_id)
        try:
            if answer.question is not None:
                clarification = await services.clarifications.add(
                    user_id,
                    message.conversation_id,
                    message.id,
                    answer.question_purpose,
                    answer.question,
                    created_at=services.clock.now(),
                )
                result: RetriedDraft | RetriedChoice = RetriedChoice(
                    part=part, clarification=clarification
                )
            else:
                assert answer.draft is not None  # a resolved log without a question always drafts
                _, draft, payload_version = answer.draft
                stored, _ = await store_draft(
                    user_id,
                    message,
                    sport_id=sport_id,
                    draft=draft,
                    payload_version=payload_version,
                    template=answer.template,
                    services=services,
                    venue_id=answer.venue_id,
                    pre_settled=answer.pre_settled,
                    pre_settled_question=answer.pre_settled_question,
                )
                result = RetriedDraft(part=part, draft=stored)
        except BaseException:
            # The draft did not come through, so the part goes back to offer Retry again.
            fixed = services.conversation.draft_failed()
            await asyncio.shield(
                services.chat.replace_part(
                    user_id,
                    part_id,
                    expected_template_id=answer.template.id,
                    text=fixed.text,
                    template_id=fixed.template.id,
                    template_version=fixed.template.version,
                )
            )
            if cached_photo is not None and services.pending_photos is not None:
                services.pending_photos.put_reading(
                    user_id, message.id, cached_photo.reading, cached_photo.user_text
                )
            raise
        await services.conversations.touch(user_id, message.conversation_id, services.clock.now())
        return result

    # Saved in its own task: a reader who leaves now can't cut the draft off after its line.
    return await asyncio.shield(asyncio.ensure_future(save()))
