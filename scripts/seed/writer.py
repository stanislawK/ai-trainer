"""Saves one run's data as the app would: through its own repositories, and each workout by the
chat's path of message, reply, draft and confirm, with no model call (ADR-0013, #881)."""

from collections.abc import Callable
from datetime import timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.chat_repository import SqlAlchemyChatRepository
from ai_trainer.adapters.conversation_repository import SqlAlchemyConversationRepository
from ai_trainer.adapters.onboarding_repository import SqlAlchemyOnboardingRepository
from ai_trainer.adapters.session_draft_repository import SqlAlchemySessionDraftRepository
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.application.ports.clock import ClockPort
from ai_trainer.application.ports.drafts import ReplyLine
from ai_trainer.domain.athlete_profile import AthleteProfile
from ai_trainer.domain.chat import ChatRole
from ai_trainer.domain.sports.registry import default_sport_registry
from ai_trainer.domain.users import NewUser, User
from ai_trainer.main import build_activity_stores
from scripts.seed.guard import SeedError
from scripts.seed.scenario import Account, SeedData, SeedSession

# After the log, never at the same instant: on a tie the chat can read the log as unanswered.
_REPLY_AFTER = timedelta(seconds=1)
_CONFIRM_AFTER = timedelta(minutes=1)


async def _rebuild_user(users: SqlAlchemyUsersRepository, account: Account) -> User:
    old = await users.get_by_sub(account.sub)
    if old is not None:
        if not (old.sub.startswith("seed-") and old.email.endswith("@example.com")):
            raise SeedError("The account to rebuild is not a seed user. Nothing was changed.")
        await users.delete(old.id)
    return await users.create(
        NewUser(sub=account.sub, email=account.email, name=None, locale="en", status=account.status)
    )


class _SessionWriter:
    def __init__(
        self, factory: Callable[[], AsyncSession], clock: ClockPort, retention_days: int
    ) -> None:
        self._sports = default_sport_registry()
        self._chat = SqlAlchemyChatRepository(factory)
        self._conversations = SqlAlchemyConversationRepository(
            factory, clock=clock, retention_days=retention_days
        )
        self._drafts = SqlAlchemySessionDraftRepository(
            factory, self._sports, stores=build_activity_stores(self._sports, clock=clock)
        )

    async def save(self, user: User, session: SeedSession) -> None:
        extraction = self._sports.get(session.sport_id).extraction
        assert extraction is not None  # a sport without one has no sessions to seed
        logged, replied = session.logged_at, session.logged_at + _REPLY_AFTER
        conversation = await self._conversations.create(user.id, None, logged)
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
            template_id=extraction.template_id,
            template_version=extraction.version,
        )
        await self._conversations.touch(user.id, conversation.id, replied)
        await self._drafts.confirm(user.id, draft.id, confirmed_at=logged + _CONFIRM_AFTER)


async def write(
    factory: Callable[[], AsyncSession],
    clock: ClockPort,
    account: Account,
    data: SeedData,
    *,
    retention_days: int,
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
    sessions = _SessionWriter(factory, clock, retention_days)
    for session in data.sessions:
        await sessions.save(user, session)
    return user
