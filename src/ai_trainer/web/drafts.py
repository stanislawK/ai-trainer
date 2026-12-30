"""The draft cards under a reply (PRD-0004 F2, ADR-0022, tickets #154 to #158): each
draft sits under the reply part that introduced it, the part after the athlete's log whose
template is that sport's extraction template. A pending one is the card, a confirmed one its
"Logged … to <date>" row, a discarded one its "Draft discarded" row and an undone one its
"Removed" row. A pending one opens as its edit form (#158). One that came close after a
session offers to add to it, and once confirmed says it was added (#165). A pending one
offers the athlete's other sports on its sport chip, and one moved to another sport stays
under the reply it came with (#163). One that came later on the day of a same-sport session
asks on its card whether it is that session, and waits for the pick to be confirmed (#166). A
name the app couldn't settle asks on an exercise card in the draft's place, and each answer stays
as a row above what follows (F23, #402). Its payload is read only through the plugin's model
(ADR-0022), and the sport-specific card body, edit fields and summary are the plugin's own
partials."""

import logging
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ValidationError

from ai_trainer.application.exercise_card_media import CardSlot
from ai_trainer.application.reply import asking_sports, sports_to_switch_to
from ai_trainer.domain.chat import ChatMessage, ChatRole
from ai_trainer.domain.clarification import BAND_PURPOSE, EXERCISE_PURPOSE, StoredClarification
from ai_trainer.domain.exercise_simple_texts import CardHowto
from ai_trainer.domain.exercises import ExerciseLabel
from ai_trainer.domain.sports.base import SportPlugin
from ai_trainer.domain.sports.registry import SportRegistry, UnknownSportError
from ai_trainer.domain.training import (
    RIDES_IMPORTED_TEMPLATE_ID,
    SESSION_COPIED_TEMPLATE_ID,
    StoredDraft,
    gym_fits,
    joins_day,
)
from ai_trainer.web.clarifications import ChoiceCard
from ai_trainer.web.draft_form import form_changes
from ai_trainer.web.draft_gym import DraftGymView
from ai_trainer.web.draft_machines import DraftMachineView

__all__ = [
    "DraftCard",
    "DraftMachineView",
    "answered_names",
    "band_questions",
    "draft_card",
    "draft_cards",
    "form_changes",
    "open_questions",
]

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class DraftCard:
    draft: StoredDraft
    sport: SportPlugin
    # `None` only for a resolved draft whose payload no longer reads: its row still shows, a
    # confirmed one saying "session" (ticket #155).
    payload: BaseModel | None
    # Whether the draft's day is the athlete's today, so an assumed date can say "today".
    is_today: bool
    # The sports a pending draft's chip offers to move it to (B23, ticket #163); none for a
    # one-sport athlete or a resolved draft.
    switch_to: tuple[SportPlugin, ...] = ()
    # The question still open on a pending draft's card (B16, ticket #166; B37, ticket #397).
    question: StoredClarification | None = None
    # How the card names each settled entry, by its name as typed (F23, ticket #402).
    labels: Mapping[str, ExerciseLabel] = field(default_factory=dict)
    # The draft's answered exercise questions, as the rows above its card (ticket #402).
    named: tuple[ChoiceCard, ...] = ()
    # On a swap of the card alone, the rows above it that no longer hold (ticket #402).
    dropped: tuple[StoredClarification, ...] = ()
    # The band-order questions its log left, under the confirmed row (B39, ticket #431).
    bands: tuple[ChoiceCard, ...] = ()
    # The exercise card's approved pictures, and the slots that draw a missing one (#643), by
    # candidate option ID (F24, ticket #558).
    pictures: Mapping[str, CardSlot] = field(default_factory=dict)
    # What each candidate's how-to line shows, by option ID (ADR-0031, ticket #592).
    howtos: Mapping[str, CardHowto] = field(default_factory=dict)
    # Machine label and last-time summary per activity index on a pending gym draft (#687).
    machines: Mapping[int, DraftMachineView] = field(default_factory=dict)
    # The venue bar and the logged row's gym, for a sport with a venue (B29, #970).
    gym: DraftGymView | None = None

    @property
    def asks_name(self) -> bool:
        """Whether an exercise question takes the card's place until it's answered (F23, #402)."""
        return self.question is not None and self.question.purpose == EXERCISE_PURPOSE

    @property
    def names_first(self) -> bool:
        """Whether the exercise card or its rows open this card's place, so the draft's intro
        line, which says to check the draft, has nothing to introduce (the mock, ticket #402)."""
        return self.asks_name or bool(self.named)

    @property
    def adds_at(self) -> str | None:
        """When the session this draft adds to began, as `HH:MM` in the draft's own timezone
        (ADR-0014): "Add to the session at 11:10" (B16). `None` when it extends no session, or
        no longer can, since the athlete edited it to another day or the session took another
        gym from a draft confirmed since. A confirmed draft was checked when it was saved."""
        extends = self.draft.extends
        if extends is None or not joins_day(self.draft.draft, extends.occurred_on):
            return None
        if self.draft.status == "pending" and not self._fits_gym(extends.athlete_venue_id):
            return None
        local = extends.first_logged_at.astimezone(ZoneInfo(self.draft.draft.timezone))
        return f"{local:%H:%M}"

    def _fits_gym(self, session_venue_id: UUID | None) -> bool:
        draft = self.draft.draft
        if draft.new_gym_name is None or session_venue_id is None:
            return gym_fits(self.draft.athlete_venue_id, draft.outdoors, session_venue_id)
        return self.gym is not None and self.gym.new_gym_id == session_venue_id

    @property
    def added(self) -> bool:
        """Whether the confirm added this draft to the session it extends (B16)."""
        extends = self.draft.extends
        return extends is not None and self.draft.session_id == extends.id

    @property
    def body_template(self) -> str:
        return f"partials/chat/draft_{self.sport.id}.html"

    @property
    def edit_template(self) -> str:
        """The sport's own fields in the edit form (ticket #158)."""
        return f"partials/chat/edit_{self.sport.id}.html"

    @property
    def summary_template(self) -> str:
        """The confirmed row's "what was logged", e.g. `Hades 8a` (the Chat mock's state 9)."""
        return f"partials/chat/logged_{self.sport.id}.html"

    @property
    def detail_template(self) -> str:
        """What the confirmed row shows under it, when the sport has such a partial (ticket
        #398); a sport without one shows the row alone."""
        return f"partials/chat/logged_{self.sport.id}_lines.html"

    @property
    def meta_template(self) -> str:
        """What a sport shows under the card's header, when it has such a partial (ticket
        #627: the gym's session time and RPE); a sport without one shows the header alone."""
        return f"partials/chat/meta_{self.sport.id}.html"

    @property
    def template(self) -> str:
        """The pending card, or the row a confirm, a discard or an undo collapses it to
        (tickets #155, #156 and #157). A confirmed draft without a session was undone."""
        if self.draft.status == "confirmed" and self.draft.session_id is None:
            return "partials/chat/draft_removed.html"
        if self.draft.status == "confirmed":
            return "partials/chat/draft_confirmed.html"
        if self.draft.status == "discarded":
            return "partials/chat/draft_discarded.html"
        return "partials/chat/draft_card.html"


def open_questions(
    questions: Iterable[StoredClarification],
) -> Mapping[UUID, StoredClarification]:
    """The questions still open on a card, a same-session one (#166) or one about an exercise's
    name (#397), by the draft whose card asks them. A card asks one at a time."""
    return {
        question.draft_id: question
        for question in questions
        if question.draft_id is not None and question.status == "open"
    }


def band_questions(
    questions: Iterable[StoredClarification], draft: StoredDraft
) -> tuple[StoredClarification, ...]:
    """The band-order questions the log of a confirmed draft left, oldest first (ticket #431).
    They belong to the athlete's message, not to the draft, and block nothing."""
    if draft.status != "confirmed" or draft.session_id is None:
        return ()
    return tuple(
        question
        for question in questions
        if question.purpose == BAND_PURPOSE and question.message_id == draft.message_id
    )


def answered_names(
    questions: Iterable[StoredClarification], draft_id: UUID
) -> tuple[StoredClarification, ...]:
    """The exercise questions the athlete answered on this draft, oldest first (ticket #402)."""
    return tuple(
        question
        for question in questions
        if question.draft_id == draft_id
        and question.purpose == EXERCISE_PURPOSE
        and question.status == "answered"
    )


def draft_cards(
    messages: Sequence[ChatMessage],
    drafts: Iterable[StoredDraft],
    *,
    sports: SportRegistry,
    today: date,
    athlete_sports: Sequence[str] = (),
    log_id: UUID | None = None,
    questions: Iterable[StoredClarification] = (),
    labels: Mapping[UUID, Mapping[str, ExerciseLabel]] | None = None,
    answers: Mapping[UUID, Sequence[StoredClarification]] | None = None,
    pictures: Mapping[str, CardSlot] | None = None,
    howtos: Mapping[str, CardHowto] | None = None,
    machines: Mapping[UUID, Mapping[int, DraftMachineView]] | None = None,
    gyms: Mapping[UUID, DraftGymView] | None = None,
) -> Mapping[UUID, Sequence[DraftCard]]:
    """The cards to show under each assistant message, keyed by its ID. `log_id` is the
    athlete's message that `messages` answer, when the list starts with its reply. A draft
    moved to a sport its log's reply never extracted goes under that reply's last extraction
    part (#163). `questions` are the conversation's, and a pending card shows its own open one
    (#166). `labels` name each draft's settled entries and `answers` are the rows above it, both
    by the draft's ID (#402). `pictures` are the exercise cards' approved pictures and `howtos`
    their how-to lines, by option ID (#558, #592)."""
    pending = _drafts_by_log(drafts)
    cards: dict[UUID, list[DraftCard]] = {}
    last_extraction: dict[UUID, UUID] = {}
    shown = list(questions)
    asking = open_questions(shown)

    def card_for(draft: StoredDraft) -> DraftCard | None:
        return draft_card(
            draft,
            sports=sports,
            today=today,
            athlete_sports=athlete_sports,
            question=asking.get(draft.id),
            pictures=pictures,
            howtos=howtos,
            asking=asking_sports(shown, draft.message_id),
            labels=(labels or {}).get(draft.id, {}),
            named=(answers or {}).get(draft.id, ()),
            bands=band_questions(shown, draft),
            machines=(machines or {}).get(draft.id),
            gym=(gyms or {}).get(draft.id),
        )

    for log, part_id, sport_id in _extraction_parts(messages, log_id, sports):
        last_extraction[log] = part_id
        _place(cards, part_id, pending.pop((log, sport_id), []), card_for)
    for (log_of, _), moved in pending.items():
        if log_of in last_extraction:
            _place(cards, last_extraction[log_of], moved, card_for)
    return cards


def _drafts_by_log(drafts: Iterable[StoredDraft]) -> dict[tuple[UUID, str], list[StoredDraft]]:
    """The drafts by the athlete's log they came from and their sport."""
    grouped: dict[tuple[UUID, str], list[StoredDraft]] = {}
    for draft in drafts:
        grouped.setdefault((draft.message_id, draft.sport_id), []).append(draft)
    return grouped


def _extraction_parts(
    messages: Sequence[ChatMessage], log_id: UUID | None, sports: SportRegistry
) -> Iterator[tuple[UUID, UUID, str]]:
    """Each extraction part as `(log, part, sport)`: the athlete's log it answers, its own ID
    and its sport. Parts before any log, when `log_id` is `None`, have none to answer."""
    log = log_id
    for message in messages:
        if message.role is ChatRole.USER:
            log = message.id
            continue
        if log is None:
            continue
        for sport_id in message.sports:
            if _is_extraction(message, sport_id, sports):
                yield log, message.id, sport_id


def _place(
    cards: dict[UUID, list[DraftCard]],
    part_id: UUID,
    drafts: Iterable[StoredDraft],
    card_for: Callable[[StoredDraft], DraftCard | None],
) -> None:
    """Add the cards of `drafts` under `part_id`, skipping any that can't be shown."""
    for draft in drafts:
        card = card_for(draft)
        if card is not None:
            cards.setdefault(part_id, []).append(card)


def _is_extraction(part: ChatMessage, sport_id: str, sports: SportRegistry) -> bool:
    """Whether `part` is `sport_id`'s extraction reply or an import's (ADR-0040), the only parts
    a draft goes under."""
    try:
        spec = sports.get(sport_id).extraction
    except UnknownSportError:
        logger.warning("reply part %s has an unknown sport %r; no card", part.id, sport_id)
        return False
    return spec is not None and part.template_id in (
        spec.template_id,
        RIDES_IMPORTED_TEMPLATE_ID,
        SESSION_COPIED_TEMPLATE_ID,
    )


def draft_card(
    draft: StoredDraft,
    *,
    sports: SportRegistry,
    today: date,
    athlete_sports: Sequence[str] = (),
    question: StoredClarification | None = None,
    pictures: Mapping[str, CardSlot] | None = None,
    howtos: Mapping[str, CardHowto] | None = None,
    asking: Collection[str] = (),
    labels: Mapping[str, ExerciseLabel] | None = None,
    named: Sequence[StoredClarification] = (),
    dropped: tuple[StoredClarification, ...] = (),
    bands: Sequence[StoredClarification] = (),
    machines: Mapping[int, DraftMachineView] | None = None,
    gym: DraftGymView | None = None,
) -> DraftCard | None:
    """`None` when its sport is unknown, or when a pending draft's stored payload no longer
    reads: the page still renders, without that card. A pending card's chip offers
    `athlete_sports`, as `sports_to_switch_to` narrows them, without the sports still `asking`
    on its log (#164), and asks `question` (#166), an exercise question with its candidates'
    `pictures` (#558) and how-to lines `howtos` (#592). `labels` name its settled entries and
    `named` are its answered exercise questions, shown as rows above it (#402)."""
    try:
        sport = sports.get(draft.sport_id)
    except UnknownSportError:
        logger.warning("draft %s has an unknown sport %r; not shown", draft.id, draft.sport_id)
        return None
    spec = sport.extraction
    if spec is None:
        logger.warning("draft %s is of %s, which has no extraction; not shown", draft.id, sport.id)
        return None
    try:
        payload: BaseModel | None = spec.payload_type.model_validate(draft.draft.payload)
    except ValidationError:
        if draft.status == "pending":
            logger.warning(
                "draft %s has a %s payload that doesn't read; not shown", draft.id, sport.id
            )
            return None
        logger.warning(
            "%s draft %s has a %s payload that doesn't read", draft.status, draft.id, sport.id
        )
        payload = None
    switch_to = (
        tuple(
            sports.get(sport_id)
            for sport_id in sports_to_switch_to(
                athlete_sports, sport.id, sports, asking=asking, template_id=draft.template_id
            )
        )
        if draft.status == "pending"
        else ()
    )
    return DraftCard(
        draft=draft,
        sport=sport,
        payload=payload,
        is_today=draft.draft.occurred_on == today,
        switch_to=switch_to,
        question=question if draft.status == "pending" else None,
        labels=labels or {},
        named=tuple(ChoiceCard(answered) for answered in named),
        dropped=dropped,
        bands=tuple(ChoiceCard(band) for band in bands),
        pictures=pictures or {},
        howtos=howtos or {},
        machines=machines or {},
        gym=gym,
    )
