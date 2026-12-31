"""Saves one run's data as the app would: through its own repositories, and each workout by the
chat's path of message, reply, draft and confirm, with no model call (ADR-0013, #881)."""

from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta
from pathlib import Path
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.chat_repository import SqlAlchemyChatRepository
from ai_trainer.adapters.clarification_repository import SqlAlchemyClarificationRepository
from ai_trainer.adapters.conversation_repository import SqlAlchemyConversationRepository
from ai_trainer.adapters.exercise_repository import SqlAlchemyExerciseRepository
from ai_trainer.adapters.onboarding_repository import SqlAlchemyOnboardingRepository
from ai_trainer.adapters.plans_repository import SqlAlchemyPlansRepository
from ai_trainer.adapters.session_draft_repository import SqlAlchemySessionDraftRepository
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.adapters.venue_directory_repository import SqlAlchemyVenueDirectoryRepository
from ai_trainer.adapters.venue_repository import SqlAlchemyVenueRepository
from ai_trainer.application.ports.clock import ClockPort
from ai_trainer.application.ports.drafts import ReplyLine
from ai_trainer.application.reply.venue_proposal import arrival_question
from ai_trainer.domain import clarification
from ai_trainer.domain.athlete_profile import AthleteProfile
from ai_trainer.domain.chat import ChatRole, conversation_title
from ai_trainer.domain.clarification import ChoiceOption, Clarification
from ai_trainer.domain.conversation import LOG_KIND
from ai_trainer.domain.plans import NewPlanDraft
from ai_trainer.domain.sports.gym.names import GYM_SPORT_ID
from ai_trainer.domain.sports.registry import default_sport_registry
from ai_trainer.domain.training import StoredDraft
from ai_trainer.domain.users import NewUser, User
from ai_trainer.domain.venue_directory import DirectoryVenue
from ai_trainer.llm import conversation as llm_conversation
from ai_trainer.llm.fixed_replies import fixed_reply
from ai_trainer.main import build_activity_stores
from scripts.seed.guard import SeedError
from scripts.seed.scenario import (
    Account,
    SeedArrival,
    SeedChat,
    SeedData,
    SeedDraft,
    SeedExercise,
    SeedSession,
)

# After the log, never at the same instant: on a tie the chat can read the log as unanswered.
_REPLY_AFTER = timedelta(seconds=1)
_CONFIRM_AFTER = timedelta(minutes=1)
_PROMPTS = Path(llm_conversation.__file__).parent / "prompts"


async def _rebuild_user(users: SqlAlchemyUsersRepository, account: Account) -> User:
    old = await users.get_by_sub(account.sub)
    if old is not None:
        if not (old.sub.startswith("seed-") and old.email.endswith("@example.com")):
            raise SeedError("The account to rebuild is not a seed user. Nothing was changed.")
        await users.delete(old.id)
    return await users.create(
        NewUser(sub=account.sub, email=account.email, name=None, locale="en", status=account.status)
    )


async def _save_aliases(
    exercises: SqlAlchemyExerciseRepository, user: User, aliases: Mapping[str, SeedExercise]
) -> None:
    """Each exercise once, known by its own name too, as a confirm of a kept name leaves it."""
    for exercise in dict.fromkeys(aliases.values()):
        custom = await exercises.create_custom(
            user.id,
            sport_id=GYM_SPORT_ID,
            name=exercise.name,
            default_measure=exercise.measure,
        )
        typed = [name for name, meant in aliases.items() if meant == exercise]
        for name in (exercise.name, *typed):
            await exercises.add_user_alias(user.id, custom.id, name)


class _SessionWriter:
    def __init__(
        self,
        factory: Callable[[], AsyncSession],
        clock: ClockPort,
        retention_days: int,
        *,
        gym_ids: Mapping[str, UUID] | None = None,
        directory: Sequence[DirectoryVenue] = (),
        max_options: int = 5,
    ) -> None:
        self._sports = default_sport_registry()
        self._chat = SqlAlchemyChatRepository(factory)
        self._conversations = SqlAlchemyConversationRepository(
            factory, clock=clock, retention_days=retention_days
        )
        self._clarifications = SqlAlchemyClarificationRepository(factory)
        self._drafts = SqlAlchemySessionDraftRepository(
            factory, self._sports, stores=build_activity_stores(self._sports, clock=clock)
        )
        self._gyms = SqlAlchemyVenueRepository(factory)
        self._gym_ids = gym_ids or {}
        self._directory = directory
        self._max_options = max_options

    async def save(self, user: User, session: SeedSession) -> StoredDraft:
        """One workout, logged and confirmed."""
        draft = await self._log(user, session)
        return await self._drafts.confirm(
            user.id, draft.id, confirmed_at=session.logged_at + _CONFIRM_AFTER
        )

    async def save_pending(self, user: User, pending: SeedDraft) -> None:
        """A log left as a draft, after the session its card asks about, when it has one."""
        asks = None
        if pending.asks_about is not None:
            earlier = await self.save(user, pending.asks_about)
            assert earlier.session_id is not None  # just confirmed
            asks = self._same_session_question(
                earlier.session_id, pending.asks_about.logged_at, pending.session.draft.timezone
            )
        elif pending.asks_gym:
            asks = self._venue_question(pending.asks_gym)
        elif pending.asks_exercise is not None:
            asks = self._exercise_question(pending.asks_exercise)
        await self._log(user, pending.session, asks=asks)

    async def save_chat(self, user: User, chat: SeedChat) -> None:
        openers = [(turn.question, turn.asked_at) for turn in chat.turns]
        if chat.arrives is not None:
            openers.append((chat.arrives.text, chat.arrives.sent_at))
        opener, opened_at = openers[0]
        conversation = await self._conversations.create(
            user.id, conversation_title(opener), opened_at
        )
        for turn in chat.turns:
            replied = turn.asked_at + _REPLY_AFTER
            for role, text, when in (
                (ChatRole.USER, turn.question, turn.asked_at),
                (ChatRole.ASSISTANT, turn.answer, replied),
            ):
                await self._chat.add(user.id, conversation.id, role, text, when)
            await self._conversations.touch(user.id, conversation.id, replied)
        if chat.arrives is not None:
            await self._propose_gym(user, conversation.id, chat.arrives)

    async def _propose_gym(self, user: User, conversation_id: UUID, arrival: SeedArrival) -> None:
        """The question `application/reply/venue_proposal.py` asks, in the app's own words."""
        fixed = fixed_reply(
            llm_conversation.build_prompt_registry(_PROMPTS, self._sports),
            llm_conversation.VENUE_PROPOSAL_REPLY_ID,
        )
        replied = arrival.sent_at + _REPLY_AFTER
        sent = await self._chat.add(
            user.id, conversation_id, ChatRole.USER, arrival.text, arrival.sent_at
        )
        await self._chat.add(
            user.id,
            conversation_id,
            ChatRole.ASSISTANT,
            fixed.text,
            replied,
            template_id=fixed.template.id,
            template_version=fixed.template.version,
        )
        await self._clarifications.add(
            user.id,
            conversation_id,
            sent.id,
            clarification.VENUE_PROPOSAL_PURPOSE,
            arrival_question(
                fixed.text,
                arrival.sport_id,
                arrival.read,
                await self._gyms.list(user.id),
                self._directory,
                max_options=self._max_options,
            ),
            created_at=replied,
        )
        await self._conversations.touch(user.id, conversation_id, replied)

    def _same_session_question(
        self, session_id: UUID, first_logged_at: datetime, timezone: str
    ) -> Clarification:
        """The question `application/reply/settle.py` asks, in the app's own words."""
        text = llm_conversation.build_prompt_registry(_PROMPTS, self._sports).load_fixed_reply(
            llm_conversation.SAME_SESSION_QUESTION_REPLY_ID, 1
        )
        started = first_logged_at.astimezone(ZoneInfo(timezone))
        return Clarification(
            question=text,
            options=(
                ChoiceOption(
                    id=str(session_id),
                    copy_key=clarification.SAME_SESSION_ADD_COPY_KEY,
                    params={"time": f"{started:%H:%M}"},
                ),
                ChoiceOption(
                    id=clarification.NEW_SESSION_OPTION,
                    copy_key=clarification.SAME_SESSION_NEW_COPY_KEY,
                ),
            ),
            allow_free_text=False,
            pending=LOG_KIND,
        )

    def _venue_question(self, gyms: Sequence[str]) -> Clarification:
        """The question `application/reply/settle.py` asks, in the app's own words."""
        text = llm_conversation.build_prompt_registry(_PROMPTS, self._sports).load_fixed_reply(
            llm_conversation.VENUE_QUESTION_REPLY_ID, 1
        )
        return Clarification(
            question=text,
            options=(
                *(
                    ChoiceOption(
                        id=str(self._gym_ids[name]), copy_key=clarification.VENUE_GYM_COPY_KEY
                    )
                    for name in gyms
                ),
                ChoiceOption(
                    id=clarification.OUTDOORS_OPTION,
                    copy_key=clarification.VENUE_OUTDOORS_COPY_KEY,
                ),
                ChoiceOption(
                    id=clarification.ANOTHER_GYM_OPTION,
                    copy_key=clarification.VENUE_ANOTHER_GYM_COPY_KEY,
                ),
            ),
            pending=LOG_KIND,
            on_card=clarification.VENUE_PURPOSE,
        )

    def _exercise_question(self, name: str) -> Clarification:
        """The question `application/exercise_resolution.py` asks of a name that is like none it
        knows, in the app's own words."""
        fixed = fixed_reply(
            llm_conversation.build_prompt_registry(_PROMPTS, self._sports),
            llm_conversation.EXERCISE_QUESTION_REPLY_ID,
        )
        return Clarification(
            question=fixed.text,
            options=(
                ChoiceOption(
                    id=clarification.KEEP_NAME_OPTION,
                    copy_key="gym_exercise_keep",
                    params={"name": name},
                ),
            ),
            pending=LOG_KIND,
            subject=name,
        )

    async def _log(
        self, user: User, session: SeedSession, *, asks: Clarification | None = None
    ) -> StoredDraft:
        """The message, the reply and the pending draft, as the chat saves them."""
        extraction = self._sports.get(session.sport_id).extraction
        assert extraction is not None  # a sport without one has no sessions to seed
        logged, replied = session.logged_at, session.logged_at + _REPLY_AFTER
        conversation = await self._conversations.create(
            user.id, conversation_title(session.text), logged
        )
        log = await self._chat.add(user.id, conversation.id, ChatRole.USER, session.text, logged)
        draft, _ = await self._drafts.add_with_reply(
            user.id,
            conversation.id,
            log.id,
            session.sport_id,
            session.draft,
            payload_version=extraction.payload_version,
            created_at=replied,
            reply=ReplyLine(
                text="Here's the session.",
                created_at=replied,
                sports=(session.sport_id,),
                template_id=extraction.template_id,
                template_version=extraction.version,
            ),
            asks=asks,
            template_id=extraction.template_id,
            template_version=extraction.version,
            athlete_venue_id=None if session.gym is None else self._gym_ids.get(session.gym),
        )
        await self._conversations.touch(user.id, conversation.id, replied)
        return draft


async def write(
    factory: Callable[[], AsyncSession],
    clock: ClockPort,
    account: Account,
    data: SeedData,
    *,
    retention_days: int,
    max_options: int = 5,
) -> User:
    """Deletes and recreates the account's user, then saves `data` for it. The repositories
    commit one by one, so a run that fails halfway leaves a partial user the next one rebuilds."""
    users = SqlAlchemyUsersRepository(factory)
    user = await _rebuild_user(users, account)
    if account.onboarded:
        await SqlAlchemyOnboardingRepository(factory).confirm(
            user.id,
            profile=data.profile or AthleteProfile(),
            sport_ids=list(data.sport_profiles),
            sport_profiles=data.sport_profiles,
            goals=data.goals,
            timezone=account.timezone,
            when=clock.now(),
        )
    await _save_aliases(SqlAlchemyExerciseRepository(factory), user, data.aliases)
    gyms = SqlAlchemyVenueRepository(factory)
    gym_ids: dict[str, UUID] = {}
    for gym in data.gyms:
        saved_gym = await gyms.add(user.id, gym, when=clock.now())
        gym_ids[saved_gym.name] = saved_gym.id
    # Only a run that seeds the directory reads it, so the others don't depend on what is there.
    directory = await SqlAlchemyVenueDirectoryRepository(factory).list_all() if data.venues else ()
    sessions = _SessionWriter(
        factory,
        clock,
        retention_days,
        gym_ids=gym_ids,
        directory=directory,
        max_options=max_options,
    )
    for session in data.sessions:
        await sessions.save(user, session)
    for pending in data.drafts:
        await sessions.save_pending(user, pending)
    for chat in data.chats:
        await sessions.save_chat(user, chat)
    plans = SqlAlchemyPlansRepository(factory)
    for plan in data.plans:
        proposed = NewPlanDraft(sport_id=plan.sport_id, kind="create", proposal=plan.proposal)
        draft = await plans.save_draft(user.id, proposed, when=clock.now())
        await plans.confirm_draft(user.id, draft.id, when=clock.now())
    return user
