"""What an edit to a draft does to its card's questions: the picks it undid (ticket #399), a
question about a name it took off the card (ticket #397) and one about gyms that no longer fit
(ticket #981)."""

from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from uuid import UUID

from ai_trainer.application.feedback import FeedbackRecorder
from ai_trainer.application.ports.clarifications import ClarificationRepositoryPort
from ai_trainer.application.ports.clock import ClockPort
from ai_trainer.application.ports.draft_settling import DraftSettlerPort
from ai_trainer.application.venue_settling import VenueSettlerPort
from ai_trainer.domain.clarification import (
    ANOTHER_GYM_OPTION,
    OUTDOORS_OPTION,
    VENUE_PURPOSE,
    ClarificationResolvedError,
)
from ai_trainer.domain.feedback import FeedbackKind
from ai_trainer.domain.training import StoredDraft


@dataclass(frozen=True, slots=True)
class CardQuestions:
    """What an edit needs to drop a question it left with nothing to ask (tickets #397, #981)."""

    clarifications: ClarificationRepositoryPort
    settlers: Mapping[str, DraftSettlerPort]
    clock: ClockPort
    venue_settlers: Mapping[str, VenueSettlerPort] = field(default_factory=dict)


async def record_overridden_picks(
    user_id: UUID,
    before: StoredDraft,
    saved: StoredDraft,
    questions: CardQuestions,
    feedback: FeedbackRecorder,
) -> None:
    """One `decision_overridden` event per Jev decision whose pick the edit undid (ADR-0034,
    ticket #399), naming the decision and the field, never the exercise."""
    settler = questions.settlers.get(saved.sport_id)
    if settler is None:
        return
    for decision in settler.overridden_picks(before.draft.payload, saved.draft.payload):
        await feedback.record(
            user_id,
            FeedbackKind.DECISION_OVERRIDDEN,
            template_id=decision.decision_id,
            template_version=decision.version,
            fields=decision.fields,
        )


async def drop_stale_question(
    user_id: UUID, before: StoredDraft, draft: StoredDraft, questions: CardQuestions
) -> None:
    """An edit asks about no name it typed (ticket #397), but a question about a name it took off
    the card would hold the Confirm back over nothing, so it is closed, and the card moves on to
    the next name it was already waiting to ask about. A tap that got there first closed it
    already, and asked its own next question. A gym question goes the same way (#981)."""
    await _drop_unfitting_gym_question(user_id, draft, questions)
    settler = questions.settlers.get(draft.sport_id)
    if settler is None:
        return
    asked = [
        question
        for question in await questions.clarifications.list_shown(user_id, draft.conversation_id)
        if question.draft_id == draft.id
    ]
    stale = [
        question
        for question in asked
        if question.status == "open"
        and question.clarification.subject is not None
        and not settler.mentions(draft.draft.payload, question.clarification.subject)
    ]
    for question in stale:
        try:
            await questions.clarifications.resolve(
                user_id,
                question.id,
                "abandoned",
                option_ids=None,
                resolved_at=questions.clock.now(),
            )
        except ClarificationResolvedError:
            return
    if not stale:
        return
    # Names typed in this edit are typed-only (ADR-0015 #397 amendment), and so are the ones the
    # athlete passed over with "Let me type instead".
    typed_now = settler.names(draft.draft.payload) - settler.names(before.draft.payload)
    passed_over = {
        question.clarification.subject
        for question in asked
        if question.answer_option_ids == () and question.clarification.subject is not None
    }
    following = await settler.next_question(
        user_id, draft.draft, settled={*typed_now, *passed_over}
    )
    if following is not None:
        await questions.clarifications.add(
            user_id,
            draft.conversation_id,
            draft.message_id,
            following.card_purpose,
            following,
            created_at=questions.clock.now(),
            draft_id=draft.id,
        )


async def _drop_unfitting_gym_question(
    user_id: UUID, draft: StoredDraft, questions: CardQuestions
) -> None:
    """Closes the draft's open gym question when a gym it offers no longer fits the edited draft
    (ADR-0015, ticket #981). The edit asks nothing new and fills no gym in: the venue bar does."""
    settler = questions.venue_settlers.get(draft.sport_id)
    if settler is None:
        return
    for question in await questions.clarifications.list_shown(user_id, draft.conversation_id):
        if (question.draft_id, question.purpose, question.status) != (
            draft.id,
            VENUE_PURPOSE,
            "open",
        ):
            continue
        fitting = {str(gym.id) for gym in await settler.several_gyms(user_id, draft.draft)}
        offered = {option.id for option in question.clarification.options}
        if offered - {OUTDOORS_OPTION, ANOTHER_GYM_OPTION} <= fitting:
            return
        with suppress(ClarificationResolvedError):  # a tap got there first
            await questions.clarifications.resolve(
                user_id,
                question.id,
                "abandoned",
                option_ids=None,
                resolved_at=questions.clock.now(),
            )
