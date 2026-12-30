"""The questions a reply asks (ADR-0015): the sport question on a log whose sport stays split
(B17, B23), resumed by the tap; a reading question, which resumes its sport's extraction with
the pick (ticket #164); and a draft's same-session question, which the tap settles (B16,
ticket #166)."""

from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace
from uuid import UUID

from ai_trainer.application.reply.band_question import BandPlaced, answer_band, skip_band
from ai_trainer.application.reply.copy_session import answer_copy_session
from ai_trainer.application.reply.extract import extract
from ai_trainer.application.reply.machine_question import (
    answer_photo_choice,
    record_choice,
    save_resumed_answer,
)
from ai_trainer.application.reply.settle import only_gym_for_draft
from ai_trainer.application.reply.shared import (
    TICK,
    ReplyDone,
    ReplyFailed,
    ReplyServices,
    find_message,
    reply_context,
)
from ai_trainer.domain.chat import ChatMessage, ChatRole
from ai_trainer.domain.clarification import (
    BAND_PURPOSE,
    COPY_SESSION_PURPOSE,
    EXERCISE_PURPOSE,
    KEEP_NAME_OPTION,
    MACHINE_PURPOSE,
    NEW_SESSION_OPTION,
    NOT_A_MACHINE_PURPOSE,
    READING_PURPOSE,
    SAME_SESSION_PURPOSE,
    SPORT_PURPOSE,
    ChoiceOption,
    Clarification,
    ClarificationNotFoundError,
    ClarificationResolvedError,
    StoredClarification,
    UnknownOptionError,
)
from ai_trainer.domain.conversation import LOG_KIND
from ai_trainer.domain.exercises import MAX_EXERCISE_NAME, ExerciseNameError
from ai_trainer.domain.training import SessionDraft, StoredDraft

_ANSWERED_PURPOSES = (
    SPORT_PURPOSE,
    READING_PURPOSE,
    SAME_SESSION_PURPOSE,
    EXERCISE_PURPOSE,
    BAND_PURPOSE,
    MACHINE_PURPOSE,
    NOT_A_MACHINE_PURPOSE,
    COPY_SESSION_PURPOSE,
)


@dataclass(frozen=True, slots=True)
class SessionSettled:
    """A question on a draft's card as answered: the pending draft, now extending the session the
    athlete picked (ticket #166) or settled on the name they answered about (ticket #397)."""

    draft: StoredDraft


@dataclass(frozen=True, slots=True)
class ClarificationAnswered:
    """The question as answered, and the reply its answer resumed: the draft's intro line and
    the pending draft in the chosen sport."""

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


def _chosen(question: StoredClarification, option_ids: Sequence[str]) -> str:
    """The one option the athlete tapped. The option ID is trusted, label text never is: an ID
    the question did not offer is an error, not a guess (ADR-0015 invariant 4)."""
    offered = {option.id for option in question.clarification.options}
    if len(option_ids) != 1 or option_ids[0] not in offered:
        raise UnknownOptionError(option_ids)
    return option_ids[0]


async def answer_clarification(
    user_id: UUID,
    clarification_id: UUID,
    option_ids: Sequence[str],
    *,
    timezone: str,
    services: ReplyServices,
    reply_to: ChatMessage | None = None,
) -> ClarificationAnswered | SessionSettled | BandPlaced | ReplyFailed:
    """Resumes the extraction the question blocked with the tapped sport (B23, ADR-0015), or,
    for a reading question, in the sport that asked with the tapped reading, which can then only
    draft (ticket #164). The question is answered, and its reply stored, only once the
    extraction came through, so a failed one leaves the card to tap again; two taps at once
    leave one draft, because the second finds the question already answered before anything is
    written. A sport answered may ask how to read the log next. A same-session question settles
    its draft instead (ticket #166). Raises `ClarificationNotFoundError`,
    `ClarificationResolvedError` or `UnknownOptionError` (nothing is called or written then),
    and `MessageNotFoundError` for a log past its conversation's retention."""
    question = await services.clarifications.get(user_id, clarification_id)
    if question.purpose not in _ANSWERED_PURPOSES:
        raise ClarificationNotFoundError(clarification_id)
    if question.purpose == READING_PURPOSE and question.clarification.sport is None:
        raise ClarificationNotFoundError(clarification_id)
    if question.status != "open":
        raise ClarificationResolvedError(clarification_id)
    if question.purpose == BAND_PURPOSE:
        placed = await answer_band(user_id, question, option_ids, services=services)
        await record_choice(
            user_id, question, template_id=None, template_version=None, services=services
        )
        return placed
    if question.purpose in (SAME_SESSION_PURPOSE, EXERCISE_PURPOSE):
        settled = await _settle_on_card(user_id, question, option_ids, services)
        return await _recorded(user_id, question, settled, services)
    if question.purpose in (NOT_A_MACHINE_PURPOSE, MACHINE_PURPOSE):
        picked = _chosen(question, option_ids)
        photo_outcome = await answer_photo_choice(
            user_id, question, picked, timezone=timezone, services=services
        )
        if isinstance(photo_outcome, ReplyFailed):
            return photo_outcome
        resolved, reply = photo_outcome
        return ClarificationAnswered(clarification=resolved, reply=reply)
    if question.purpose == COPY_SESSION_PURPOSE:
        picked = _chosen(question, option_ids)
        resolved, reply = await answer_copy_session(
            user_id, question, picked, timezone=timezone, services=services, reply_to=reply_to
        )
        return ClarificationAnswered(clarification=resolved, reply=reply)
    picked = _chosen(question, option_ids)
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


async def _recorded(
    user_id: UUID, question: StoredClarification, settled: SessionSettled, services: ReplyServices
) -> SessionSettled:
    """An answer on a draft's card, once its feedback event is recorded."""
    await record_choice(
        user_id,
        question,
        template_id=settled.draft.template_id,
        template_version=settled.draft.template_version,
        services=services,
    )
    return settled


async def _settle_on_card(
    user_id: UUID,
    question: StoredClarification,
    option_ids: Sequence[str],
    services: ReplyServices,
) -> SessionSettled:
    picked = _chosen(question, option_ids)
    if question.purpose == EXERCISE_PURPOSE:
        return await _settle_name(user_id, question, picked, services)
    return await _settle_session(user_id, question, picked, services)


async def _next_on_card(
    user_id: UUID,
    draft: StoredDraft,
    services: ReplyServices,
    *,
    answering: Collection[str] = (),
) -> Clarification | None:
    """The card's next question, if its sport has one: a name not yet asked about, or passed over
    with "Let me type instead", which isn't asked again on this draft (ticket #397). `answering`
    are the names the answer in hand settles. A draft copied from a past session is pre-settled
    and never triggers exercise questions (ADR-0031, ticket #953)."""
    if draft.draft.copied_from is not None:
        return None
    settler = services.settlers.get(draft.sport_id)
    if settler is None:
        return None
    asked = await services.clarifications.list_shown(user_id, draft.conversation_id)
    # Only the athlete's own skip stores an empty answer: a question dropped by an edit or a
    # sport change has none, and its name may still be asked.
    skipped = {
        question.clarification.subject
        for question in asked
        if question.draft_id == draft.id
        and question.answer_option_ids == ()
        and question.clarification.subject is not None
    }
    return await settler.next_question(user_id, draft.draft, settled={*skipped, *answering})


async def _settle_session(
    user_id: UUID,
    question: StoredClarification,
    picked: str,
    services: ReplyServices,
) -> SessionSettled:
    """The tap on a draft's same-session question (B16, ticket #166): "Add" makes the draft
    extend the session the option names, "New session" makes it extend none, and the card asks
    its next question, if any. Nothing else is written; the athlete still confirms (ADR-0014
    invariant 5)."""
    if question.draft_id is None:
        raise ClarificationNotFoundError(question.id)
    stored = await services.drafts.get(user_id, question.draft_id)
    only_gym = (
        await only_gym_for_draft(user_id, stored.sport_id, stored.draft, services)
        if picked == NEW_SESSION_OPTION and stored.athlete_venue_id is None
        else None
    )
    draft = await services.drafts.settle_session(
        user_id,
        question.draft_id,
        question.id,
        picked,
        extends_session_id=None if picked == NEW_SESSION_OPTION else UUID(picked),
        athlete_venue_id=only_gym,
        answered_at=services.clock.now(),
        asks=await _next_on_card(user_id, stored, services),
    )
    return SessionSettled(draft=draft)


async def _settle_name(
    user_id: UUID,
    question: StoredClarification,
    picked: str | None,
    services: ReplyServices,
    *,
    typed_name: str | None = None,
) -> SessionSettled:
    """A tap on a draft's exercise question (B37, ticket #397), "Let me type instead" with
    `picked` `None`, or the card's name field with `typed_name` (ticket #402): the question
    closes, a tap or a name settles every entry of the name, and the card asks its next question,
    if any. No alias or exercise is written before the confirm. Raises as `settle_name` does, and
    `ClarificationNotFoundError` for a question that names no draft or whose draft's sport settles
    nothing."""
    subject = question.clarification.subject
    if question.draft_id is None or subject is None:
        raise ClarificationNotFoundError(question.id)
    if question.status != "open":
        raise ClarificationResolvedError(question.id)
    stored = await services.drafts.get(user_id, question.draft_id)
    settler = services.settlers.get(stored.sport_id)
    if settler is None:
        raise ClarificationNotFoundError(question.id)

    def settle(draft: SessionDraft) -> SessionDraft:
        if typed_name is not None:
            return settler.typed(draft, subject, typed_name)
        return draft if picked is None else settler.answered(draft, subject, picked)

    answering = (subject,) if typed_name is None else (subject, typed_name)
    draft = await services.drafts.settle_name(
        user_id,
        question.draft_id,
        question.id,
        option_id=picked,
        settle=settle,
        asks=await _next_on_card(user_id, stored, services, answering=answering),
        answered_at=services.clock.now(),
        typed_name=typed_name,
    )
    return SessionSettled(draft=draft)


async def open_exercise_question(
    user_id: UUID, clarification_id: UUID, *, services: ReplyServices
) -> StoredClarification:
    """The open exercise question the card's name field belongs to (ticket #402). Raises
    `ClarificationNotFoundError` for another user's or any other kind of question, and
    `ClarificationResolvedError` for one already closed."""
    question = await services.clarifications.get(user_id, clarification_id)
    if question.purpose != EXERCISE_PURPOSE:
        raise ClarificationNotFoundError(clarification_id)
    if question.status != "open":
        raise ClarificationResolvedError(clarification_id)
    return question


async def keep_typed_name(
    user_id: UUID, clarification_id: UUID, name: str, *, services: ReplyServices
) -> SessionSettled:
    """ "Use this name" on the exercise card (F23, ADR-0015, ticket #402): like "Keep my name", with
    the name the athlete typed, so a confirm makes the custom exercise and it isn't asked about
    again (B37). The question's answer is still the `keep` option's ID (invariant 4). Raises
    `ExerciseNameError` for a blank or too long name, or one holding a NUL, which PostgreSQL can't
    store in a JSONB document, with nothing written, and as `open_exercise_question` and
    `_settle_name` do."""
    question = await open_exercise_question(user_id, clarification_id, services=services)
    typed_name = name.strip()
    if not typed_name or len(typed_name) > MAX_EXERCISE_NAME or "\x00" in typed_name:
        raise ExerciseNameError
    settled = await _settle_name(
        user_id, question, KEEP_NAME_OPTION, services, typed_name=typed_name
    )
    return await _recorded(user_id, question, settled, services)


async def abandon_clarification(
    user_id: UUID, clarification_id: UUID, *, services: ReplyServices
) -> StoredClarification | SessionSettled | BandPlaced:
    """ "Let me type instead" (F9): closes the question with no answer, and nothing else is
    written. On a draft's exercise question the answer is the draft, whose card asks about its
    next name, if any (ticket #397). A question that offers no such escape, as a same-session one
    (ticket #166), can't be skipped this way, so it is not found. Raises
    `ClarificationNotFoundError` or `ClarificationResolvedError`, and on a draft's question
    `DraftNotFoundError`, `DraftConfirmedError` or `DraftDiscardedError`."""
    question = await services.clarifications.get(user_id, clarification_id)
    if not (question.clarification.allow_free_text or question.clarification.skippable):
        raise ClarificationNotFoundError(clarification_id)
    if question.purpose == BAND_PURPOSE:
        return await skip_band(user_id, question, services=services)
    if question.purpose == EXERCISE_PURPOSE:
        return await _settle_name(user_id, question, None, services)
    return await services.clarifications.resolve(
        user_id,
        clarification_id,
        "abandoned",
        option_ids=None,
        resolved_at=services.clock.now(),
    )
