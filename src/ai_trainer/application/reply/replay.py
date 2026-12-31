"""What was saved for a message already answered, sent again with no model call (PRD-0003 B14)."""

from collections.abc import Sequence
from uuid import UUID

from ai_trainer.application.reply.shared import ReplyDone, ReplyServices
from ai_trainer.domain.chat import ChatMessage
from ai_trainer.domain.training import StoredDraft


async def replayed(
    user_id: UUID, message: ChatMessage, saved: Sequence[ChatMessage], services: ReplyServices
) -> ReplyDone:
    """What was saved for the message, with the drafts and questions it left; none of either
    when its reply never finished."""
    if not saved:
        return ReplyDone(messages=saved)
    asked = await services.clarifications.list_shown(user_id, message.conversation_id)
    return ReplyDone(
        messages=saved,
        drafts=await _drafts_of(user_id, message, services),
        clarifications=tuple(question for question in asked if question.message_id == message.id),
    )


async def _drafts_of(
    user_id: UUID, message: ChatMessage, services: ReplyServices
) -> tuple[StoredDraft, ...]:
    shown = await services.drafts.list_shown(user_id, message.conversation_id)
    return tuple(draft for draft in shown if draft.message_id == message.id)
