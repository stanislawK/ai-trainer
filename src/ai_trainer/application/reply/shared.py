"""What every part of the reply service shares: the events a reply streams, the services it
runs on, the athlete's own message it answers and the context its model calls read."""

from collections.abc import AsyncGenerator, Mapping, Sequence
from contextlib import aclosing
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Literal
from uuid import UUID

from ai_trainer.application.feedback import FeedbackRecorder
from ai_trainer.application.machine_photos import PendingPhotoStore
from ai_trainer.application.machine_resolution import MachineResolverPort
from ai_trainer.application.ports.band_order import BandOrderPort
from ai_trainer.application.ports.chat import ChatRepositoryPort, ConversationRepositoryPort
from ai_trainer.application.ports.clarifications import ClarificationRepositoryPort
from ai_trainer.application.ports.clock import ClockPort
from ai_trainer.application.ports.conversation import (
    ConversationModelPort,
    ReplyContext,
    TemplateRef,
)
from ai_trainer.application.ports.draft_settling import DraftSettlerPort
from ai_trainer.application.ports.drafts import SessionDraftRepositoryPort
from ai_trainer.application.ports.fast_router import FastRouterPort
from ai_trainer.application.ports.llm_gateway import LlmStreamEvent, StreamEnd, ToolCallObserver
from ai_trainer.application.ports.machine_reader import MachineReaderPort
from ai_trainer.application.ports.metrics import NO_METRICS, MetricsPort
from ai_trainer.application.ports.onboarding import OnboardingRepositoryPort
from ai_trainer.application.ports.past_session_copy import PastSessionCopierPort
from ai_trainer.application.ports.question_sport import NO_QUESTION_SPORT, QuestionSportPort
from ai_trainer.application.ports.safety_screen import SafetyScreenPort
from ai_trainer.application.ports.training import TrainingSessionRepositoryPort
from ai_trainer.application.ports.venue_directory import VenueDirectoryLookupPort
from ai_trainer.application.ports.venue_proposals import VenueProposalsPort
from ai_trainer.application.reply.locks import InFlightTurn as InFlightTurn
from ai_trainer.application.reply.locks import ReplyTurnLocks as ReplyTurnLocks
from ai_trainer.application.routing_decisions import RoutingDecisionLog
from ai_trainer.application.venue_settling import VenueSettlerPort
from ai_trainer.application.venues import MyGyms
from ai_trainer.domain.chat import ChatMessage, ChatRole
from ai_trainer.domain.clarification import (
    COPY_SESSION_PURPOSE,
    READING_PURPOSE,
    Clarification,
    StoredClarification,
)
from ai_trainer.domain.conversation import LOG_KIND, Intent, IntentKind
from ai_trainer.domain.knowledge_search import CitedSource
from ai_trainer.domain.llm_calls import LlmCallOutcome
from ai_trainer.domain.sports.base import DateSource
from ai_trainer.domain.sports.registry import SportRegistry
from ai_trainer.domain.training import SessionDraft, StoredDraft

# Until its specialist ships, each of these goes to `chitchat`; the persona carries G3 (ADR-0008).
_CHITCHAT_KINDS = frozenset({"chitchat", "unclear", "wellbeing_or_injury"})
_SAFETY_KIND: IntentKind = "wellbeing_or_injury"
# A question about the athlete's training, in whichever words: "how is my bench going?" routes as
# either (ADR-0008 amendment at #421's plan gate).
_QUESTION_KINDS = frozenset({"ask_training_question", "request_report"})

type Specialist = Literal["answer", "chitchat", "extract", "not_yet"]
# Streamed between two parts of one reply, which are saved as two messages.
PART_BREAK = "\n\n"
# Each reply part is stamped this far after what it follows, so it sorts right under the
# message it answers even when the athlete sent another message before it came through.
TICK = timedelta(microseconds=1)


class MessageNotFoundError(Exception):
    """Raised for a message that doesn't exist, isn't the user's, or isn't theirs to answer."""


class FailedPartNotFoundError(Exception):
    """Raised for a retry of a reply part that isn't the user's failed draft, or was already
    retried (ticket #161)."""


@dataclass(frozen=True, slots=True)
class ReplyPhase:
    """The step the reply is on, so the chat can name it before the first token (F14)."""

    phase: Literal["routing", "replying"]


@dataclass(frozen=True, slots=True)
class ReplyChunk:
    text: str


@dataclass(frozen=True, slots=True)
class ReplyDone:
    """The whole reply, as saved: one message per part, in the order they were streamed, the
    pending drafts made from the message, and the questions it asks (ADR-0015)."""

    messages: Sequence[ChatMessage]
    drafts: Sequence[StoredDraft] = ()
    clarifications: Sequence[StoredClarification] = ()


@dataclass(frozen=True, slots=True)
class ReplyFailed:
    """The router or a specialist timed out or failed; nothing was saved."""

    outcome: LlmCallOutcome
    photo_lost: bool = False


type ReplyEvent = ReplyPhase | ReplyChunk | ReplyDone | ReplyFailed


@dataclass(frozen=True, slots=True)
class ReplyServices:
    chat: ChatRepositoryPort
    conversations: ConversationRepositoryPort
    drafts: SessionDraftRepositoryPort
    clarifications: ClarificationRepositoryPort
    sessions: TrainingSessionRepositoryPort
    sports: SportRegistry
    profile: OnboardingRepositoryPort
    conversation: ConversationModelPort
    fast_router: FastRouterPort
    safety_screen: SafetyScreenPort
    clock: ClockPort
    # The router and every specialist see this many turns before the message, from its own
    # conversation only (ADR-0008, ADR-0021).
    history_turns: int
    # A log this close after the latest log of a session in its sport is offered as an addition
    # to it (`session_merge_window_min`, B16).
    merge_window: timedelta
    # A question offers at most this many options (`max_clarification_options`, ADR-0015).
    max_clarification_options: int
    # A sport's extraction reads its context from this many of the athlete's latest sessions in
    # it (`extract_recent_sessions`, ticket #164).
    recent_sessions: int
    # Times each fresh log turn to its draft card (ADR-0030, G14).
    metrics: MetricsPort = NO_METRICS
    # Records the athlete's choice-card answers as feedback events (ADR-0034).
    feedback: FeedbackRecorder | None = None
    # What a sport settles on its drafts, by sport ID: the gym's exercise names (ticket #397).
    settlers: Mapping[str, DraftSettlerPort] = field(default_factory=dict)
    # Which sport a training question is about (ADR-0008 amendment at #421's plan gate).
    question_sport: QuestionSportPort = NO_QUESTION_SPORT
    # A sport's own scale of resistance bands, by sport ID: where a new colour ranks (ticket #431).
    band_orders: Mapping[str, BandOrderPort] = field(default_factory=dict)
    # Sport-specific past-session copiers, by sport ID (ADR-0006, ticket #953).
    copiers: Mapping[str, PastSessionCopierPort] = field(default_factory=dict)
    # Machine photo turn services (ADR-0037, ticket #686).
    pending_photos: PendingPhotoStore | None = None
    machine_reader: MachineReaderPort | None = None
    machine_resolver: MachineResolverPort | None = None
    # One in-process hold per `(user_id, message_id)` so two tabs answer a message once (#825).
    turn_locks: ReplyTurnLocks = field(default_factory=ReplyTurnLocks)
    # Stores what each attempt decided, for allow-listed accounts only (ADR-0039).
    decisions: RoutingDecisionLog | None = None
    # The athlete's gyms, for rereading venue-dependent grade scales on join (ADR-0027, #974).
    gyms: MyGyms | None = None
    # Sport-specific only-fitting-gym settlers, by sport ID (ADR-0027, #980).
    venue_settlers: Mapping[str, VenueSettlerPort] = field(default_factory=dict)
    # Confirms the gym an arrival message names (ADR-0015, #1026). `None` turns the question off,
    # as in production until the web card that answers it ships.
    venue_proposals: VenueProposalsPort | None = None
    # The local gym directory an arrival's gym is looked up in (ADR-0027, #1028). `None` keeps
    # the name as typed.
    venue_directory: VenueDirectoryLookupPort | None = None


@dataclass(frozen=True, slots=True)
class Answer:
    """One part of a reply as a specialist made it, before it is saved."""

    text: str
    template: TemplateRef
    sports: tuple[str, ...]
    # The draft an extraction part made, with its sport and payload version.
    draft: tuple[str, SessionDraft, int] | None = None
    # The athlete's own gym the log names (#976); an unsaved one waits in the draft instead.
    venue_id: UUID | None = None
    # The question an extraction or photo part asked instead of a draft (tickets #164, #686).
    question: Clarification | None = None
    # The knowledge sources an answer part cited (PRD B8, ADR-0036 #428).
    sources: tuple[CitedSource, ...] = ()
    # The `clarifications.purpose` for `question` when saved directly (e.g. `machine`).
    question_purpose: str = READING_PURPOSE
    # Pre-settled photo draft (skip ADR-0031 settle; ask `pre_settled_question` if no same-session).
    pre_settled: bool = False
    pre_settled_question: Clarification | None = None


@dataclass(frozen=True, slots=True)
class ReplyPart:
    specialist: Specialist
    sports: tuple[str, ...] = ()
    answer_follows: bool = False


def with_screened_safety(intents: Sequence[Intent], *, pain: bool | None) -> list[Intent]:
    """The router's intents, plus the safety intent when the screen found pain the router
    missed; a screen that failed (`None`) found none. The screen only ever adds it, never removes
    or reorders an intent (ADR-0020 invariant 5); `plan_reply` puts it first."""
    if pain and all(intent.kind != _SAFETY_KIND for intent in intents):
        return [*intents, Intent(kind=_SAFETY_KIND)]
    return list(intents)


def plan_reply(
    intents: Sequence[Intent],
    loggable: frozenset[str],
    *,
    answering: frozenset[str] = frozenset(),
    asked_sport: str | None = None,
) -> list[ReplyPart]:
    """One part per specialist, safety first and then in message order (ADR-0008 invariant 4)."""
    ordered = sorted(intents, key=lambda intent: intent.kind != _SAFETY_KIND)
    keys: list[tuple[Specialist, str | None]] = []
    not_yet_sports: list[str] = []
    for intent in ordered:
        key: tuple[Specialist, str | None]
        sport = asked_sport if intent.kind in _QUESTION_KINDS else intent.sport
        if intent.kind in _CHITCHAT_KINDS:
            key = ("chitchat", None)
        elif intent.kind == LOG_KIND and intent.sport in loggable:
            key = ("extract", intent.sport)
        elif intent.kind in _QUESTION_KINDS and asked_sport in answering:
            key = ("answer", asked_sport)
        else:
            key = ("not_yet", None)
            if sport is not None and sport not in not_yet_sports:
                not_yet_sports.append(sport)
        if key not in keys:
            keys.append(key)
    has_answer = any(specialist == "answer" for specialist, _ in keys)
    return [
        ReplyPart(
            specialist,
            (sport,) if sport is not None else (),
            answer_follows=has_answer and specialist == "chitchat",
        )
        if specialist != "not_yet"
        else ReplyPart(specialist, tuple(not_yet_sports))
        for specialist, sport in keys
    ]


def _stream_of(
    context: ReplyContext, part: ReplyPart, services: ReplyServices
) -> tuple[AsyncGenerator[LlmStreamEvent], TemplateRef]:
    """The model stream of a part that streams, and the template that makes it."""
    if part.specialist == "answer":
        sport = part.sports[0]
        return (
            services.conversation.stream_answer(context, sport),
            services.conversation.answer_template(sport),
        )
    return (
        services.conversation.stream_chitchat(context, answer_follows=part.answer_follows),
        services.conversation.chitchat_template,
    )


async def stream_reply_part(
    context: ReplyContext, part: ReplyPart, services: ReplyServices
) -> AsyncGenerator[ReplyChunk | ReplyFailed | Answer]:
    """A part that streams, as it comes, then its answer or its failure."""
    model_stream, template = _stream_of(context, part, services)
    async with aclosing(model_stream) as stream:
        async for event in stream:
            if not isinstance(event, StreamEnd):
                yield ReplyChunk(event.text)
            elif event.result.output is None:
                yield ReplyFailed(outcome=event.result.outcome)
            else:
                yield Answer(event.result.output, template, part.sports, sources=event.sources)


def extractable(sports: SportRegistry) -> frozenset[str]:
    """The sports whose plugin names an extraction template (ADR-0006)."""
    return frozenset(plugin.id for plugin in sports.all() if plugin.extraction is not None)


def answerable(sports: SportRegistry) -> frozenset[str]:
    """The sports whose plugin names an answer template (B40)."""
    return frozenset(plugin.id for plugin in sports.all() if plugin.answers is not None)


async def find_message(
    user_id: UUID,
    message_id: UUID,
    *,
    chat: ChatRepositoryPort,
    conversations: ConversationRepositoryPort,
) -> ChatMessage:
    """The athlete's own message, the only kind that gets a reply. One in a conversation past
    its retention window is not found, though the purge hasn't removed it yet (ADR-0021)."""
    message = await chat.get(user_id, message_id)
    if (
        message is None
        or message.role is not ChatRole.USER
        or await conversations.get(user_id, message.conversation_id) is None
    ):
        raise MessageNotFoundError
    return message


_OPEN_ROUTING_CARD_PURPOSES = frozenset({COPY_SESSION_PURPOSE, READING_PURPOSE})
_OPEN_COPY_DATE_SOURCES: Mapping[str, DateSource] = {
    "stated": "stated",
    "relative": "relative",
    "assumed_today": "assumed_today",
}


def _open_copy_target(asked: Sequence[StoredClarification]) -> tuple[date, DateSource] | None:
    """Persisted `(target_date, date_source)` of the latest open `copy_session` card, if valid."""
    for question in reversed(asked):
        if question.status != "open" or question.purpose != COPY_SESSION_PURPOSE:
            continue
        raw_target = question.clarification.context.get("target_date")
        raw_source = question.clarification.context.get("date_source")
        if not isinstance(raw_target, str) or not isinstance(raw_source, str):
            continue
        date_source = _OPEN_COPY_DATE_SOURCES.get(raw_source)
        if date_source is None:
            continue
        try:
            return date.fromisoformat(raw_target), date_source
        except ValueError:
            continue
    return None


async def reply_context(
    user_id: UUID,
    message: ChatMessage,
    timezone: str,
    services: ReplyServices,
    *,
    tool_calls: ToolCallObserver | None = None,
) -> ReplyContext:
    profile = await services.profile.get_profile(user_id)
    asked = await services.clarifications.list_shown(user_id, message.conversation_id)
    has_open = any(
        question.status == "open" and question.purpose in _OPEN_ROUTING_CARD_PURPOSES
        for question in asked
    )
    has_open_copy = any(
        question.status == "open" and question.purpose == COPY_SESSION_PURPOSE for question in asked
    )
    return ReplyContext(
        user_id=user_id,
        conversation_id=message.conversation_id,
        message=message.text,
        history=await services.chat.list_before(user_id, message, services.history_turns),
        athlete_sports=await services.profile.list_sports(user_id),
        goals=await services.profile.list_goals(user_id),
        now=services.clock.now(),
        timezone=timezone,
        limits=profile.limits if profile is not None else None,
        tool_calls=tool_calls,
        has_open_clarification=has_open,
        has_open_copy_card=has_open_copy,
        open_copy_target=_open_copy_target(asked),
        message_id=message.id,
    )
