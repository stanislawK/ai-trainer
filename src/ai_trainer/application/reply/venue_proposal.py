"""Whether to use the gym a message says the athlete is at, asked before any climb is logged
(PRD 0015 B27, B29, ADR-0015, ADR-0027, #1026)."""

from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from ai_trainer.application.ports.conversation import ReplyContext
from ai_trainer.application.reply.shared import TICK, ReplyDone, ReplyServices, find_message
from ai_trainer.domain.chat import ChatMessage, ChatRole
from ai_trainer.domain.clarification import (
    CONFIRM_OPTION,
    VENUE_PROPOSAL_CONFIRM_COPY_KEY,
    VENUE_PROPOSAL_PURPOSE,
    ChoiceOption,
    Clarification,
    ClarificationNotFoundError,
    ClarificationResolvedError,
    StoredClarification,
)
from ai_trainer.domain.conversation import LOG_KIND
from ai_trainer.domain.venues import Discipline, Venue, VenueArrival, VenueProposal


@dataclass(frozen=True, slots=True)
class Arrived:
    """What a log takes from a confirmed arrival; `None` for what it doesn't."""

    gym: Venue | None = None
    discipline: Discipline | None = None

    def gym_for(self, named: str | None) -> Venue | None:
        """The gym, for a log that names none or this one in short. One that names another keeps
        none, even where `match_gym` can't place the name ("na Arenie")."""
        if self.gym is None or not named:
            return self.gym
        return self.gym if named.strip().casefold() in self.gym.name.casefold() else None


_NOTHING = Arrived()


def arrived(text: str, services: ReplyServices) -> tuple[str, VenueArrival] | None:
    """The sport whose gym the message says the athlete is at, and the arrival, when that is all
    it says; none while the question is off."""
    if services.venue_proposals is None:
        return None
    for plugin in services.sports.all():
        arrival = plugin.arrival.read(text) if plugin.arrival is not None else None
        if arrival is not None:
            return plugin.id, arrival
    return None


def proposal_question(
    text: str, sport_id: str, arrival: VenueArrival, venue_id: UUID | None
) -> Clarification:
    """The gym as typed, the discipline and the athlete's own gym of that name, if any, to confirm
    with one tap."""
    proposal = VenueProposal(name=arrival.name, discipline=arrival.discipline, venue_id=venue_id)
    return Clarification(
        question=text,
        options=(ChoiceOption(id=CONFIRM_OPTION, copy_key=VENUE_PROPOSAL_CONFIRM_COPY_KEY),),
        pending=LOG_KIND,
        sport=sport_id,
        context=proposal.model_dump(mode="json"),
    )


async def propose_venue(
    user_id: UUID,
    message: ChatMessage,
    sport_id: str,
    arrival: VenueArrival,
    services: ReplyServices,
) -> ReplyDone:
    """The question as the reply to the arrival, and its open `clarifications` row, which name the
    athlete's own gym when one has that name in any letter case, "The" before it or not.
    No gym, draft or session is written before the tap (ADR-0015 invariant 3). An earlier
    proposal still open in the chat is abandoned, so only the latest can be confirmed."""
    gyms = await services.gyms.list(user_id) if services.gyms is not None else ()
    own = _own_gym(arrival.name, gyms)
    await _abandon_open(user_id, message.conversation_id, services)
    fixed = services.conversation.venue_proposal()
    saved = await services.chat.add(
        user_id,
        message.conversation_id,
        ChatRole.ASSISTANT,
        fixed.text,
        message.created_at + TICK,
        template_id=fixed.template.id,
        template_version=fixed.template.version,
    )
    asked = await services.clarifications.add(
        user_id,
        message.conversation_id,
        message.id,
        VENUE_PROPOSAL_PURPOSE,
        proposal_question(fixed.text, sport_id, arrival, own.id if own is not None else None),
        created_at=services.clock.now(),
    )
    await services.conversations.touch(user_id, message.conversation_id, services.clock.now())
    return ReplyDone(messages=[saved], clarifications=(asked,))


def _own_gym(name: str, gyms: Sequence[Venue]) -> Venue | None:
    typed = name.casefold()
    exact = next((gym for gym in gyms if gym.name.casefold() == typed), None)
    if exact is not None:
        return exact
    bare = typed.removeprefix("the ")
    return next((gym for gym in gyms if gym.name.casefold().removeprefix("the ") == bare), None)


async def answer_proposal(
    user_id: UUID, question: StoredClarification, services: ReplyServices
) -> StoredClarification:
    """The question confirmed, and its gym created or reused with it. Not found while the question
    is off; `MessageNotFoundError` past the conversation's retention."""
    if services.venue_proposals is None:
        raise ClarificationNotFoundError(question.id)
    await find_message(
        user_id, question.message_id, chat=services.chat, conversations=services.conversations
    )
    return await services.venue_proposals.confirm(
        user_id, question.id, confirmed_at=services.clock.now()
    )


async def confirmed_arrival(
    context: ReplyContext, sport_id: str, gyms: Sequence[Venue], services: ReplyServices
) -> Arrived:
    """What the log in `context` takes from the arrival last confirmed in its chat: the gym and
    the discipline its message leaves open. Only the first log after the confirm takes anything,
    where a discarded draft doesn't count and a log read again is still the first."""
    spec = services.sports.get(sport_id).arrival
    if services.venue_proposals is None or spec is None:
        return _NOTHING
    asked = await services.clarifications.list_shown(context.user_id, context.conversation_id)
    answered = [
        (question.answered_at, question.clarification)
        for question in asked
        if question.purpose == VENUE_PROPOSAL_PURPOSE
        and question.status == "answered"
        and question.clarification.sport == sport_id
        and question.answered_at is not None
    ]
    if not answered:
        return _NOTHING
    confirmed_at, question = max(answered, key=lambda found: found[0])
    proposal = VenueProposal.model_validate(question.context)
    gym = next((gym for gym in gyms if gym.id == proposal.venue_id), None)
    if (
        gym is None
        or context.now < confirmed_at
        or await _logged_since(context, sport_id, confirmed_at, services)
    ):
        return _NOTHING
    return Arrived(
        gym=gym if spec.inherits_gym(context.message) else None,
        discipline=proposal.discipline if spec.inherits_discipline(context.message) else None,
    )


async def _logged_since(
    context: ReplyContext, sport_id: str, confirmed_at: datetime, services: ReplyServices
) -> bool:
    """Whether another log came between the confirm and this one. A log read again is read as of
    when it was sent, so a later one doesn't count."""
    drafts = await services.drafts.list_shown(context.user_id, context.conversation_id)
    return any(
        draft.sport_id == sport_id
        and draft.status != "discarded"
        and draft.message_id != context.message_id
        and confirmed_at <= draft.created_at <= context.now
        for draft in drafts
    )


async def _abandon_open(user_id: UUID, conversation_id: UUID, services: ReplyServices) -> None:
    for question in await services.clarifications.list_shown(user_id, conversation_id):
        if question.purpose != VENUE_PROPOSAL_PURPOSE or question.status != "open":
            continue
        # Answered meanwhile in another tab: its answer stands.
        with suppress(ClarificationResolvedError):
            await services.clarifications.resolve(
                user_id,
                question.id,
                "abandoned",
                option_ids=None,
                resolved_at=services.clock.now(),
            )
