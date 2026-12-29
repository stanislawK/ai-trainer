"""Saving a reply's parts and pending drafts atomically (PRD-0004 B1, F2, ADR-0008, ADR-0022).

A draft's settler calls finish before any row is written for that part, and its assistant line
and pending draft commit in one transaction. On failure in a multi-part reply where another
model-made part came through, the failed part is saved as `draft_failed` with Retry (#161);
when no model-made part came through, nothing is saved for it and the error propagates."""

import logging
from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from ai_trainer.application.chat import is_photo_message
from ai_trainer.application.ports.drafts import ReplyLine
from ai_trainer.application.reply.photo_fill import try_fill_photo_draft
from ai_trainer.application.reply.settle import (
    same_session_question,
    session_continuity,
    settle_draft,
)
from ai_trainer.application.reply.shared import (
    TICK,
    Answer,
    ReplyDone,
    ReplyServices,
)
from ai_trainer.application.reply.store_draft import question_on
from ai_trainer.domain.chat import ChatMessage, ChatRole
from ai_trainer.domain.clarification import (
    COPY_SESSION_PURPOSE,
    Clarification,
    ClarificationResolvedError,
    StoredClarification,
)
from ai_trainer.domain.sports.gym.names import GYM_SPORT_ID
from ai_trainer.domain.training import (
    DRAFT_FAILED_TEMPLATE_ID,
    SESSION_COPIED_TEMPLATE_ID,
    SessionDraft,
    StoredDraft,
)

logger = logging.getLogger(__name__)
_NON_MODEL_TEMPLATES = frozenset({"not_yet", DRAFT_FAILED_TEMPLATE_ID})

__all__ = [
    "draft_failed",
    "save",
]


def draft_failed(sport_id: str, services: ReplyServices) -> Answer:
    """The line saved in place of the sport's draft when its extraction failed beside a part
    that came through, so the athlete can retry that sport alone (ticket #161)."""
    fixed = services.conversation.draft_failed()
    return Answer(fixed.text, fixed.template, (sport_id,))


async def _save_plain_part(
    user_id: UUID,
    message: ChatMessage,
    answer: Answer,
    stamp: datetime,
    services: ReplyServices,
) -> tuple[ChatMessage, StoredClarification | None]:
    line = await services.chat.add(
        user_id,
        message.conversation_id,
        ChatRole.ASSISTANT,
        answer.text,
        stamp,
        sports=answer.sports,
        template_id=answer.template.id,
        template_version=answer.template.version,
        sources=answer.sources,
    )
    question = (
        None
        if answer.question is None
        else await services.clarifications.add(
            user_id,
            message.conversation_id,
            message.id,
            answer.question_purpose,
            answer.question,
            created_at=services.clock.now(),
        )
    )
    await services.conversations.touch(user_id, message.conversation_id, services.clock.now())
    return line, question


async def _prepare_draft(
    user_id: UUID,
    message: ChatMessage,
    answer: Answer,
    services: ReplyServices,
) -> tuple[StoredDraft | None, tuple[SessionDraft, Clarification | None, UUID | None, UUID | None]]:
    """Fills an empty photo draft in place or settles a new draft before any row is written."""
    assert answer.draft is not None
    sport_id, draft, payload_version = answer.draft
    is_pre_settled = answer.pre_settled or answer.pre_settled_question is not None
    if sport_id == GYM_SPORT_ID and not is_pre_settled and not is_photo_message(message.text):
        filled = await try_fill_photo_draft(
            user_id, message, draft, payload_version=payload_version, services=services
        )
        if filled is not None:
            return filled, (draft, None, None, None)
    kind, latest = await session_continuity(user_id, message, sport_id, draft, services)
    if is_pre_settled:
        settled = draft
        asks = (
            same_session_question(draft, latest, services)
            if kind == "ask" and latest is not None
            else answer.pre_settled_question
        )
    else:
        settled, asks = await settle_draft(
            user_id, sport_id, draft, kind=kind, latest=latest, services=services
        )
    extends_id = latest.id if kind == "join" and latest is not None else None
    athlete_venue_id = (
        latest.athlete_venue_id
        if kind == "join" and latest is not None and not draft.outdoors
        else None
    )
    if athlete_venue_id is not None and services.gyms is not None:
        spec = services.sports.get(sport_id).extraction
        if spec is not None and spec.reread_for_venue is not None:
            saved_gyms = await services.gyms.list(user_id)
            venue = next((g for g in saved_gyms if g.id == athlete_venue_id), None)
            reread = spec.reread_for_venue(settled.payload, venue)
            settled = settled.model_copy(update={"payload": reread.model_dump(mode="json")})
    return None, (settled, asks, extends_id, athlete_venue_id)


async def _store_draft_part(
    user_id: UUID,
    message: ChatMessage,
    answer: Answer,
    stamp: datetime,
    services: ReplyServices,
) -> tuple[ChatMessage, StoredDraft, bool]:
    assert answer.draft is not None
    sport_id, _, payload_version = answer.draft
    filled, (settled, asks, extends_id, athlete_venue_id) = await _prepare_draft(
        user_id, message, answer, services
    )
    if filled is not None:
        line, _ = await _save_plain_part(user_id, message, answer, stamp, services)
        return line, filled, False
    stored, line = await services.drafts.add_with_reply(
        user_id,
        message.conversation_id,
        message.id,
        sport_id,
        settled,
        payload_version=payload_version,
        created_at=services.clock.now(),
        reply=ReplyLine(
            text=answer.text,
            created_at=stamp,
            sports=tuple(answer.sports),
            template_id=answer.template.id,
            template_version=answer.template.version,
            sources=tuple(answer.sources),
        ),
        extends_session_id=extends_id,
        athlete_venue_id=athlete_venue_id,
        asks=asks,
        template_id=answer.template.id,
        template_version=answer.template.version,
    )
    return line, stored, True


async def _handle_failed_drafts(
    user_id: UUID,
    message: ChatMessage,
    saved: list[ChatMessage],
    drafts: list[StoredDraft],
    failed: list[tuple[datetime, str, Exception]],
    *,
    services: ReplyServices,
) -> None:
    model_made = bool(drafts) or any(part.template_id not in _NON_MODEL_TEMPLATES for part in saved)
    if not model_made:
        raise failed[0][2]
    for failed_stamp, sport_id, _ in failed:
        line, _ = await _save_plain_part(
            user_id, message, draft_failed(sport_id, services), failed_stamp, services
        )
        saved.append(line)


async def _flush_deferred_plain(
    user_id: UUID,
    message: ChatMessage,
    deferred: Sequence[tuple[datetime, Answer]],
    saved: list[ChatMessage],
    questions: list[StoredClarification],
    *,
    services: ReplyServices,
) -> None:
    for plain_stamp, plain_answer in deferred:
        line, question = await _save_plain_part(
            user_id, message, plain_answer, plain_stamp, services
        )
        saved.append(line)
        if question is not None:
            questions.append(question)


async def _abandon_superseded_copy_cards(
    user_id: UUID,
    conversation_id: UUID,
    *,
    drafts: Sequence[StoredDraft],
    questions: Sequence[StoredClarification],
    services: ReplyServices,
) -> None:
    """Abandons prior open `copy_session` cards once a follow-up turn saves a copied draft or a
    replacement `copy_session` card, preventing duplicate drafts (ADR-0015 invariant 1, #954)."""
    replaced = any(draft.template_id == SESSION_COPIED_TEMPLATE_ID for draft in drafts) or any(
        question.purpose == COPY_SESSION_PURPOSE for question in questions
    )
    if not replaced:
        return
    keep_ids = {question.id for question in questions}
    asked = await services.clarifications.list_shown(user_id, conversation_id)
    now = services.clock.now()
    for prior in asked:
        if (
            prior.status == "open"
            and prior.purpose == COPY_SESSION_PURPOSE
            and prior.id not in keep_ids
        ):
            try:
                await services.clarifications.resolve(
                    user_id, prior.id, "abandoned", option_ids=None, resolved_at=now
                )
            except ClarificationResolvedError:
                continue


async def save(
    user_id: UUID,
    message: ChatMessage,
    answers: Sequence[Answer],
    services: ReplyServices,
    *,
    after: datetime | None = None,
) -> ReplyDone:
    """A reply belongs to the message it follows (ADR-0008), so its parts are stamped right
    after that message, in its conversation, not when they were saved: a later message never
    splits them off. Each saved part moves the conversation's last activity to now (ADR-0021).
    A part's draft is stored pending, made from the athlete's message; no session is written
    (ADR-0022 invariant 3). It extends the athlete's latest session in its sport when the
    message was sent within the merge window of that session's latest log (B16), and asks
    whether it is that session when it came later that day (ticket #166). `after` stamps the
    parts after a reply already saved to the message, as a draft after its question."""
    saved: list[ChatMessage] = []
    drafts: list[StoredDraft] = []
    questions: list[StoredClarification] = []
    failed: list[tuple[datetime, str, Exception]] = []
    deferred_plain: list[tuple[datetime, Answer]] = []
    stamp: datetime = after or message.created_at
    for answer in answers:
        stamp += TICK
        if answer.draft is None:
            if answer.template.id in _NON_MODEL_TEMPLATES:
                deferred_plain.append((stamp, answer))
                continue
            line, question = await _save_plain_part(user_id, message, answer, stamp, services)
            saved.append(line)
            if question is not None:
                questions.append(question)
            continue
        sport_id = answer.draft[0]
        try:
            line, stored, needs_followup = await _store_draft_part(
                user_id, message, answer, stamp, services
            )
        except Exception as exc:
            logger.exception("failed to store draft reply part", extra={"sport_id": sport_id})
            failed.append((stamp, sport_id, exc))
            continue
        saved.append(line)
        drafts.append(stored)
        if needs_followup:
            question = await question_on(user_id, stored, services)
            await services.conversations.touch(
                user_id, message.conversation_id, services.clock.now()
            )
            if question is not None:
                questions.append(question)
    if failed:
        await _handle_failed_drafts(user_id, message, saved, drafts, failed, services=services)
    await _flush_deferred_plain(
        user_id, message, deferred_plain, saved, questions, services=services
    )
    if failed or deferred_plain:
        saved.sort(key=lambda part: part.created_at)
    await _abandon_superseded_copy_cards(
        user_id,
        message.conversation_id,
        drafts=drafts,
        questions=questions,
        services=services,
    )
    return ReplyDone(messages=saved, drafts=tuple(drafts), clarifications=tuple(questions))
