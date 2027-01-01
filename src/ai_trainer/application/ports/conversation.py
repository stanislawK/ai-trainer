from collections.abc import AsyncGenerator, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Protocol
from uuid import UUID

from ai_trainer.application.ports.llm_gateway import LlmStreamEvent, ToolCallObserver
from ai_trainer.domain.chat import ChatMessage
from ai_trainer.domain.conversation import Intent
from ai_trainer.domain.goals import Goal
from ai_trainer.domain.llm_calls import LlmCallOutcome
from ai_trainer.domain.sports.base import DateSource, ExtractionQuestion, SessionExtraction
from ai_trainer.domain.venues import Venue

# The answer specialist for the athlete's own plan, in any sport (ADR-0008 amendment 2027-01-01).
PLAN_ANSWER_TEMPLATE_ID = "plan.answer"


@dataclass(frozen=True, slots=True)
class ReplyContext:
    """What the router and every specialist see (ADR-0008): the message, the recent turns
    before it, the athlete's sports and goals, and the time context (ADR-0014). `now` is a UTC
    moment from the `Clock` port; `timezone` is the athlete's. `conversation_id` names the
    thread the message is in, so its calls can share one upstream (ADR-0026 step 4). `limits` is
    the athlete's own note of injuries and limits from their profile, if any (ADR-0028, B46).
    `tool_calls` watches the tools the answer specialist calls (ADR-0039); no prompt reads it,
    nor `message_id`, the stored message's own."""

    user_id: UUID
    conversation_id: UUID
    message: str
    history: Sequence[ChatMessage]
    athlete_sports: Sequence[str]
    goals: Sequence[Goal]
    now: datetime
    timezone: str
    limits: str | None = None
    tool_calls: ToolCallObserver | None = None
    has_open_clarification: bool = False
    has_open_copy_card: bool = False
    open_copy_target: tuple[date, DateSource] | None = None
    message_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class Routing:
    """The router's intents, in message order; empty when the call did not succeed.
    `plausible_sports` are the athlete's sports still in play for the message, most likely
    first (B23): Jev's reading when it gave one, else the sports of the router's own
    `log_session` intents. `sport_choice` is set when the message is one log whose sport stays
    split between those loggable sports: the athlete is asked which, and the intent carries the
    likeliest one for a reply that cannot wait (B17, ADR-0015)."""

    intents: Sequence[Intent]
    outcome: LlmCallOutcome
    plausible_sports: tuple[str, ...] = ()
    sport_choice: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class TemplateRef:
    id: str
    version: int


@dataclass(frozen=True, slots=True)
class FixedReply:
    """A reply sent as written, with no model call, and the file it came from."""

    text: str
    template: TemplateRef


@dataclass(frozen=True, slots=True)
class Extraction:
    """A sport extraction's draft, or the question it asks instead (ticket #164), `None` when
    the call did not succeed, and the template that made it (ADR-0008: the `log_session`
    specialist is the plugin's extraction template)."""

    output: SessionExtraction | ExtractionQuestion | None
    outcome: LlmCallOutcome
    template: TemplateRef


class ConversationModelPort(Protocol):
    """The router and the specialists behind one port, so the dispatcher stays in the
    application layer while templates and models stay in `llm/` (ADR-0003, ADR-0008)."""

    @property
    def chitchat_template(self) -> TemplateRef: ...

    async def route(self, context: ReplyContext) -> Routing: ...

    def stream_chitchat(
        self, context: ReplyContext, *, answer_follows: bool = False
    ) -> AsyncGenerator[LlmStreamEvent]:
        """The `chitchat` specialist's reply, streamed as the gateway streams it."""
        ...

    def answer_template(self, sport_id: str) -> TemplateRef:
        """The template that answers questions about a sport; the sport must name one."""
        ...

    def stream_answer(self, context: ReplyContext, sport_id: str) -> AsyncGenerator[LlmStreamEvent]:
        """The sport's answer specialist's reply, read from the athlete's own saved training
        through its tools; the sport must name one (B40)."""
        ...

    @property
    def plan_answer_template(self) -> TemplateRef:
        """The template that answers questions about the athlete's own plan, in any sport."""
        ...

    def stream_plan_answer(
        self, context: ReplyContext, sport_id: str | None
    ) -> AsyncGenerator[LlmStreamEvent]:
        """The plan specialist's reply, read from the athlete's active plan in the sport, or from
        every active plan when none is named (PRD 0019 B58)."""
        ...

    async def extract(
        self,
        context: ReplyContext,
        sport_id: str,
        *,
        recent: Sequence[str] = (),
        answers: Sequence[str] = (),
        may_ask: bool = True,
        gyms: Sequence[Venue] = (),
    ) -> Extraction:
        """The sport's extraction template run on the message; the sport must name one.
        `recent` is the sport's context from the athlete's recent sessions, and `gyms` the
        athlete's own gyms, which reach the prompt without their IDs (ADR-0027). The template may
        return its question instead of a draft, unless the run `may_ask` not or carries the
        option IDs the athlete picked on it (`answers`): then it can only draft (ticket
        #164)."""
        ...

    def draft_ready(self) -> FixedReply:
        """The line that introduces a draft card, sent as written with no model call."""
        ...

    def draft_failed(self) -> FixedReply:
        """The line in place of a sport's draft whose extraction failed (ticket #161)."""
        ...

    def not_yet(self) -> FixedReply:
        """The skeleton's reply for an intent whose specialist hasn't shipped (ADR-0008)."""
        ...

    def sport_question(self) -> FixedReply:
        """The question above the choice card that asks which sport a log was (B23)."""
        ...

    def reading_question(self) -> FixedReply:
        """The question above the choice card that asks how to read a log its extraction
        couldn't read safely (B17, ticket #164)."""
        ...

    def same_session_question(self) -> FixedReply:
        """The question on a draft's card that asks whether it is the same session as an
        earlier one that day (B16, ticket #166)."""
        ...

    def exercise_question(self) -> FixedReply:
        """The question on a draft's card that asks which exercise a typed name is (B37, ticket
        #397)."""
        ...

    def venue_question(self) -> FixedReply:
        """The question on a climbing draft's card that asks which of the athlete's gyms it was
        at (B29, ADR-0015, ticket #981)."""
        ...

    def venue_proposal(self) -> FixedReply:
        """The question that asks whether to use the gym an arrival message names (B27, ADR-0015,
        #1026)."""
        ...

    def machine_question(self) -> FixedReply:
        """The question above the choice card that asks which of the athlete's machines a photo
        shows (B48, ADR-0037, ticket #681)."""
        ...

    def not_a_machine_question(self) -> FixedReply:
        """The question above the choice card when a photo shows no machine or no likely exercise
        (B48, ADR-0037, ticket #681)."""
        ...

    def copy_session_question(self) -> FixedReply:
        """The question above the choice card when multiple saved sessions match a past date
        (#953)."""
        ...

    def copy_session_not_found(self) -> FixedReply:
        """The fixed reply when no saved session matches the requested past date (#953)."""
        ...

    def copy_session_gym_only(self) -> FixedReply:
        """The fixed reply when copying a past session is requested for a sport without a copier
        (#953)."""
        ...

    def open_card_clarify(self) -> FixedReply:
        """The fixed reply when a typed reply does not uniquely match an open card or draft item
        (#956)."""
        ...

    def draft_filtered(self) -> FixedReply:
        """The fixed reply after a typed keep-only/exclude filter updates a pending draft (#956)."""
        ...
