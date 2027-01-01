"""Fakes for the chat (tickets #78 and #82): an in-memory chat, a frozen clock, an athlete's
profile and a scripted router and chitchat specialist. Tests that mount the chat router only
because `/` is the signed-in home page use them too."""

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from itertools import takewhile
from uuid import UUID, uuid4

from fastapi import FastAPI, Request, Response
from pydantic import JsonValue
from starlette.templating import Jinja2Templates

from ai_trainer.application.exercise_card_media import ExerciseCardMedia
from ai_trainer.application.exercise_card_picture import CardPictures
from ai_trainer.application.exercise_card_picture_flag import CardPictureFlag
from ai_trainer.application.exercise_simple_howto import CardHowtos
from ai_trainer.application.feedback import FeedbackRecorder
from ai_trainer.application.machine_photos import MachinePhotos, PendingPhotoStore
from ai_trainer.application.machine_resolution import MachineResolverPort
from ai_trainer.application.ports.band_order import BandOrderPort
from ai_trainer.application.ports.clock import ClockPort
from ai_trainer.application.ports.conversation import (
    Extraction,
    FixedReply,
    ReplyContext,
    Routing,
    TemplateRef,
)
from ai_trainer.application.ports.draft_settling import DecisionRef, DraftSettlerPort
from ai_trainer.application.ports.drafts import GymAnswer, GymSettle, ReplyLine
from ai_trainer.application.ports.fast_router import FastRoute, FastRouterPort
from ai_trainer.application.ports.llm_gateway import (
    LlmGatewayResult,
    LlmStreamEvent,
    StreamEnd,
    TextChunk,
)
from ai_trainer.application.ports.machine_reader import MachineReaderPort
from ai_trainer.application.ports.past_session_copy import PastSessionCopierPort
from ai_trainer.application.ports.question_sport import QuestionRead
from ai_trainer.application.reply import ReplyServices
from ai_trainer.application.venue_settling import VenueSettlerPort
from ai_trainer.application.venues import MyGyms
from ai_trainer.domain.athlete_profile import AthleteProfile
from ai_trainer.domain.chat import ChatMessage, ChatRole, Conversation
from ai_trainer.domain.clarification import (
    NEW_SESSION_OPTION,
    SAME_SESSION_PURPOSE,
    VENUE_PURPOSE,
    Clarification,
    ClarificationNotFoundError,
    ClarificationResolvedError,
    ClarificationStatus,
    StoredClarification,
)
from ai_trainer.domain.conversation import Intent, IntentKind
from ai_trainer.domain.exercises import ExerciseLabel
from ai_trainer.domain.goals import Goal
from ai_trainer.domain.knowledge_search import CitedSource
from ai_trainer.domain.llm_calls import LlmCallOutcome
from ai_trainer.domain.sports.base import ExtractionQuestion, SessionExtraction, SportPlugin
from ai_trainer.domain.sports.climbing.extraction import ClimbingExtraction, ExtractedClimb
from ai_trainer.domain.sports.registry import SportRegistry, default_sport_registry
from ai_trainer.domain.training import (
    DraftAwaitingAnswerError,
    DraftConfirmedError,
    DraftDiscardedError,
    DraftNotFoundError,
    DraftStatus,
    SessionDraft,
    SessionNotFoundError,
    SessionSpan,
    StoredDraft,
    gym_fits,
)
from ai_trainer.domain.users import User, UserStatus
from ai_trainer.domain.venues import Venue, VenueDetails, VenueNotFoundError
from ai_trainer.web.chat import build_chat_router

FROZEN_NOW = datetime(2026, 10, 2, 9, 30, tzinfo=UTC)
# The default `session_merge_window_min` (B16).
MERGE_WINDOW = timedelta(minutes=30)

# Every app sport names an extraction template since #159, so a log only gets the "not yet"
# reply for one that doesn't: this test-only sport, registered after the app's own.
UNLOGGABLE_SPORT = "rowing"


def sports_with_rowing() -> SportRegistry:
    """The app's sports plus `UNLOGGABLE_SPORT`, which names no extraction template."""
    return SportRegistry(
        [
            *default_sport_registry().all(),
            SportPlugin(id=UNLOGGABLE_SPORT, label_key="sport.rowing.label", icon="route"),
        ]
    )


class FixedClock:
    def now(self) -> datetime:
        return FROZEN_NOW


class InMemoryConversationRepository:
    """Hides conversations older than the retention window on read, as the database adapter
    does (ADR-0021); `clock` is public so a test can move time."""

    def __init__(self, clock: ClockPort | None = None, retention_days: int = 14) -> None:
        self.rows: list[tuple[UUID, Conversation]] = []
        self.clock: ClockPort = clock or FixedClock()
        self.retention = timedelta(days=retention_days)

    def _live(self, conversation: Conversation) -> bool:
        return conversation.last_message_at >= self.clock.now() - self.retention

    async def create(self, user_id: UUID, title: str | None, now: datetime) -> Conversation:
        conversation = Conversation(id=uuid4(), title=title, created_at=now, last_message_at=now)
        self.rows.append((user_id, conversation))
        return conversation

    async def get(self, user_id: UUID, conversation_id: UUID) -> Conversation | None:
        return next(
            (
                conversation
                for owner, conversation in self.rows
                if owner == user_id
                and conversation.id == conversation_id
                and self._live(conversation)
            ),
            None,
        )

    async def list_recent(self, user_id: UUID, limit: int) -> Sequence[Conversation]:
        own = [
            conversation
            for owner, conversation in self.rows
            if owner == user_id and self._live(conversation)
        ]
        # Ties go by id, latest first, as the database adapter orders them.
        return sorted(
            own,
            key=lambda conversation: (conversation.last_message_at, conversation.id),
            reverse=True,
        )[:limit]

    async def purge_before(self, cutoff: datetime) -> int:
        kept = [(owner, c) for owner, c in self.rows if c.last_message_at >= cutoff]
        deleted = len(self.rows) - len(kept)
        self.rows = kept
        return deleted

    async def touch(self, user_id: UUID, conversation_id: UUID, when: datetime) -> None:
        self.rows = [
            (
                owner,
                conversation.model_copy(
                    update={"last_message_at": max(conversation.last_message_at, when)}
                )
                if owner == user_id and conversation.id == conversation_id
                else conversation,
            )
            for owner, conversation in self.rows
        ]


class InMemoryChatRepository:
    """Owns an in-memory `conversations` store the way the database holds both tables. A
    message's conversation must be one of its user's, as the foreign key and the application
    layer's lookup guarantee in production."""

    def __init__(self) -> None:
        self.rows: list[tuple[UUID, ChatMessage]] = []
        self.conversations = InMemoryConversationRepository()

    async def add(
        self,
        user_id: UUID,
        conversation_id: UUID,
        role: ChatRole,
        text: str,
        created_at: datetime,
        *,
        sports: Sequence[str] = (),
        template_id: str | None = None,
        template_version: int | None = None,
        sources: Sequence[CitedSource] = (),
    ) -> ChatMessage:
        assert await self.conversations.get(user_id, conversation_id) is not None
        message = ChatMessage(
            id=uuid4(),
            conversation_id=conversation_id,
            role=role,
            text=text,
            created_at=created_at,
            sports=tuple(sports),
            template_id=template_id,
            template_version=template_version,
            sources=tuple(sources),
        )
        self.rows.append((user_id, message))
        return message

    async def start(self, user_id: UUID, title: str | None = "A chat") -> UUID:
        """A test's shortcut: a new conversation for `user_id`, created at `FROZEN_NOW`."""
        return (await self.conversations.create(user_id, title, FROZEN_NOW)).id

    async def conversation_of(self, user_id: UUID) -> UUID:
        """A test's shortcut: the first conversation `user_id` started, started now if none."""
        own = [conversation for owner, conversation in self.conversations.rows if owner == user_id]
        return own[0].id if own else await self.start(user_id)

    def _own(self, user_id: UUID) -> list[ChatMessage]:
        """Ordered by `created_at` like the real repository; ties keep insertion order."""
        own = [message for owner, message in self.rows if owner == user_id]
        return sorted(own, key=lambda message: message.created_at)

    def _thread(self, user_id: UUID, conversation_id: UUID) -> list[ChatMessage]:
        return [
            message for message in self._own(user_id) if message.conversation_id == conversation_id
        ]

    async def get(self, user_id: UUID, message_id: UUID) -> ChatMessage | None:
        return next((message for message in self._own(user_id) if message.id == message_id), None)

    async def list_recent(
        self, user_id: UUID, conversation_id: UUID, limit: int
    ) -> Sequence[ChatMessage]:
        return self._thread(user_id, conversation_id)[-limit:]

    async def list_before(
        self, user_id: UUID, before: ChatMessage, limit: int
    ) -> Sequence[ChatMessage]:
        thread = self._thread(user_id, before.conversation_id)
        return thread[: thread.index(before)][-limit:]

    async def list_replies(self, user_id: UUID, to: ChatMessage) -> Sequence[ChatMessage]:
        thread = self._thread(user_id, to.conversation_id)
        later = thread[thread.index(to) + 1 :]
        return list(takewhile(lambda message: message.role is ChatRole.ASSISTANT, later))

    async def replace_part(
        self,
        user_id: UUID,
        message_id: UUID,
        *,
        expected_template_id: str,
        text: str,
        template_id: str,
        template_version: int,
    ) -> ChatMessage | None:
        for index, (owner, message) in enumerate(self.rows):
            if (owner, message.id, message.template_id) == (
                user_id,
                message_id,
                expected_template_id,
            ):
                replaced = message.model_copy(
                    update={
                        "text": text,
                        "template_id": template_id,
                        "template_version": template_version,
                    }
                )
                self.rows[index] = (owner, replaced)
                return replaced
        return None

    def all_of(self, user_id: UUID) -> list[ChatMessage]:
        """Every message of `user_id`, in every conversation, oldest first."""
        return self._own(user_id)


class InMemoryProfile:
    """The athlete's sports, goals and profile, the only parts of onboarding a reply reads."""

    def __init__(
        self,
        sports: Mapping[UUID, Sequence[str]] | None = None,
        goals: Mapping[UUID, Sequence[Goal]] | None = None,
        profiles: Mapping[UUID, AthleteProfile] | None = None,
    ) -> None:
        self.sports = dict(sports or {})
        self.goals = dict(goals or {})
        self.profiles = dict(profiles or {})

    async def get_profile(self, user_id: UUID) -> AthleteProfile | None:
        return self.profiles.get(user_id)

    async def list_sports(self, user_id: UUID) -> Sequence[str]:
        return self.sports.get(user_id, [])

    async def list_goals(self, user_id: UUID) -> Sequence[Goal]:
        return self.goals.get(user_id, [])

    async def replace_sports(
        self,
        user_id: UUID,
        sport_ids: Sequence[str],
        *,
        general_goals_of: Sequence[str] = (),
        delete_goals_of: Sequence[str] = (),
    ) -> None:
        raise NotImplementedError

    async def replace_goals(self, user_id: UUID, goals: Sequence[Goal]) -> None:
        raise NotImplementedError

    async def set_onboarded_at(self, user_id: UUID, when: datetime | None) -> None:
        raise NotImplementedError


class InMemoryTrainingSessions:
    """The athlete's saved sessions as continuity sees them: the latest per user and sport,
    and the payloads of their recent sessions per user and sport, most recent first."""

    def __init__(self) -> None:
        self.latest: dict[tuple[UUID, str], SessionSpan] = {}
        self.payloads: dict[tuple[UUID, str], list[dict[str, JsonValue]]] = {}

    async def latest_in_sport(self, user_id: UUID, sport_id: str) -> SessionSpan | None:
        return self.latest.get((user_id, sport_id))

    async def recent_payloads(
        self, user_id: UUID, sport_id: str, limit: int
    ) -> Sequence[Mapping[str, JsonValue]]:
        return self.payloads.get((user_id, sport_id), [])[:limit]


class InMemoryVenues:
    """`VenuesPort` in memory (ADR-0027). `reads` counts the lists read."""

    def __init__(self) -> None:
        self.rows: list[tuple[UUID, Venue]] = []
        self.reads = 0

    def own(self, user_id: UUID) -> list[Venue]:
        found = [venue for owner, venue in self.rows if owner == user_id]
        return sorted(found, key=lambda venue: venue.name.lower())

    async def list(self, user_id: UUID) -> Sequence[Venue]:
        self.reads += 1
        return self.own(user_id)

    async def add(self, user_id: UUID, details: VenueDetails, *, when: datetime) -> Venue:
        venue = Venue(id=uuid4(), **details.model_dump())
        self.rows.append((user_id, venue))
        return venue

    async def edit(
        self,
        user_id: UUID,
        venue_id: UUID,
        details: VenueDetails,
        *,
        when: datetime,
        keep_equivalents: bool = True,
    ) -> Venue:
        raise NotImplementedError

    async def remove(self, user_id: UUID, venue_id: UUID) -> None:
        self.rows = [row for row in self.rows if (row[0], row[1].id) != (user_id, venue_id)]


class InMemoryDraftRepository:
    """`session_drafts` in memory. A draft's message must be its user's, as the foreign key and
    the reply's lookup guarantee in production."""

    def __init__(self) -> None:
        self.rows: list[tuple[UUID, StoredDraft]] = []
        self.confirmed_at: dict[UUID, datetime] = {}
        self.discarded_at: dict[UUID, datetime] = {}
        self.removed_sessions: list[UUID] = []
        self.undone_at: dict[UUID, datetime] = {}
        # Each draft's `extends_session_id` as added, and the spans `extends` is read from.
        self.extends_ids: dict[UUID, UUID | None] = {}
        self.spans: dict[UUID, SessionSpan] = {}
        # The questions a draft's card asks (ticket #166): an open one blocks its confirm.
        self.questions: InMemoryClarificationRepository | None = None
        # The chat store paired with this fake for atomic `add_with_reply` (issue #819).
        self.chat: InMemoryChatRepository | None = None
        # The athlete's gyms, which `set_gym` checks a pick against (#970).
        self.venues = InMemoryVenues()

    def _awaiting(self, user_id: UUID, draft_id: UUID) -> bool:
        return self.questions is not None and any(
            row.draft_id == draft_id and row.status == "open"
            for row in self.questions.all_of(user_id)
        )

    async def add(
        self,
        user_id: UUID,
        conversation_id: UUID,
        message_id: UUID,
        sport_id: str,
        draft: SessionDraft,
        *,
        payload_version: int,
        created_at: datetime,
        extends_session_id: UUID | None = None,
        athlete_venue_id: UUID | None = None,
        asks: Clarification | None = None,
        template_id: str | None = None,
        template_version: int | None = None,
        plan_session_id: UUID | None = None,
    ) -> StoredDraft:
        stored = StoredDraft(
            id=uuid4(),
            conversation_id=conversation_id,
            message_id=message_id,
            sport_id=sport_id,
            draft=draft,
            payload_version=payload_version,
            status="pending",
            extends=None if extends_session_id is None else self.spans.get(extends_session_id),
            athlete_venue_id=athlete_venue_id,
            plan_session_id=plan_session_id,
            template_id=template_id,
            template_version=template_version,
            created_at=created_at,
        )
        self.rows.append((user_id, stored))
        self.extends_ids[stored.id] = extends_session_id
        self._ask(user_id, stored, asks, created_at)
        return stored

    async def add_with_reply(
        self,
        user_id: UUID,
        conversation_id: UUID,
        message_id: UUID,
        sport_id: str,
        draft: SessionDraft,
        *,
        payload_version: int,
        created_at: datetime,
        reply: ReplyLine,
        extends_session_id: UUID | None = None,
        athlete_venue_id: UUID | None = None,
        asks: Clarification | None = None,
        template_id: str | None = None,
        template_version: int | None = None,
    ) -> tuple[StoredDraft, ChatMessage]:
        assert self.chat is not None
        stored = await self.add(
            user_id,
            conversation_id,
            message_id,
            sport_id,
            draft,
            payload_version=payload_version,
            created_at=created_at,
            extends_session_id=extends_session_id,
            athlete_venue_id=athlete_venue_id,
            asks=asks,
            template_id=template_id,
            template_version=template_version,
        )
        line = await self.chat.add(
            user_id,
            conversation_id,
            ChatRole.ASSISTANT,
            reply.text,
            reply.created_at,
            sports=reply.sports,
            template_id=reply.template_id,
            template_version=reply.template_version,
            sources=reply.sources,
        )
        return stored, line

    def _ask(
        self, user_id: UUID, draft: StoredDraft, asks: Clarification | None, at: datetime
    ) -> None:
        """The question stored with its draft, as one transaction stores both (#166)."""
        if asks is None:
            return
        assert self.questions is not None
        self.questions.rows.append(
            (
                user_id,
                StoredClarification(
                    id=uuid4(),
                    conversation_id=draft.conversation_id,
                    message_id=draft.message_id,
                    purpose=asks.card_purpose,
                    clarification=asks,
                    status="open",
                    draft_id=draft.id,
                    created_at=at,
                ),
            )
        )

    async def list_shown(self, user_id: UUID, conversation_id: UUID) -> Sequence[StoredDraft]:
        return [
            draft
            for owner, draft in self.rows
            if owner == user_id and draft.conversation_id == conversation_id
        ]

    async def get(self, user_id: UUID, draft_id: UUID) -> StoredDraft:
        for owner, draft in self.rows:
            if owner == user_id and draft.id == draft_id:
                # The session's span is read live, as the repository's join does.
                span = draft.extends and self.spans.get(draft.extends.id, draft.extends)
                return draft.model_copy(update={"extends": span})
        raise DraftNotFoundError(draft_id)

    async def update(
        self, user_id: UUID, draft_id: UUID, draft: SessionDraft, *, payload_version: int
    ) -> StoredDraft:
        for index, (owner, stored) in enumerate(self.rows):
            if owner != user_id or stored.id != draft_id:
                continue
            if stored.status == "confirmed":
                raise DraftConfirmedError(draft_id)
            if stored.status == "discarded":
                raise DraftDiscardedError(draft_id)
            stored = stored.model_copy(update={"draft": draft, "payload_version": payload_version})
            self.rows[index] = (owner, stored)
            return stored
        raise DraftNotFoundError(draft_id)

    async def set_gym(
        self,
        user_id: UUID,
        draft_id: UUID,
        venue_id: UUID | None,
        *,
        outdoors: bool,
        new_gym_name: str | None = None,
        answers: GymAnswer | None = None,
    ) -> StoredDraft:
        """Mirrors the SQL adapter: drops `extends` and abandons open `same_session` questions
        when the pick is Outdoors, a pending new gym, or no longer fits the offered session
        (#973, #975), and closes the draft's gym question, answered by `answers` or abandoned
        (#981). A gym that isn't the user's changes nothing."""
        stored = await self.get(user_id, draft_id)
        if stored.status == "confirmed":
            raise DraftConfirmedError(draft_id)
        if stored.status == "discarded":
            raise DraftDiscardedError(draft_id)
        pending_name: str | None = None
        if new_gym_name is not None:
            match = next(
                (v for v in self.venues.own(user_id) if v.name.lower() == new_gym_name.lower()),
                None,
            )
            if match is not None:
                venue_id, outdoors = match.id, False
            else:
                venue_id, outdoors, pending_name = None, False, new_gym_name
        elif venue_id is not None and venue_id not in {v.id for v in self.venues.own(user_id)}:
            raise VenueNotFoundError
        if self.questions is not None:
            await self._close_gym_question(self.questions, user_id, draft_id, answers)
        drop_extends = (
            outdoors
            or pending_name is not None
            or (
                stored.extends is not None
                and not gym_fits(venue_id, outdoors, stored.extends.athlete_venue_id)
            )
        )
        picked = stored.model_copy(
            update={
                "athlete_venue_id": venue_id,
                "draft": stored.draft.model_copy(
                    update={"outdoors": outdoors, "new_gym_name": pending_name}
                ),
                "extends": None if drop_extends else stored.extends,
            }
        )
        self.rows = [(o, picked if d.id == draft_id else d) for o, d in self.rows]
        if self.questions is not None:
            for index, (owner, question) in enumerate(self.questions.rows):
                if (
                    owner != user_id
                    or question.draft_id != draft_id
                    or question.purpose != SAME_SESSION_PURPOSE
                    or question.status != "open"
                ):
                    continue
                offered = next(
                    (
                        UUID(option.id)
                        for option in question.clarification.options
                        if option.id != NEW_SESSION_OPTION
                    ),
                    None,
                )
                span = None if offered is None else self.spans.get(offered)
                if (
                    outdoors
                    or span is None
                    or not gym_fits(venue_id, outdoors, span.athlete_venue_id)
                ):
                    self.questions.rows[index] = (
                        owner,
                        question.model_copy(update={"status": "abandoned"}),
                    )
        return picked

    @staticmethod
    async def _close_gym_question(
        questions: InMemoryClarificationRepository,
        user_id: UUID,
        draft_id: UUID,
        answers: GymAnswer | None,
    ) -> None:
        if answers is not None:
            await questions.resolve(
                user_id,
                answers.clarification_id,
                "answered",
                option_ids=[answers.option_id],
                resolved_at=answers.answered_at,
            )
            return
        for index, (owner, question) in enumerate(questions.rows):
            if (owner, question.draft_id, question.purpose, question.status) == (
                user_id,
                draft_id,
                VENUE_PURPOSE,
                "open",
            ):
                questions.rows[index] = (
                    owner,
                    question.model_copy(update={"status": "abandoned"}),
                )

    async def change_sport(
        self,
        user_id: UUID,
        draft_id: UUID,
        sport_id: str,
        draft: SessionDraft,
        *,
        payload_version: int,
        extends_session_id: UUID | None,
        athlete_venue_id: UUID | None = None,
        asks: Clarification | None = None,
        asked_at: datetime | None = None,
        template_id: str | None = None,
        template_version: int | None = None,
    ) -> StoredDraft:
        for index, (owner, stored) in enumerate(self.rows):
            if owner != user_id or stored.id != draft_id:
                continue
            if stored.status == "confirmed":
                raise DraftConfirmedError(draft_id)
            if stored.status == "discarded":
                raise DraftDiscardedError(draft_id)
            stored = stored.model_copy(
                update={
                    "sport_id": sport_id,
                    "draft": draft,
                    "athlete_venue_id": athlete_venue_id,
                    "payload_version": payload_version,
                    "template_id": template_id,
                    "template_version": template_version,
                    "extends": None
                    if extends_session_id is None
                    else self.spans.get(extends_session_id),
                }
            )
            self.rows[index] = (owner, stored)
            self.extends_ids[draft_id] = extends_session_id
            if self.questions is not None:
                self.questions.abandon_on(user_id, draft_id)
            self._ask(user_id, stored, asks, asked_at or stored.created_at)
            return stored
        raise DraftNotFoundError(draft_id)

    async def settle_session(
        self,
        user_id: UUID,
        draft_id: UUID,
        clarification_id: UUID,
        option_id: str,
        *,
        extends_session_id: UUID | None,
        answered_at: datetime,
        asks: Clarification | None = None,
        settle_gym: GymSettle | None = None,
    ) -> StoredDraft:
        for index, (owner, stored) in enumerate(self.rows):
            if owner != user_id or stored.id != draft_id:
                continue
            if stored.status == "confirmed":
                raise DraftConfirmedError(draft_id)
            if stored.status == "discarded":
                raise DraftDiscardedError(draft_id)
            assert self.questions is not None
            question = await self.questions.get(user_id, clarification_id)
            if question.draft_id != draft_id or question.status != "open":
                raise ClarificationResolvedError(clarification_id)
            await self.questions.resolve(
                user_id,
                clarification_id,
                "answered",
                option_ids=[option_id],
                resolved_at=answered_at,
            )
            span = None if extends_session_id is None else self.spans.get(extends_session_id)
            if span is not None and not gym_fits(
                stored.athlete_venue_id, stored.draft.outdoors, span.athlete_venue_id
            ):
                span = None
            resolved_venue_id = stored.athlete_venue_id
            if span is not None and resolved_venue_id is None and span.athlete_venue_id is not None:
                resolved_venue_id = span.athlete_venue_id
            elif (
                extends_session_id is None
                and settle_gym is not None
                and resolved_venue_id is None
                and not stored.draft.outdoors
                and stored.draft.new_gym_name is None
            ):
                picked = settle_gym(stored.draft, self.venues.own(user_id))
                if isinstance(picked, Venue):
                    resolved_venue_id = picked.id
                elif asks is None:
                    asks = picked
            stored = stored.model_copy(
                update={"extends": span, "athlete_venue_id": resolved_venue_id}
            )
            self.rows[index] = (owner, stored)
            self.extends_ids[draft_id] = None if span is None else extends_session_id
            self._ask(user_id, stored, asks, answered_at)
            return stored
        raise DraftNotFoundError(draft_id)

    async def settle_name(
        self,
        user_id: UUID,
        draft_id: UUID,
        clarification_id: UUID,
        *,
        option_id: str | None,
        settle: Callable[[SessionDraft], SessionDraft],
        asks: Clarification | None,
        answered_at: datetime,
        typed_name: str | None = None,
    ) -> StoredDraft:
        for index, (owner, stored) in enumerate(self.rows):
            if owner != user_id or stored.id != draft_id:
                continue
            if stored.status == "confirmed":
                raise DraftConfirmedError(draft_id)
            if stored.status == "discarded":
                raise DraftDiscardedError(draft_id)
            assert self.questions is not None
            question = await self.questions.get(user_id, clarification_id)
            if question.draft_id != draft_id or question.status != "open":
                raise ClarificationResolvedError(clarification_id)
            await self.questions.resolve(
                user_id,
                clarification_id,
                "abandoned" if option_id is None else "answered",
                option_ids=[] if option_id is None else [option_id],
                resolved_at=answered_at,
            )
            if typed_name is not None:
                self.questions.name_answer(user_id, clarification_id, typed_name)
            draft = settle(stored.draft)
            stored = stored.model_copy(update={"draft": draft})
            self.rows[index] = (owner, stored)
            self._ask(user_id, stored, asks, answered_at)
            return stored
        raise DraftNotFoundError(draft_id)

    async def confirm(
        self, user_id: UUID, draft_id: UUID, *, confirmed_at: datetime
    ) -> StoredDraft:
        for index, (owner, draft) in enumerate(self.rows):
            if owner != user_id or draft.id != draft_id:
                continue
            if draft.status == "discarded":
                raise DraftDiscardedError(draft_id)
            if draft.status == "pending" and self._awaiting(user_id, draft_id):
                raise DraftAwaitingAnswerError(draft_id)
            if draft.status == "pending":
                draft = draft.model_copy(update={"status": "confirmed", "session_id": uuid4()})
                self.rows[index] = (owner, draft)
                self.confirmed_at[draft.id] = confirmed_at
            return draft
        raise DraftNotFoundError(draft_id)

    async def discard(
        self, user_id: UUID, draft_id: UUID, *, discarded_at: datetime
    ) -> StoredDraft:
        for index, (owner, draft) in enumerate(self.rows):
            if owner != user_id or draft.id != draft_id:
                continue
            if draft.status == "confirmed":
                raise DraftConfirmedError(draft_id)
            if draft.status == "pending":
                draft = draft.model_copy(update={"status": "discarded"})
                self.rows[index] = (owner, draft)
                self.discarded_at[draft.id] = discarded_at
            return draft
        raise DraftNotFoundError(draft_id)

    async def undo(self, user_id: UUID, draft_id: UUID, *, undone_at: datetime) -> StoredDraft:
        for index, (owner, draft) in enumerate(self.rows):
            if owner != user_id or draft.id != draft_id:
                continue
            if draft.session_id is None:
                raise SessionNotFoundError(draft_id)
            self.removed_sessions.append(draft.session_id)
            self.undone_at[draft.id] = undone_at
            draft = draft.model_copy(update={"session_id": None})
            self.rows[index] = (owner, draft)
            return draft
        raise DraftNotFoundError(draft_id)

    def set_status(self, draft_id: UUID, status: DraftStatus) -> None:
        """A confirmed draft has its session, as a confirm gives it one."""
        update: dict[str, object] = {"status": status}
        if status == "confirmed":
            update["session_id"] = uuid4()
        self.rows = [
            (owner, draft.model_copy(update=update) if draft.id == draft_id else draft)
            for owner, draft in self.rows
        ]

    def all_of(self, user_id: UUID) -> list[StoredDraft]:
        return [draft for owner, draft in self.rows if owner == user_id]


class InMemoryClarificationRepository:
    """`clarifications` in memory, with the one-way `open` to `answered`/`abandoned` move."""

    def __init__(self) -> None:
        self.rows: list[tuple[UUID, StoredClarification]] = []

    async def add(
        self,
        user_id: UUID,
        conversation_id: UUID,
        message_id: UUID,
        purpose: str,
        clarification: Clarification,
        *,
        created_at: datetime,
        draft_id: UUID | None = None,
    ) -> StoredClarification:
        stored = StoredClarification(
            id=uuid4(),
            conversation_id=conversation_id,
            message_id=message_id,
            purpose=purpose,
            clarification=clarification,
            status="open",
            draft_id=draft_id,
            created_at=created_at,
        )
        self.rows.append((user_id, stored))
        return stored

    async def list_shown(
        self, user_id: UUID, conversation_id: UUID
    ) -> Sequence[StoredClarification]:
        return [
            row
            for owner, row in self.rows
            if owner == user_id and row.conversation_id == conversation_id
        ]

    async def get(self, user_id: UUID, clarification_id: UUID) -> StoredClarification:
        for owner, row in self.rows:
            if owner == user_id and row.id == clarification_id:
                return row
        raise ClarificationNotFoundError(clarification_id)

    async def resolve(
        self,
        user_id: UUID,
        clarification_id: UUID,
        status: ClarificationStatus,
        *,
        option_ids: Sequence[str] | None,
        resolved_at: datetime,
    ) -> StoredClarification:
        for index, (owner, row) in enumerate(self.rows):
            if owner != user_id or row.id != clarification_id:
                continue
            if row.status != "open":
                raise ClarificationResolvedError(clarification_id)
            row = row.model_copy(
                update={
                    "status": status,
                    "answer_option_ids": None if option_ids is None else tuple(option_ids),
                    "answered_at": resolved_at,
                }
            )
            self.rows[index] = (owner, row)
            return row
        raise ClarificationNotFoundError(clarification_id)

    async def revise(
        self, user_id: UUID, clarification_id: UUID, clarification: Clarification
    ) -> StoredClarification:
        for index, (owner, row) in enumerate(self.rows):
            if owner != user_id or row.id != clarification_id:
                continue
            if row.status != "open":
                raise ClarificationResolvedError(clarification_id)
            row = row.model_copy(update={"clarification": clarification})
            self.rows[index] = (owner, row)
            return row
        raise ClarificationNotFoundError(clarification_id)

    def name_answer(self, user_id: UUID, clarification_id: UUID, typed_name: str) -> None:
        for index, (owner, row) in enumerate(self.rows):
            if owner == user_id and row.id == clarification_id:
                document = row.clarification.model_copy(update={"typed_name": typed_name})
                self.rows[index] = (owner, row.model_copy(update={"clarification": document}))

    async def reopen(self, user_id: UUID, clarification_id: UUID) -> None:
        for index, (owner, row) in enumerate(self.rows):
            if owner == user_id and row.id == clarification_id and row.status == "answered":
                reopened = row.model_copy(
                    update={"status": "open", "answer_option_ids": None, "answered_at": None}
                )
                self.rows[index] = (owner, reopened)

    def abandon_on(self, user_id: UUID, draft_id: UUID) -> None:
        """What a draft's sport change does to the question still open on its card (#166)."""
        for index, (owner, row) in enumerate(self.rows):
            if owner == user_id and row.draft_id == draft_id and row.status == "open":
                self.rows[index] = (owner, row.model_copy(update={"status": "abandoned"}))

    def all_of(self, user_id: UUID) -> list[StoredClarification]:
        return [row for owner, row in self.rows if owner == user_id]


NOT_YET_TEXT = "I can't do that one yet."
DRAFT_READY_TEXT = "Here's the session."
DRAFT_FAILED_TEXT = "I couldn't draft this one."
SPORT_QUESTION_TEXT = "Which sport was that?"
SAME_SESSION_QUESTION_TEXT = "Was this part of your earlier session?"
READING_QUESTION_TEXT = "Which did you mean?"
EXERCISE_QUESTION_TEXT = "Which exercise is this?"
VENUE_QUESTION_TEXT = "Which gym was this session at?"
VENUE_PROPOSAL_TEXT = "Should I use this gym?"
MACHINE_QUESTION_TEXT = "Which machine is this?"
NOT_A_MACHINE_QUESTION_TEXT = (
    "I didn't spot a gym machine in that photo — how would you like to continue?"
)
COPY_SESSION_QUESTION_TEXT = "Which of your sessions from that day should I copy?"
COPY_SESSION_NOT_FOUND_TEXT = "I couldn't find a saved gym session on that date."
COPY_SESSION_GYM_ONLY_TEXT = "Copying a past session is only available for gym workouts right now."
OPEN_CARD_CLARIFY_TEXT = (
    "I'm not sure which option or exercise you meant. Please tap an option on the card or name"
    " the exact item."
)
DRAFT_FILTERED_TEXT = "Updated your draft — check it below before saving."
CHITCHAT_TEMPLATE = TemplateRef(id="chitchat", version=1)
NOT_YET_TEMPLATE = TemplateRef(id="not_yet", version=1)
DRAFT_READY_TEMPLATE = TemplateRef(id="draft_ready", version=1)
DRAFT_FAILED_TEMPLATE = TemplateRef(id="draft_failed", version=1)
SPORT_QUESTION_TEMPLATE = TemplateRef(id="sport_question", version=1)
SAME_SESSION_QUESTION_TEMPLATE = TemplateRef(id="same_session_question", version=1)
READING_QUESTION_TEMPLATE = TemplateRef(id="reading_question", version=1)
EXERCISE_QUESTION_TEMPLATE = TemplateRef(id="exercise_question", version=1)
VENUE_QUESTION_TEMPLATE = TemplateRef(id="venue_question", version=1)
VENUE_PROPOSAL_TEMPLATE = TemplateRef(id="venue_proposal", version=1)
MACHINE_QUESTION_TEMPLATE = TemplateRef(id="machine_question", version=1)
NOT_A_MACHINE_QUESTION_TEMPLATE = TemplateRef(id="not_a_machine_question", version=1)
COPY_SESSION_QUESTION_TEMPLATE = TemplateRef(id="copy_session_question", version=1)
COPY_SESSION_NOT_FOUND_TEMPLATE = TemplateRef(id="copy_session_not_found", version=1)
COPY_SESSION_GYM_ONLY_TEMPLATE = TemplateRef(id="copy_session_gym_only", version=1)
OPEN_CARD_CLARIFY_TEMPLATE = TemplateRef(id="open_card_clarify", version=1)
DRAFT_FILTERED_TEMPLATE = TemplateRef(id="draft_filtered", version=1)
CLIMBING_EXTRACT_TEMPLATE = TemplateRef(id="climbing.extract", version=1)
# "I climbed 3 6A and 2 6B boulders", sent at `FROZEN_NOW` with no date (Europe/Warsaw).
THREE_6A_TWO_6B = ClimbingExtraction(
    occurred_on=date(2026, 10, 2),
    date_source="assumed_today",
    activities=[
        ExtractedClimb(kind="boulder", count=3, grade="6A"),
        ExtractedClimb(kind="boulder", count=2, grade="6B"),
    ],
)


@dataclass
class ScriptedConversation:
    """Routes every message to `intents` (or fails with `route_outcome`) and streams
    `chunks` from chitchat (or fails with `chitchat_outcome` after them). Each list entry
    scripts one call; the last one repeats. Records every context it was given."""

    intents: list[list[Intent]] = field(default_factory=lambda: [[Intent(kind="chitchat")]])
    route_outcomes: list[LlmCallOutcome] = field(default_factory=lambda: [LlmCallOutcome.SUCCESS])
    chunks: list[str] = field(default_factory=lambda: ["Hey! ", "Good to hear from you."])
    chitchat_outcomes: list[LlmCallOutcome] = field(
        default_factory=lambda: [LlmCallOutcome.SUCCESS]
    )
    # The router answers `route_delay` seconds after `route_after` is set (at once when unset).
    route_delay: float = 0.0
    route_delays: list[float] = field(default_factory=list)
    route_after: asyncio.Event | None = None
    # Chitchat streaming timing, per-call chunks and gating (for local wait-state replay, #1094).
    chitchat_first_chunk_delay: float = 0.0
    chitchat_first_chunk_delays: list[float] = field(default_factory=list)
    chitchat_chunk_delay: float = 0.0
    chitchat_after: asyncio.Event | None = None
    chitchat_after_per_call: dict[int, asyncio.Event] = field(default_factory=dict)
    chitchat_started: dict[int, asyncio.Event] = field(default_factory=dict)
    chitchat_chunks_per_call: list[list[str]] = field(default_factory=list)
    answer_first_chunk_delay: float = 0.0
    extract_delay: float = 0.0
    # What each extraction call returns: a draft or its question, or `None` with
    # `extract_outcomes`' outcome. A question is only returned to a call that may ask.
    extractions: list[SessionExtraction | ExtractionQuestion | None] = field(
        default_factory=lambda: [THREE_6A_TWO_6B]
    )
    extract_outcomes: list[LlmCallOutcome] = field(default_factory=lambda: [LlmCallOutcome.SUCCESS])
    # Per sport, in place of the two lists above: each entry scripts that sport's next call.
    sport_extractions: dict[str, SessionExtraction | ExtractionQuestion] = field(
        default_factory=dict
    )
    sport_outcomes: dict[str, list[LlmCallOutcome]] = field(default_factory=dict)
    # A sport's extraction answers only once its event is set; each call sets `extract_started`.
    extract_waits: dict[str, asyncio.Event] = field(default_factory=dict)
    extract_started: dict[str, asyncio.Event] = field(default_factory=dict)
    routed: list[ReplyContext] = field(default_factory=list)
    chitchatted: list[ReplyContext] = field(default_factory=list)
    extracted: list[tuple[ReplyContext, str]] = field(default_factory=list)
    # Each extraction call's `recent`, `answers` and `may_ask`, in call order.
    extract_gyms: list[tuple[Venue, ...]] = field(default_factory=list)
    extract_options: list[tuple[tuple[str, ...], tuple[str, ...], bool]] = field(
        default_factory=list
    )
    closed_streams: int = 0
    # The answer specialist (#421): what it streams, how each call ends, and who it was asked.
    answer_chunks: list[str] = field(default_factory=lambda: ["Your bench ", "is 45 kg."])
    answer_outcomes: list[LlmCallOutcome] = field(default_factory=lambda: [LlmCallOutcome.SUCCESS])
    answered: list[tuple[ReplyContext, str]] = field(default_factory=list)
    # The plan specialist's calls, each with the sport it was asked about (#1087).
    plan_answered: list[tuple[ReplyContext, str | None]] = field(default_factory=list)
    # The sources a successful answer cited (#428).
    answer_sources: tuple[CitedSource, ...] = ()

    @property
    def chitchat_template(self) -> TemplateRef:
        return CHITCHAT_TEMPLATE

    def answer_template(self, sport_id: str) -> TemplateRef:
        return TemplateRef(id=f"{sport_id}.answer", version=1)

    async def stream_answer(
        self, context: ReplyContext, sport_id: str
    ) -> AsyncGenerator[LlmStreamEvent]:
        call = len(self.answered)
        self.answered.append((context, sport_id))
        if self.answer_first_chunk_delay > 0:
            await asyncio.sleep(self.answer_first_chunk_delay)
        outcome = self.answer_outcomes[min(call, len(self.answer_outcomes) - 1)]
        for chunk in self.answer_chunks:
            yield TextChunk(chunk)
        output = "".join(self.answer_chunks) if outcome is LlmCallOutcome.SUCCESS else None
        yield StreamEnd(
            LlmGatewayResult(
                output=output,
                friendly_error=None if output is not None else "failed",
                outcome=outcome,
            ),
            sources=self.answer_sources if output is not None else (),
        )

    @property
    def plan_answer_template(self) -> TemplateRef:
        return TemplateRef(id="plan.answer", version=1)

    async def stream_plan_answer(
        self, context: ReplyContext, sport_id: str | None
    ) -> AsyncGenerator[LlmStreamEvent]:
        self.plan_answered.append((context, sport_id))
        yield TextChunk("Thursday is rest.")
        yield StreamEnd(
            LlmGatewayResult(
                output="Thursday is rest.", friendly_error=None, outcome=LlmCallOutcome.SUCCESS
            )
        )

    async def route(self, context: ReplyContext) -> Routing:
        call = len(self.routed)
        self.routed.append(context)
        if self.route_after is not None:
            await self.route_after.wait()
        delay = (
            self.route_delays[min(call, len(self.route_delays) - 1)]
            if self.route_delays
            else self.route_delay
        )
        await asyncio.sleep(delay)
        outcome = self.route_outcomes[min(call, len(self.route_outcomes) - 1)]
        if outcome is not LlmCallOutcome.SUCCESS:
            return Routing(intents=(), outcome=outcome)
        return Routing(intents=self.intents[min(call, len(self.intents) - 1)], outcome=outcome)

    async def stream_chitchat(
        self, context: ReplyContext, *, answer_follows: bool = False
    ) -> AsyncGenerator[LlmStreamEvent]:
        call = len(self.chitchatted)
        self.chitchatted.append(context)
        self.chitchat_started.setdefault(call, asyncio.Event()).set()
        outcome = self.chitchat_outcomes[min(call, len(self.chitchat_outcomes) - 1)]
        chunks = (
            self.chitchat_chunks_per_call[min(call, len(self.chitchat_chunks_per_call) - 1)]
            if self.chitchat_chunks_per_call
            else self.chunks
        )
        first_delay = (
            self.chitchat_first_chunk_delays[min(call, len(self.chitchat_first_chunk_delays) - 1)]
            if self.chitchat_first_chunk_delays
            else self.chitchat_first_chunk_delay
        )
        gate = self.chitchat_after_per_call.get(call, self.chitchat_after)
        try:
            if gate is not None:
                await gate.wait()
            if first_delay > 0:
                await asyncio.sleep(first_delay)
            for index, chunk in enumerate(chunks):
                if index > 0 and self.chitchat_chunk_delay > 0:
                    await asyncio.sleep(self.chitchat_chunk_delay)
                yield TextChunk(chunk)
            output = "".join(chunks) if outcome is LlmCallOutcome.SUCCESS else None
            yield StreamEnd(
                LlmGatewayResult(
                    output=output,
                    friendly_error=None if output is not None else "failed",
                    outcome=outcome,
                )
            )
        finally:
            self.closed_streams += 1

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
        call = len(self.extracted)
        sport_call = sum(1 for _, sport in self.extracted if sport == sport_id)
        self.extracted.append((context, sport_id))
        self.extract_options.append((tuple(recent), tuple(answers), may_ask))
        self.extract_gyms.append(tuple(gyms))
        self.extract_started.setdefault(sport_id, asyncio.Event()).set()
        if sport_id in self.extract_waits:
            await self.extract_waits[sport_id].wait()
        if self.extract_delay > 0:
            await asyncio.sleep(self.extract_delay)
        outcome = self.extract_outcomes[min(call, len(self.extract_outcomes) - 1)]
        if sport_id in self.sport_outcomes:
            scripted = self.sport_outcomes[sport_id]
            outcome = scripted[min(sport_call, len(scripted) - 1)]
        output = self.sport_extractions.get(
            sport_id, self.extractions[min(call, len(self.extractions) - 1)]
        )
        # The real template can only draft then (ticket #164).
        assert not isinstance(output, ExtractionQuestion) or (may_ask and not answers)
        return Extraction(
            output=output if outcome is LlmCallOutcome.SUCCESS else None,
            outcome=outcome,
            template=TemplateRef(id=f"{sport_id}.extract", version=1),
        )

    def draft_ready(self) -> FixedReply:
        return FixedReply(text=DRAFT_READY_TEXT, template=DRAFT_READY_TEMPLATE)

    def draft_failed(self) -> FixedReply:
        return FixedReply(text=DRAFT_FAILED_TEXT, template=DRAFT_FAILED_TEMPLATE)

    def not_yet(self) -> FixedReply:
        return FixedReply(text=NOT_YET_TEXT, template=NOT_YET_TEMPLATE)

    def sport_question(self) -> FixedReply:
        return FixedReply(text=SPORT_QUESTION_TEXT, template=SPORT_QUESTION_TEMPLATE)

    def same_session_question(self) -> FixedReply:
        return FixedReply(text=SAME_SESSION_QUESTION_TEXT, template=SAME_SESSION_QUESTION_TEMPLATE)

    def reading_question(self) -> FixedReply:
        return FixedReply(text=READING_QUESTION_TEXT, template=READING_QUESTION_TEMPLATE)

    def exercise_question(self) -> FixedReply:
        return FixedReply(text=EXERCISE_QUESTION_TEXT, template=EXERCISE_QUESTION_TEMPLATE)

    def venue_question(self) -> FixedReply:
        return FixedReply(text=VENUE_QUESTION_TEXT, template=VENUE_QUESTION_TEMPLATE)

    def venue_proposal(self) -> FixedReply:
        return FixedReply(text=VENUE_PROPOSAL_TEXT, template=VENUE_PROPOSAL_TEMPLATE)

    def machine_question(self) -> FixedReply:
        return FixedReply(text=MACHINE_QUESTION_TEXT, template=MACHINE_QUESTION_TEMPLATE)

    def not_a_machine_question(self) -> FixedReply:
        return FixedReply(
            text=NOT_A_MACHINE_QUESTION_TEXT, template=NOT_A_MACHINE_QUESTION_TEMPLATE
        )

    def copy_session_question(self) -> FixedReply:
        return FixedReply(text=COPY_SESSION_QUESTION_TEXT, template=COPY_SESSION_QUESTION_TEMPLATE)

    def copy_session_not_found(self) -> FixedReply:
        return FixedReply(
            text=COPY_SESSION_NOT_FOUND_TEXT, template=COPY_SESSION_NOT_FOUND_TEMPLATE
        )

    def copy_session_gym_only(self) -> FixedReply:
        return FixedReply(text=COPY_SESSION_GYM_ONLY_TEXT, template=COPY_SESSION_GYM_ONLY_TEMPLATE)

    def open_card_clarify(self) -> FixedReply:
        return FixedReply(text=OPEN_CARD_CLARIFY_TEXT, template=OPEN_CARD_CLARIFY_TEMPLATE)

    def draft_filtered(self) -> FixedReply:
        return FixedReply(text=DRAFT_FILTERED_TEXT, template=DRAFT_FILTERED_TEMPLATE)


@dataclass
class ScriptedSafetyScreen:
    """Answers every message with `pain` (`None`: the screen failed) after `delay` seconds.
    Records each message it saw, sets `started` once screening begins, and counts the screens
    cancelled before answering."""

    pain: bool | None = False
    delay: float = 0.0
    screened: list[str] = field(default_factory=list)
    started: asyncio.Event = field(default_factory=asyncio.Event)
    cancelled: int = 0

    async def finds_pain(self, user_id: UUID, message: str) -> bool | None:
        self.screened.append(message)
        self.started.set()
        try:
            await asyncio.sleep(self.delay)
        except asyncio.CancelledError:
            self.cancelled += 1
            raise
        return self.pain


@dataclass
class ScriptedQuestionSport:
    """Answers every question with `sport`; `None`, the default, is no sport Jev is sure of.
    Records each message it saw."""

    sport: str | None = None
    about_plan: bool = False
    leaves_plan: bool = False
    asked: list[str] = field(default_factory=list)
    # Answers only once set, when given.
    answer_after: asyncio.Event | None = None

    async def read(self, user_id: UUID, message: str) -> QuestionRead:
        self.asked.append(message)
        if self.answer_after is not None:
            await self.answer_after.wait()
        return QuestionRead(
            sport=self.sport, about_plan=self.about_plan, leaves_plan=self.leaves_plan
        )


@dataclass
class ScriptedFastRouter:
    """Answers every message with `intents`; `None`, the default, leaves it to the LLM router.
    `plausible_sports` is what Jev read from the message, `None` when it could not tell, and
    `single_intent` the one request Jev is sure it holds. Records each context it was given."""

    intents: list[Intent] | None = None
    plausible_sports: tuple[str, ...] | None = None
    single_intent: IntentKind | None = None
    routed: list[ReplyContext] = field(default_factory=list)

    async def route(self, context: ReplyContext) -> FastRoute:
        self.routed.append(context)
        return FastRoute(
            intents=self.intents,
            plausible_sports=self.plausible_sports,
            single_intent=self.single_intent,
        )


def reply_services(
    chat: InMemoryChatRepository,
    *,
    drafts: InMemoryDraftRepository | None = None,
    clarifications: InMemoryClarificationRepository | None = None,
    sessions: InMemoryTrainingSessions | None = None,
    profile: InMemoryProfile | None = None,
    conversation: ScriptedConversation | None = None,
    fast_router: FastRouterPort | None = None,
    safety_screen: ScriptedSafetyScreen | None = None,
    question_sport: ScriptedQuestionSport | None = None,
    history_turns: int = 10,
    max_clarification_options: int = 5,
    recent_sessions: int = 10,
    feedback: FeedbackRecorder | None = None,
    settlers: Mapping[str, DraftSettlerPort] | None = None,
    band_orders: Mapping[str, BandOrderPort] | None = None,
    copiers: Mapping[str, PastSessionCopierPort] | None = None,
    pending_photos: PendingPhotoStore | None = None,
    machine_reader: MachineReaderPort | None = None,
    machine_resolver: MachineResolverPort | None = None,
    clock: ClockPort | None = None,
    gyms: MyGyms | None = None,
    venue_settlers: Mapping[str, VenueSettlerPort] | None = None,
) -> ReplyServices:
    drafts = drafts or InMemoryDraftRepository()
    clarifications = clarifications or InMemoryClarificationRepository()
    drafts.questions = clarifications
    drafts.chat = chat
    active_clock = clock or FixedClock()
    return ReplyServices(
        chat=chat,
        conversations=chat.conversations,
        drafts=drafts,
        clarifications=clarifications,
        sessions=sessions or InMemoryTrainingSessions(),
        sports=sports_with_rowing(),
        profile=profile or InMemoryProfile(),
        conversation=conversation or ScriptedConversation(),
        fast_router=fast_router or ScriptedFastRouter(),
        safety_screen=safety_screen or ScriptedSafetyScreen(),
        question_sport=question_sport or ScriptedQuestionSport(),
        clock=active_clock,
        history_turns=history_turns,
        merge_window=MERGE_WINDOW,
        max_clarification_options=max_clarification_options,
        recent_sessions=recent_sessions,
        feedback=feedback,
        settlers=settlers or {},
        band_orders=band_orders or {},
        copiers=copiers or {},
        pending_photos=pending_photos or PendingPhotoStore(clock=active_clock),
        machine_reader=machine_reader,
        machine_resolver=machine_resolver,
        gyms=gyms,
        venue_settlers=venue_settlers or {},
    )


def include_chat(
    app: FastAPI,
    templates: Jinja2Templates,
    chat: InMemoryChatRepository | None = None,
    *,
    conversation: ScriptedConversation | None = None,
    profile: InMemoryProfile | None = None,
    drafts: InMemoryDraftRepository | None = None,
    clarifications: InMemoryClarificationRepository | None = None,
    fast_router: ScriptedFastRouter | None = None,
    sessions: InMemoryTrainingSessions | None = None,
    feedback: FeedbackRecorder | None = None,
    settlers: Mapping[str, DraftSettlerPort] | None = None,
    question_sport: ScriptedQuestionSport | None = None,
    band_orders: Mapping[str, BandOrderPort] | None = None,
    card_media: ExerciseCardMedia | None = None,
    card_howtos: CardHowtos | None = None,
    card_pictures: CardPictures | None = None,
    card_picture_flag: CardPictureFlag | None = None,
    machine_photos: MachinePhotos | None = None,
    pending_photos: PendingPhotoStore | None = None,
    machine_reader: MachineReaderPort | None = None,
    machine_resolver: MachineResolverPort | None = None,
    gyms: MyGyms | None = None,
    venue_settlers: Mapping[str, VenueSettlerPort] | None = None,
    clock: ClockPort | None = None,
) -> InMemoryChatRepository:
    """Mounts the chat router on an in-memory repository and a scripted conversation, and
    returns the repository. Without `card_media` the exercise card is text only (#558),
    without `card_howtos` it shows no short how-to (#592), without `card_pictures` it draws no
    missing picture (#643), and without `card_picture_flag` a drawn picture has no "Looks
    wrong" (#644), without `machine_photos` the photo route is not found (#678), and without
    `gyms` a climbing card has no venue bar (#970)."""
    repository = chat or InMemoryChatRepository()
    services = reply_services(
        repository,
        drafts=drafts,
        clarifications=clarifications,
        sessions=sessions,
        profile=profile,
        conversation=conversation,
        fast_router=fast_router,
        feedback=feedback,
        settlers=settlers,
        question_sport=question_sport,
        band_orders=band_orders,
        pending_photos=pending_photos,
        machine_reader=machine_reader,
        machine_resolver=machine_resolver,
        gyms=gyms,
        venue_settlers=venue_settlers,
        clock=clock,
    )
    app.include_router(
        build_chat_router(
            templates,
            chat=repository,
            replies=services,
            sports=sports_with_rowing(),
            retention_days=14,
            card_media=card_media,
            card_howtos=card_howtos,
            card_pictures=card_pictures,
            card_picture_flag=card_picture_flag,
            machine_photos=machine_photos,
            gyms=gyms,
        )
    )
    return repository


def sign_in_as(app: FastAPI, user: User | None = None) -> User:
    """Stands in for the active-user gate in a test app that doesn't wire it: every request
    carries `user` as `request.state.user`."""
    signed_in = user or User(
        id=uuid4(),
        sub="chat-test-sub",
        email="athlete@example.com",
        name="Ada Lovelace",
        locale="en",
        status=UserStatus.ACTIVE,
        created_at=FROZEN_NOW,
    )

    @app.middleware("http")
    async def _inject_user(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        request.state.user = signed_in
        return await call_next(request)

    return signed_in


async def pending_draft(
    drafts: InMemoryDraftRepository, user_id: UUID, *, status: DraftStatus = "pending"
) -> StoredDraft:
    """A test's shortcut: the athlete's climbing draft of `THREE_6A_TWO_6B`, in a conversation
    and from a log of its own, with `status`."""
    stored = await drafts.add(
        user_id,
        uuid4(),
        uuid4(),
        "climbing",
        SessionDraft(
            occurred_on=THREE_6A_TWO_6B.occurred_on,
            date_source=THREE_6A_TWO_6B.date_source,
            timezone="Europe/Warsaw",
            payload=THREE_6A_TWO_6B.to_payload().model_dump(mode="json"),
        ),
        payload_version=1,
        created_at=FROZEN_NOW,
    )
    if status != "pending":
        drafts.set_status(stored.id, status)
    return next(draft for draft in drafts.all_of(user_id) if draft.id == stored.id)


class FailingDraftSettler:
    """A `DraftSettlerPort` whose `settle` raises `RuntimeError` (issue #819)."""

    async def settle(
        self, user_id: UUID, draft: SessionDraft, *, pick: bool = True
    ) -> SessionDraft:
        raise RuntimeError("settler boom")

    def overridden_picks(
        self, before: Mapping[str, JsonValue], after: Mapping[str, JsonValue]
    ) -> Sequence[DecisionRef]:
        raise NotImplementedError

    async def next_question(
        self, user_id: UUID, draft: SessionDraft, *, settled: Collection[str] = ()
    ) -> Clarification | None:
        raise NotImplementedError

    def answered(self, draft: SessionDraft, subject: str, option_id: str) -> SessionDraft:
        raise NotImplementedError

    def typed(self, draft: SessionDraft, subject: str, name: str) -> SessionDraft:
        raise NotImplementedError

    async def labels(
        self, user_id: UUID, payload: Mapping[str, JsonValue], *, answered: Collection[str] = ()
    ) -> Mapping[str, ExerciseLabel]:
        raise NotImplementedError

    def mentions(self, payload: Mapping[str, JsonValue], subject: str) -> bool:
        raise NotImplementedError

    def names(self, payload: Mapping[str, JsonValue]) -> frozenset[str]:
        raise NotImplementedError
