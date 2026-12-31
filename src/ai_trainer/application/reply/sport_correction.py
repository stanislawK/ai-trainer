"""An arrival at a gym once read as an exercise, put right when the athlete types that it is not an
exercise and names the sport (PRD 0015 B17, B23, B29, ADR-0015, #1027). Code reads it."""

from contextlib import suppress
from dataclasses import dataclass
from uuid import UUID

from ai_trainer.application.drafts import discard_draft
from ai_trainer.application.reply.shared import ReplyDone, ReplyServices
from ai_trainer.application.reply.venue_proposal import arrived, propose_venue
from ai_trainer.domain.chat import ChatMessage
from ai_trainer.domain.clarification import EXERCISE_PURPOSE, ClarificationResolvedError
from ai_trainer.domain.training import DraftConfirmedError
from ai_trainer.domain.venues import VenueArrival


@dataclass(frozen=True, slots=True)
class RejectedCard:
    """The open exercise question the athlete rejected, its draft, and the arrival the draft's own
    message was."""

    question_id: UUID
    draft_id: UUID
    sport_id: str
    arrival: VenueArrival


async def rejected_card(
    user_id: UUID, message: ChatMessage, services: ReplyServices
) -> RejectedCard | None:
    """The latest card in the message's chat that the message rejects as no exercise but an arrival
    of the sport it names; none while the venue proposal is off. A discarded draft still counts, so
    a recovery cut short is finished by the same words."""
    claimed = {
        plugin.id
        for plugin in services.sports.all()
        if plugin.arrival is not None and plugin.arrival.claims_correction(message.text)
    }
    if services.venue_proposals is None or not claimed:
        return None
    shown = await services.drafts.list_shown(user_id, message.conversation_id)
    unconfirmed = {draft.id: draft for draft in shown if draft.status != "confirmed"}
    asked = await services.clarifications.list_shown(user_id, message.conversation_id)
    for question in reversed(asked):
        if question.purpose != EXERCISE_PURPOSE or question.status != "open":
            continue
        draft = unconfirmed.get(question.draft_id) if question.draft_id is not None else None
        opener = await services.chat.get(user_id, draft.message_id) if draft is not None else None
        found = arrived(opener.text, services) if opener is not None else None
        if draft is not None and found is not None and found[0] in claimed:
            return RejectedCard(question.id, draft.id, *found)
    return None


async def recover_arrival(
    user_id: UUID, message: ChatMessage, rejected: RejectedCard, services: ReplyServices
) -> ReplyDone | None:
    """The mistaken draft discarded and its arrival's gym proposed as the reply to `message`; none,
    with nothing changed, when the draft was confirmed meanwhile. The question closes last, so
    after a failure before it the athlete can type the correction again."""
    try:
        await discard_draft(
            user_id,
            rejected.draft_id,
            drafts=services.drafts,
            clock=services.clock,
            feedback=services.feedback,
        )
    except DraftConfirmedError:
        return None
    done = await propose_venue(user_id, message, rejected.sport_id, rejected.arrival, services)
    # Answered meanwhile in another tab: its answer stands, on a draft that is gone.
    with suppress(ClarificationResolvedError):
        await services.clarifications.resolve(
            user_id,
            rejected.question_id,
            "abandoned",
            option_ids=None,
            resolved_at=services.clock.now(),
        )
    return done
