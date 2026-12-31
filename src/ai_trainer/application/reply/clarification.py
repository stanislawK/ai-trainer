"""The questions a reply asks (ADR-0015): the sport question on a log whose sport stays split
(B17, B23), resumed by the tap; a reading question, which resumes its sport's extraction with
the pick (ticket #164); a question on a draft's card, which `card_question` settles; and the
gym an arrival names, which the tap confirms (#1026)."""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from uuid import UUID

from ai_trainer.application.reply.band_question import BandPlaced, answer_band, skip_band
from ai_trainer.application.reply.card_question import (
    CARD_PURPOSES,
    SessionSettled,
    chosen,
    settle_on_card,
    skip_on_card,
)
from ai_trainer.application.reply.copy_session import answer_copy_session
from ai_trainer.application.reply.extract import extract
from ai_trainer.application.reply.machine_question import (
    answer_photo_choice,
    record_choice,
    save_resumed_answer,
)
from ai_trainer.application.reply.shared import (
    TICK,
    ReplyDone,
    ReplyFailed,
    ReplyServices,
    find_message,
    reply_context,
)
from ai_trainer.application.reply.venue_proposal import answer_proposal
from ai_trainer.domain.chat import ChatMessage, ChatRole
from ai_trainer.domain.clarification import (
    BAND_PURPOSE,
    COPY_SESSION_PURPOSE,
    MACHINE_PURPOSE,
    NOT_A_MACHINE_PURPOSE,
    READING_PURPOSE,
    SPORT_PURPOSE,
    VENUE_PROPOSAL_PURPOSE,
    ChoiceOption,
    Clarification,
    ClarificationNotFoundError,
    ClarificationResolvedError,
    StoredClarification,
    UnknownOptionError,
)
from ai_trainer.domain.conversation import LOG_KIND

_ANSWERED_PURPOSES = (
    SPORT_PURPOSE,
    READING_PURPOSE,
    *CARD_PURPOSES,
    BAND_PURPOSE,
    MACHINE_PURPOSE,
    NOT_A_MACHINE_PURPOSE,
    COPY_SESSION_PURPOSE,
    VENUE_PROPOSAL_PURPOSE,
)


@dataclass(frozen=True, slots=True)
class ClarificationAnswered:
    """The question as answered, and the reply its answer resumed: the draft's intro line and
    the pending draft in the chosen sport, or no message for a gym an arrival names (#1026), whose
    question is still open after "Another gym" (#1028)."""

    clarification: StoredClarification
    reply: ReplyDone


async def ask_sport(
    user_id: UUID, message: ChatMessage, sports: Sequence[str], services: ReplyServices
) -> ReplyDone:
    """The question as the reply to the athlete's log, and its open `clarifications` row. No
    draft and no session is written before the athlete picks (ADR-0015 invariant 3)."""
    question = services.conversation.sport_question()
    saved = await services.chat.add(
        user_id,
        message.conversation_id,
        ChatRole.ASSISTANT,
        question.text,
        message.created_at + TICK,
        template_id=question.template.id,
        template_version=question.template.version,
    )
    asked = await services.clarifications.add(
        user_id,
        message.conversation_id,
        message.id,
        SPORT_PURPOSE,
        Clarification(
            question=question.text,
            options=tuple(
                ChoiceOption(id=sport, copy_key=services.sports.get(sport).label_key)
                for sport in sports
            ),
            pending=LOG_KIND,
        ),
        created_at=services.clock.now(),
    )
    await services.conversations.touch(user_id, message.conversation_id, services.clock.now())
    return ReplyDone(messages=[saved], clarifications=(asked,))


async def _open_question(
    user_id: UUID, clarification_id: UUID, services: ReplyServices
) -> StoredClarification:
    """The user's question, still open and of a kind an answer settles."""
    question = await services.clarifications.get(user_id, clarification_id)
    if question.purpose not in _ANSWERED_PURPOSES or (
        question.purpose == READING_PURPOSE and question.clarification.sport is None
    ):
        raise ClarificationNotFoundError(clarification_id)
    if question.status != "open":
        raise ClarificationResolvedError(clarification_id)
    return question


async def _answer_gym(
    user_id: UUID,
    question: StoredClarification,
    option_ids: Sequence[str],
    gym_name: str | None,
    services: ReplyServices,
) -> ClarificationAnswered:
    """An arrival's gym confirmed or picked; "Another gym" is no answer yet, so it records none."""
    picked = chosen(question, option_ids)
    settled = await answer_proposal(user_id, question, picked, gym_name, services)
    if settled.status == "answered":
        await record_choice(
            user_id, settled, template_id=None, template_version=None, services=services
        )
    return ClarificationAnswered(clarification=settled, reply=ReplyDone(messages=[]))


async def answer_clarification(
    user_id: UUID,
    clarification_id: UUID,
    option_ids: Sequence[str],
    *,
    timezone: str,
    services: ReplyServices,
    reply_to: ChatMessage | None = None,
    gym_name: str | None = None,
) -> ClarificationAnswered | SessionSettled | BandPlaced | ReplyFailed:
    """Resumes the extraction the question blocked with the tapped sport (B23, ADR-0015), or,
    for a reading question, in the sport that asked with the tapped reading, which can then only
    draft (ticket #164). The question is answered, and its reply stored, only once the
    extraction came through, so a failed one leaves the card to tap again; two taps at once
    leave one draft, because the second finds the question already answered before anything is
    written. A sport answered may ask how to read the log next. A question on a draft's card
    settles its draft instead (tickets #166, #397, #981), and a proposed gym is confirmed with no
    model call (#1026), under `gym_name` when the athlete edited it, or stays open on the typed
    name after "Another gym" (#1028). Raises `ClarificationNotFoundError`,
    `ClarificationResolvedError` or `UnknownOptionError` (nothing is called or written then),
    and `MessageNotFoundError` for a log past its conversation's retention."""
    question = await _open_question(user_id, clarification_id, services)
    if gym_name is not None and question.purpose != VENUE_PROPOSAL_PURPOSE:
        raise UnknownOptionError(option_ids)
    if question.purpose == BAND_PURPOSE:
        placed = await answer_band(user_id, question, option_ids, services=services)
        await record_choice(
            user_id, question, template_id=None, template_version=None, services=services
        )
        return placed
    if question.purpose in CARD_PURPOSES:
        return await settle_on_card(user_id, question, option_ids, services)
    if question.purpose == VENUE_PROPOSAL_PURPOSE:
        return await _answer_gym(user_id, question, option_ids, gym_name, services)
    if question.purpose in (NOT_A_MACHINE_PURPOSE, MACHINE_PURPOSE):
        picked = chosen(question, option_ids)
        photo_outcome = await answer_photo_choice(
            user_id, question, picked, timezone=timezone, services=services
        )
        if isinstance(photo_outcome, ReplyFailed):
            return photo_outcome
        resolved, reply = photo_outcome
        return ClarificationAnswered(clarification=resolved, reply=reply)
    if question.purpose == COPY_SESSION_PURPOSE:
        picked = chosen(question, option_ids)
        resolved, reply = await answer_copy_session(
            user_id, question, picked, timezone=timezone, services=services, reply_to=reply_to
        )
        return ClarificationAnswered(clarification=resolved, reply=reply)
    picked = chosen(question, option_ids)
    reading = question.purpose == READING_PURPOSE
    sport = question.clarification.sport if reading else picked
    assert sport is not None  # a reading question names its sport, checked above
    message = await find_message(
        user_id, question.message_id, chat=services.chat, conversations=services.conversations
    )
    # Read as of when the log was sent, as a sport change and a retry are, so an answer the
    # next morning still dates "last night" from the log (ADR-0014, ticket #166).
    context = replace(
        await reply_context(user_id, message, timezone, services), now=message.created_at
    )
    option = next(option for option in question.clarification.options if option.id == picked)
    answer = await extract(context, sport, services, answer=option if reading else None)
    if isinstance(answer, ReplyFailed):
        return answer
    resolved, reply = await save_resumed_answer(
        user_id,
        question,
        message=message,
        picked=picked,
        answer=answer,
        services=services,
        reply_to=reply_to,
    )
    return ClarificationAnswered(clarification=resolved, reply=reply)


async def abandon_clarification(
    user_id: UUID, clarification_id: UUID, *, services: ReplyServices
) -> StoredClarification | SessionSettled | BandPlaced:
    """ "Let me type instead" (F9): closes the question with no answer, and nothing else is
    written. On a draft's exercise question the answer is the draft, whose card asks about its
    next name, if any (ticket #397); on its gym question, the draft with no gym (#981). A
    question that offers no such escape, as a same-session one (ticket #166), can't be skipped
    this way, so it is not found. Raises
    `ClarificationNotFoundError` or `ClarificationResolvedError`, and on a draft's question
    `DraftNotFoundError`, `DraftConfirmedError` or `DraftDiscardedError`."""
    question = await services.clarifications.get(user_id, clarification_id)
    if not (question.clarification.allow_free_text or question.clarification.skippable):
        raise ClarificationNotFoundError(clarification_id)
    if question.purpose == BAND_PURPOSE:
        return await skip_band(user_id, question, services=services)
    if question.purpose in CARD_PURPOSES:
        return await skip_on_card(user_id, question, services)
    return await services.clarifications.resolve(
        user_id,
        clarification_id,
        "abandoned",
        option_ids=None,
        resolved_at=services.clock.now(),
    )
