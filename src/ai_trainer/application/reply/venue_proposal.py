"""Whether to use the gym a message says the athlete is at, asked before any climb is logged, and
which one it is, among their own gyms and the local directory's (PRD 0015 B27, B29, B32, ADR-0015,
ADR-0027, #1026, #1028)."""

from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from ai_trainer.application.ports.conversation import ReplyContext
from ai_trainer.application.reply.shared import TICK, ReplyDone, ReplyServices, find_message
from ai_trainer.domain.chat import ChatMessage, ChatRole
from ai_trainer.domain.clarification import (
    ANOTHER_GYM_OPTION,
    CONFIRM_OPTION,
    VENUE_ANOTHER_GYM_COPY_KEY,
    VENUE_GYM_COPY_KEY,
    VENUE_PROPOSAL_CONFIRM_COPY_KEY,
    VENUE_PROPOSAL_PURPOSE,
    ChoiceOption,
    Clarification,
    ClarificationNotFoundError,
    ClarificationResolvedError,
    StoredClarification,
    UnknownOptionError,
)
from ai_trainer.domain.conversation import LOG_KIND
from ai_trainer.domain.venue_directory import DirectoryMatch, DirectoryVenue
from ai_trainer.domain.venue_matching import fold_name, match_directory, match_saved
from ai_trainer.domain.venues import (
    Discipline,
    Venue,
    VenueArrival,
    VenueProposal,
    validate_venue_name,
)


@dataclass(frozen=True, slots=True)
class Arrived:
    """What a log takes from a confirmed arrival; `None` for what it doesn't."""

    gym: Venue | None = None
    discipline: Discipline | None = None
    # The confirmed gym and what the athlete called it on arriving, when that isn't its name. Any
    # later log may call it so, not only the first (#1028).
    typed: tuple[str, Venue] | None = None

    def gym_for(self, named: str | None, matched: Venue | str | None) -> Venue | str | None:
        """The gym of a log that names `named`, which `match_gym` read as `matched`. A name typed
        on arriving is the gym confirmed for it, not a new one. A log that names no gym, or this
        one in short, is at the arrival's; one that names another keeps `matched`, even `None`
        where the name can't be placed ("na Arenie")."""
        if isinstance(matched, str) and self.typed is not None:
            typed_name, gym = self.typed
            if fold_name(matched) == fold_name(typed_name):
                return gym
        if matched is not None or self.gym is None or not named:
            return matched or self.gym
        names = [self.gym.name, *([self.typed[0]] if self.typed is not None else [])]
        folded = fold_name(named)
        return self.gym if folded and any(folded in fold_name(name) for name in names) else None


_NOTHING = Arrived()
_CONFIRM = ChoiceOption(id=CONFIRM_OPTION, copy_key=VENUE_PROPOSAL_CONFIRM_COPY_KEY)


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
    return _question(text, sport_id, proposal, (_CONFIRM,))


def arrival_question(
    text: str,
    sport_id: str,
    arrival: VenueArrival,
    gyms: Sequence[Venue],
    directory: Sequence[DirectoryVenue],
    *,
    max_options: int,
) -> Clarification:
    """The question for the gyms the typed name may mean, the athlete's own before the directory's
    (ADR-0027, #1028): one to confirm, or several to pick from with "Another gym", within
    `max_options`. With none, the name as typed."""
    typed = arrival.name
    own = match_saved(typed, gyms, directory)
    listed = () if own else [DirectoryMatch.of(row) for row in match_directory(typed, directory)]
    if len(own) + len(listed) > 1:
        shown = max_options - 1
        candidates = tuple(listed[:shown])
        proposal = VenueProposal(name=typed, discipline=arrival.discipline, candidates=candidates)
        options = (
            *(_gym_option(gym.id, gym.name) for gym in own[:shown]),
            *(_gym_option(row.directory_venue_id, row.name, row.city) for row in candidates),
            ChoiceOption(id=ANOTHER_GYM_OPTION, copy_key=VENUE_ANOTHER_GYM_COPY_KEY),
        )
        return _question(text, sport_id, proposal, options)
    found = next(iter([*own, *listed]), None)
    # The athlete's own spelling of a saved gym's name stays, as in #1026.
    if found is None or (own and found.name.casefold() == typed.casefold()):
        return proposal_question(text, sport_id, arrival, own[0].id if own else None)
    proposal = VenueProposal(
        name=found.name,
        discipline=arrival.discipline,
        venue_id=own[0].id if own else None,
        typed_name=typed,
        directory=listed[0] if listed else None,
    )
    return _question(text, sport_id, proposal, (_CONFIRM,))


def _gym_option(option_id: UUID, name: str, city: str | None = None) -> ChoiceOption:
    params = {"name": name} if city is None else {"name": name, "city": city}
    return ChoiceOption(id=str(option_id), copy_key=VENUE_GYM_COPY_KEY, params=params)


def _question(
    text: str, sport_id: str, proposal: VenueProposal, options: tuple[ChoiceOption, ...]
) -> Clarification:
    return Clarification(
        question=text,
        options=options,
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
    """The question as the reply to the arrival, and its open `clarifications` row, for the
    gyms found under the typed name. No gym, draft or session is written before the tap (ADR-0015
    invariant 3). An earlier proposal still open in the chat is abandoned, so only the latest
    can be confirmed."""
    gyms = await services.gyms.list(user_id) if services.gyms is not None else ()
    lookup = services.venue_directory
    directory = await lookup.list_all() if lookup is not None else ()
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
        arrival_question(
            fixed.text,
            sport_id,
            arrival,
            gyms,
            directory,
            max_options=services.max_clarification_options,
        ),
        created_at=services.clock.now(),
    )
    await services.conversations.touch(user_id, message.conversation_id, services.clock.now())
    return ReplyDone(messages=[saved], clarifications=(asked,))


async def answer_proposal(
    user_id: UUID,
    question: StoredClarification,
    picked: str,
    gym_name: str | None,
    services: ReplyServices,
) -> StoredClarification:
    """The question answered with the `picked` option, and its gym created or reused with it.
    `gym_name` is the proposed name as the athlete edited it, for a confirm only. "Another gym"
    saves nothing: the question stays open on the typed name (#1028). Not found while the question
    is off; `MessageNotFoundError` past the conversation's retention, and `InvalidVenueNameError`
    for a name no gym could have."""
    if gym_name is not None:
        if picked != CONFIRM_OPTION:
            raise UnknownOptionError(picked)
        gym_name = validate_venue_name(gym_name)
    if services.venue_proposals is None:
        raise ClarificationNotFoundError(question.id)
    await find_message(
        user_id, question.message_id, chat=services.chat, conversations=services.conversations
    )
    if picked == ANOTHER_GYM_OPTION:
        document = question.clarification
        assert document.sport is not None  # every proposal names the sport that read it
        asked = VenueProposal.model_validate(document.context)
        typed = proposal_question(document.question, document.sport, asked, None)
        return await services.venue_proposals.keep_open(user_id, question.id, typed)
    return await services.venue_proposals.confirm(
        user_id,
        question.id,
        option_id=picked,
        gym_name=gym_name,
        confirmed_at=services.clock.now(),
    )


async def confirmed_arrival(
    context: ReplyContext, sport_id: str, gyms: Sequence[Venue], services: ReplyServices
) -> Arrived:
    """What the log in `context` takes from the arrival last confirmed in its chat: the gym and
    the discipline its message leaves open. Only the first log after the confirm takes those, where
    a discarded draft doesn't count and a log read again is still the first; a later one takes the
    gym only by the name typed on arriving."""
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
    if gym is None or context.now < confirmed_at:
        return _NOTHING
    typed = (proposal.typed_name, gym) if proposal.typed_name is not None else None
    if await _logged_since(context, sport_id, confirmed_at, services):
        return Arrived(typed=typed)
    return Arrived(
        gym=gym if spec.inherits_gym(context.message) else None,
        discipline=proposal.discipline if spec.inherits_discipline(context.message) else None,
        typed=typed,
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
