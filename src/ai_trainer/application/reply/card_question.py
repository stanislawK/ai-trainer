"""The questions on a draft's card (ADR-0015), which the tap settles on the draft itself: whether
it is the same session as an earlier one (B16, ticket #166), which exercise a typed name is (B37,
ticket #397), and which gym it was at (B29, ticket #981)."""

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from uuid import UUID

from ai_trainer.application.ports.drafts import GymAnswer, GymSettle
from ai_trainer.application.reply.machine_question import record_choice
from ai_trainer.application.reply.settle import gym_answered, venue_question
from ai_trainer.application.reply.shared import ReplyServices
from ai_trainer.domain.clarification import (
    ANOTHER_GYM_OPTION,
    EXERCISE_PURPOSE,
    KEEP_NAME_OPTION,
    NEW_SESSION_OPTION,
    OUTDOORS_OPTION,
    SAME_SESSION_PURPOSE,
    VENUE_PURPOSE,
    Clarification,
    ClarificationNotFoundError,
    ClarificationResolvedError,
    StoredClarification,
    UnknownOptionError,
)
from ai_trainer.domain.exercises import MAX_EXERCISE_NAME, ExerciseNameError
from ai_trainer.domain.training import SessionDraft, StoredDraft
from ai_trainer.domain.venues import Venue

CARD_PURPOSES = (SAME_SESSION_PURPOSE, EXERCISE_PURPOSE, VENUE_PURPOSE)


@dataclass(frozen=True, slots=True)
class SessionSettled:
    """A question on a draft's card as answered: the pending draft, now extending the session the
    athlete picked (ticket #166), settled on the name they answered about (ticket #397) or at the
    gym they picked (ticket #981)."""

    draft: StoredDraft


def chosen(question: StoredClarification, option_ids: Sequence[str]) -> str:
    """The one option the athlete tapped. The option ID is trusted, label text never is: an ID
    the question did not offer is an error, not a guess (ADR-0015 invariant 4)."""
    offered = {option.id for option in question.clarification.options}
    if len(option_ids) != 1 or option_ids[0] not in offered:
        raise UnknownOptionError(option_ids)
    return option_ids[0]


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


async def settle_on_card(
    user_id: UUID,
    question: StoredClarification,
    option_ids: Sequence[str],
    services: ReplyServices,
) -> SessionSettled:
    """The tap on a question on a draft's card, by what it asks. Raises `UnknownOptionError` for
    an option it never offered, and as its draft's change does; nothing is written then."""
    picked = chosen(question, option_ids)
    if question.purpose == EXERCISE_PURPOSE:
        settled = await _settle_name(user_id, question, picked, services)
    elif question.purpose == VENUE_PURPOSE:
        settled = await _settle_venue(user_id, question, picked, services)
    else:
        settled = await _settle_session(user_id, question, picked, services)
    return await _recorded(user_id, question, settled, services)


async def skip_on_card(
    user_id: UUID, question: StoredClarification, services: ReplyServices
) -> SessionSettled:
    """ "Let me type instead" on a question on a draft's card (tickets #397, #981)."""
    if question.purpose == VENUE_PURPOSE:
        return await _settle_venue(user_id, question, None, services)
    return await _settle_name(user_id, question, None, services)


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
    settle_gym = None
    if picked == NEW_SESSION_OPTION and stored.athlete_venue_id is None:
        asked = await services.clarifications.list_shown(user_id, stored.conversation_id)
        settle_gym = _gym_or_question(
            stored.sport_id, services, may_ask=not gym_answered(asked, stored.id)
        )
    draft = await services.drafts.settle_session(
        user_id,
        question.draft_id,
        question.id,
        picked,
        extends_session_id=None if picked == NEW_SESSION_OPTION else UUID(picked),
        settle_gym=settle_gym,
        answered_at=services.clock.now(),
        asks=await _next_on_card(user_id, stored, services),
    )
    return SessionSettled(draft=draft)


def _gym_or_question(sport_id: str, services: ReplyServices, *, may_ask: bool) -> GymSettle | None:
    """What a session of its own makes of its draft's gym, over gyms read under lock: the only one
    that fits (#980), else, when it `may_ask`, the question between the several that do (#981)."""
    settler = services.venue_settlers.get(sport_id)
    if settler is None:
        return None

    def settle(draft: SessionDraft, venues: Sequence[Venue]) -> Venue | Clarification | None:
        only = settler.pick_only_gym(draft, venues)
        if only is not None or not may_ask:
            return only
        return venue_question(settler.fitting_gyms(draft, venues), services)

    return settle


async def _settle_venue(
    user_id: UUID,
    question: StoredClarification,
    picked: str | None,
    services: ReplyServices,
) -> SessionSettled:
    """The answer to a draft's gym question (B29, ADR-0015, ticket #981): a gym or "Outdoors" is
    set on the draft, whose grades are read again; "Another gym", and "Let me type instead" with
    `picked` `None`, close the question and leave the gym empty. Raises `VenueNotFoundError` for a
    gym deleted since it was offered, with the question still open."""
    if question.draft_id is None:
        raise ClarificationNotFoundError(question.id)
    if question.status != "open":
        raise ClarificationResolvedError(question.id)
    now = services.clock.now()
    if picked is None or picked == ANOTHER_GYM_OPTION:
        draft = await services.drafts.settle_name(
            user_id,
            question.draft_id,
            question.id,
            option_id=picked,
            settle=lambda draft: draft,
            asks=None,
            answered_at=now,
        )
    else:
        outdoors = picked == OUTDOORS_OPTION
        draft = await services.drafts.set_gym(
            user_id,
            question.draft_id,
            None if outdoors else UUID(picked),
            outdoors=outdoors,
            answers=GymAnswer(question.id, picked, now),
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
