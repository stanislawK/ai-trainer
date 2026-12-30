"""Deterministic chat-reply resolution for open blocking single-select choice cards and
filterable pending drafts (ADR-0015, ADR-0021, ADR-0022, G14, ticket #956)."""

from collections.abc import Sequence
from datetime import datetime
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from ai_trainer.application.draft_card_questions import (
    CardQuestions,
    drop_stale_question,
    record_overridden_picks,
)
from ai_trainer.application.feedback import changed_fields
from ai_trainer.application.ports.conversation import FixedReply
from ai_trainer.application.reply.clarification import ClarificationAnswered, answer_clarification
from ai_trainer.application.reply.shared import (
    TICK,
    MessageNotFoundError,
    ReplyDone,
    ReplyFailed,
    ReplyServices,
)
from ai_trainer.domain.chat import ChatMessage, ChatRole
from ai_trainer.domain.clarification import (
    COPY_SESSION_PURPOSE,
    MACHINE_PURPOSE,
    NOT_A_MACHINE_PURPOSE,
    READING_PURPOSE,
    SPORT_PURPOSE,
    ClarificationNotFoundError,
    ClarificationResolvedError,
    StoredClarification,
)
from ai_trainer.domain.copy_request import parse_copy_session_request
from ai_trainer.domain.feedback import FeedbackKind
from ai_trainer.domain.open_card_reply import (
    ChoiceMatched,
    ChoiceNoMatch,
    DraftFilterResolved,
    has_explicit_exercise_spec,
    is_card_rejection,
    match_draft_activities,
    match_single_choice,
    parse_draft_filter,
)
from ai_trainer.domain.sports.base import ExtractionSpec
from ai_trainer.domain.sports.registry import SportRegistry
from ai_trainer.domain.training import (
    DraftConfirmedError,
    DraftDiscardedError,
    DraftNotFoundError,
    StoredDraft,
)

# Blocking single-select choice cards only. Explicitly excludes non-blocking `band` (ADR-0015)
# and card-embedded `same_session` / `exercise` / `venue` (answered directly on the draft card).
BLOCKING_SINGLE_SELECT_PURPOSES = frozenset(
    {
        COPY_SESSION_PURPOSE,
        READING_PURPOSE,
        SPORT_PURPOSE,
        MACHINE_PURPOSE,
        NOT_A_MACHINE_PURPOSE,
    }
)

_CONCURRENT_ERRORS = (
    ClarificationResolvedError,
    ClarificationNotFoundError,
    DraftConfirmedError,
    DraftDiscardedError,
    DraftNotFoundError,
    MessageNotFoundError,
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


def _should_fall_through_no_match(
    question: StoredClarification,
    text: str,
    *,
    now: datetime,
    timezone: str,
    safety_unknown: bool,
) -> bool:
    if safety_unknown or "?" in text or has_explicit_exercise_spec(text):
        return True
    if question.purpose == COPY_SESSION_PURPOSE:
        local_today = now.astimezone(ZoneInfo(timezone)).date()
        if (
            parse_copy_session_request(text, today=local_today, has_open_clarification=True)
            is not None
        ):
            return True
    return False


async def _resolve_choice_card(
    user_id: UUID,
    message: ChatMessage,
    question: StoredClarification,
    *,
    timezone: str,
    services: ReplyServices,
    safety_unknown: bool,
) -> ReplyDone | ReplyFailed | None:
    match = match_single_choice(message.text, question.clarification)
    if isinstance(match, ChoiceMatched):
        try:
            outcome = await answer_clarification(
                user_id,
                question.id,
                [match.option_id],
                timezone=timezone,
                services=services,
                reply_to=message,
            )
        except _CONCURRENT_ERRORS:
            return None
        if isinstance(outcome, ReplyFailed):
            return outcome
        assert isinstance(outcome, ClarificationAnswered)
        if not outcome.reply.messages:
            saved = await _save_fixed_reply(
                user_id, message, services.conversation.not_a_machine_question(), services
            )
            return ReplyDone(
                messages=[saved],
                drafts=outcome.reply.drafts,
                clarifications=outcome.reply.clarifications,
            )
        return outcome.reply
    if isinstance(match, ChoiceNoMatch) and _should_fall_through_no_match(
        question,
        message.text,
        now=services.clock.now(),
        timezone=timezone,
        safety_unknown=safety_unknown,
    ):
        return None
    saved = await _save_fixed_reply(
        user_id, message, services.conversation.open_card_clarify(), services
    )
    return ReplyDone(messages=[saved])


async def _after_draft_update(
    user_id: UUID,
    stored: StoredDraft,
    updated_stored: StoredDraft,
    spec: ExtractionSpec,
    services: ReplyServices,
) -> None:
    before = spec.payload_type.model_validate(stored.draft.payload).model_dump(mode="json")
    fields = changed_fields(
        stored.draft.model_copy(update={"payload": before}), updated_stored.draft
    )
    if services.feedback is not None and fields:
        await services.feedback.record_for_draft(
            user_id, FeedbackKind.DRAFT_EDITED, updated_stored, fields=fields
        )
    questions = CardQuestions(
        clarifications=services.clarifications,
        settlers=services.settlers,
        clock=services.clock,
        venue_settlers=services.venue_settlers,
    )
    if services.feedback is not None:
        await record_overridden_picks(user_id, stored, updated_stored, questions, services.feedback)
    await drop_stale_question(user_id, stored, updated_stored, questions)


async def resolve_open_turn(
    user_id: UUID,
    message: ChatMessage,
    *,
    timezone: str,
    services: ReplyServices,
    safety_unknown: bool = False,
) -> ReplyDone | ReplyFailed | None:
    """Resolve a typed reply against the current conversation's open blocking single-select
    card or latest filterable pending draft. Returns `None` to fall through to normal routing
    (including card rejection handoff to #954)."""
    if is_card_rejection(message.text):
        return None

    asked = await services.clarifications.list_shown(user_id, message.conversation_id)
    question = _open_blocking_single_select(asked)
    if question is not None:
        return await _resolve_choice_card(
            user_id,
            message,
            question,
            timezone=timezone,
            services=services,
            safety_unknown=safety_unknown,
        )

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
    try:
        names = spec.activity_names(stored.draft.payload)
    except ValidationError:
        return None
    result = match_draft_activities(command, names)
    if not isinstance(result, DraftFilterResolved):
        saved = await _save_fixed_reply(
            user_id, message, services.conversation.open_card_clarify(), services
        )
        return ReplyDone(messages=[saved])

    updated_payload = spec.apply_copied_edit(stored.draft.payload, {}, result.excluded_indices)
    updated_draft = stored.draft.model_copy(
        update={"payload": updated_payload.model_dump(mode="json")}
    )
    try:
        updated_stored = await services.drafts.update(
            user_id, stored.id, updated_draft, payload_version=spec.payload_version
        )
    except _CONCURRENT_ERRORS:
        return None
    await _after_draft_update(user_id, stored, updated_stored, spec, services)
    saved = await _save_fixed_reply(
        user_id, message, services.conversation.draft_filtered(), services
    )
    return ReplyDone(messages=[saved], drafts=(updated_stored,))
