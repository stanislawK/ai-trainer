"""Deterministic chat-reply resolution for open blocking single-select choice cards and
filterable pending drafts (ADR-0015, ADR-0021, ADR-0022, G14, ticket #956)."""

from collections.abc import Sequence
from uuid import UUID

from ai_trainer.application.ports.conversation import FixedReply
from ai_trainer.application.reply.clarification import ClarificationAnswered, answer_clarification
from ai_trainer.application.reply.shared import TICK, ReplyDone, ReplyFailed, ReplyServices
from ai_trainer.domain.chat import ChatMessage, ChatRole
from ai_trainer.domain.clarification import (
    COPY_SESSION_PURPOSE,
    MACHINE_PURPOSE,
    NOT_A_MACHINE_PURPOSE,
    READING_PURPOSE,
    SPORT_PURPOSE,
    StoredClarification,
)
from ai_trainer.domain.open_card_reply import (
    ChoiceMatched,
    DraftFilterResolved,
    is_card_rejection,
    match_draft_activities,
    match_single_choice,
    parse_draft_filter,
)
from ai_trainer.domain.sports.base import ExtractionSpec
from ai_trainer.domain.sports.registry import SportRegistry
from ai_trainer.domain.training import StoredDraft

# Blocking single-select choice cards only. Explicitly excludes non-blocking `band` (ADR-0015)
# and card-embedded `same_session` / `exercise` (answered directly on the draft card).
BLOCKING_SINGLE_SELECT_PURPOSES = frozenset(
    {
        COPY_SESSION_PURPOSE,
        READING_PURPOSE,
        SPORT_PURPOSE,
        MACHINE_PURPOSE,
        NOT_A_MACHINE_PURPOSE,
    }
)


def _open_blocking_single_select(
    asked: Sequence[StoredClarification],
) -> StoredClarification | None:
    for question in reversed(asked):
        if (
            question.status == "open"
            and question.clarification.mode == "single"
            and question.purpose in BLOCKING_SINGLE_SELECT_PURPOSES
        ):
            return question
    return None


def _latest_filterable_draft(
    shown: Sequence[StoredDraft], sports: SportRegistry
) -> tuple[StoredDraft, ExtractionSpec] | None:
    for stored in reversed(shown):
        if stored.status != "pending":
            continue
        spec = sports.get(stored.sport_id).extraction
        if (
            spec is not None
            and spec.apply_copied_edit is not None
            and spec.activity_names is not None
        ):
            return stored, spec
    return None


async def has_open_resolution_target(
    user_id: UUID, conversation_id: UUID, services: ReplyServices
) -> bool:
    """Whether the current conversation has a blocking single-select card or filterable draft
    (ADR-0021: strictly scoped to `user_id` and `conversation_id`)."""
    asked = await services.clarifications.list_shown(user_id, conversation_id)
    if _open_blocking_single_select(asked) is not None:
        return True
    shown = await services.drafts.list_shown(user_id, conversation_id)
    return _latest_filterable_draft(shown, services.sports) is not None


async def _save_fixed_reply(
    user_id: UUID, message: ChatMessage, fixed: FixedReply, services: ReplyServices
) -> ChatMessage:
    saved = await services.chat.add(
        user_id,
        message.conversation_id,
        ChatRole.ASSISTANT,
        fixed.text,
        message.created_at + TICK,
        template_id=fixed.template.id,
        template_version=fixed.template.version,
    )
    await services.conversations.touch(user_id, message.conversation_id, services.clock.now())
    return saved


async def resolve_open_turn(
    user_id: UUID,
    message: ChatMessage,
    *,
    timezone: str,
    services: ReplyServices,
) -> ReplyDone | ReplyFailed | None:
    """Resolve a typed reply against the current conversation's open blocking single-select
    card or latest filterable pending draft. Returns `None` to fall through to normal routing
    (including card rejection handoff to #954)."""
    if is_card_rejection(message.text):
        return None

    asked = await services.clarifications.list_shown(user_id, message.conversation_id)
    question = _open_blocking_single_select(asked)
    if question is not None:
        match = match_single_choice(message.text, question.clarification)
        if isinstance(match, ChoiceMatched):
            outcome = await answer_clarification(
                user_id,
                question.id,
                [match.option_id],
                timezone=timezone,
                services=services,
            )
            if isinstance(outcome, ReplyFailed):
                return outcome
            assert isinstance(outcome, ClarificationAnswered)
            return outcome.reply
        saved = await _save_fixed_reply(
            user_id, message, services.conversation.open_card_clarify(), services
        )
        return ReplyDone(messages=[saved])

    shown = await services.drafts.list_shown(user_id, message.conversation_id)
    target = _latest_filterable_draft(shown, services.sports)
    if target is None:
        return None
    command = parse_draft_filter(message.text)
    if command is None:
        return None

    stored, spec = target
    assert spec.activity_names is not None
    assert spec.apply_copied_edit is not None
    result = match_draft_activities(command, spec.activity_names(stored.draft.payload))
    if not isinstance(result, DraftFilterResolved):
        saved = await _save_fixed_reply(
            user_id, message, services.conversation.open_card_clarify(), services
        )
        return ReplyDone(messages=[saved])

    updated_payload = spec.apply_copied_edit(stored.draft.payload, {}, result.excluded_indices)
    updated_draft = stored.draft.model_copy(
        update={"payload": updated_payload.model_dump(mode="json")}
    )
    updated_stored = await services.drafts.update(
        user_id, stored.id, updated_draft, payload_version=stored.payload_version
    )
    saved = await _save_fixed_reply(
        user_id, message, services.conversation.draft_filtered(), services
    )
    return ReplyDone(messages=[saved], drafts=(updated_stored,))
