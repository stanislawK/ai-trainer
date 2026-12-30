"""Storing one pending draft outside a full reply (ADR-0022), as a Retry does, and reading the
question still open on a draft's card."""

from uuid import UUID

from ai_trainer.application.chat import is_photo_message
from ai_trainer.application.ports.conversation import TemplateRef
from ai_trainer.application.reply.photo_fill import try_fill_photo_draft
from ai_trainer.application.reply.settle import (
    draft_gym,
    only_gym_for_draft,
    reread_for_gym,
    same_session_question,
    session_continuity,
    settle_draft,
)
from ai_trainer.application.reply.shared import ReplyServices
from ai_trainer.domain.chat import ChatMessage
from ai_trainer.domain.clarification import Clarification, StoredClarification
from ai_trainer.domain.sports.gym.names import GYM_SPORT_ID
from ai_trainer.domain.training import SessionDraft, StoredDraft


async def store_draft(
    user_id: UUID,
    message: ChatMessage,
    *,
    sport_id: str,
    draft: SessionDraft,
    payload_version: int,
    template: TemplateRef,
    services: ReplyServices,
    venue_id: UUID | None = None,
    pre_settled: bool = False,
    pre_settled_question: Clarification | None = None,
) -> tuple[StoredDraft, StoredClarification | None]:
    """The pending draft, extending the session it joins, and the same-session question on
    its card when it came later that day, stored with it in one transaction; the question
    extends nothing (ADR-0014 invariant 5). It records the extraction `template` it came from
    (ADR-0034), and is at `venue_id`, the gym its log names (#976). A follow-up
    gym text log in the merge window fills an empty-sets photo draft in place (B47,
    ADR-0037)."""
    is_pre_settled = pre_settled or pre_settled_question is not None
    if sport_id == GYM_SPORT_ID and not is_pre_settled and not is_photo_message(message.text):
        filled = await try_fill_photo_draft(
            user_id, message, draft, payload_version=payload_version, services=services
        )
        if filled is not None:
            return filled, None
    kind, latest = await session_continuity(
        user_id, message, sport_id, draft, services, venue_id=venue_id
    )
    if is_pre_settled:
        settled = draft
        asks = (
            same_session_question(draft, latest, services)
            if kind == "ask" and latest is not None
            else pre_settled_question
        )
    else:
        settled, asks = await settle_draft(
            user_id, sport_id, draft, kind=kind, latest=latest, services=services
        )
    extends_id = latest.id if kind == "join" and latest is not None else None
    athlete_venue_id = draft_gym(draft, named=venue_id, kind=kind, latest=latest)
    if athlete_venue_id is None and kind == "new":
        athlete_venue_id = await only_gym_for_draft(user_id, sport_id, settled, services)
    settled = await reread_for_gym(user_id, sport_id, settled, athlete_venue_id, services)
    stored = await services.drafts.add(
        user_id,
        message.conversation_id,
        message.id,
        sport_id,
        settled,
        payload_version=payload_version,
        created_at=services.clock.now(),
        extends_session_id=extends_id,
        athlete_venue_id=athlete_venue_id,
        asks=asks,
        template_id=template.id,
        template_version=template.version,
    )
    return stored, await question_on(user_id, stored, services)


async def question_on(
    user_id: UUID, draft: StoredDraft, services: ReplyServices
) -> StoredClarification | None:
    """The question still open on the draft's card, if it asks one."""
    asked = await services.clarifications.list_shown(user_id, draft.conversation_id)
    return next(
        (
            question
            for question in asked
            if question.draft_id == draft.id and question.status == "open"
        ),
        None,
    )
