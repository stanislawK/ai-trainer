"""The gym on a climbing draft and its session, on PostgreSQL (ADR-0027, ADR-0014's 2026-12-26
table, PRD 0015 B29, #970): the picked gym is saved on confirm, only the athlete's own gym is
taken, removing one clears the link and nothing else, and a log at another gym never joins the
earlier session."""

import asyncio
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ai_trainer.adapters.chat_repository import SqlAlchemyChatRepository
from ai_trainer.adapters.clarification_repository import SqlAlchemyClarificationRepository
from ai_trainer.adapters.conversation_repository import SqlAlchemyConversationRepository
from ai_trainer.adapters.db import build_engine
from ai_trainer.adapters.orm import TrainingSessionOrm
from ai_trainer.adapters.session_draft_repository import SqlAlchemySessionDraftRepository
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.adapters.venue_repository import SqlAlchemyVenueRepository
from ai_trainer.domain.chat import ChatRole
from ai_trainer.domain.clarification import (
    SAME_SESSION_ADD_COPY_KEY,
    ChoiceOption,
    Clarification,
)
from ai_trainer.domain.conversation import LOG_KIND
from ai_trainer.domain.training import (
    DraftConfirmedError,
    DraftDiscardedError,
    DraftNotFoundError,
    SessionDraft,
    StoredDraft,
)
from ai_trainer.domain.users import NewUser, UserStatus
from ai_trainer.domain.venues import VenueDetails, VenueNotFoundError
from ai_trainer.settings import Settings
from tests.activity_support import STORES
from tests.chat_support import THREE_6A_TWO_6B, FixedClock

type Factory = Callable[[], AsyncSession]

_START = datetime(2026, 10, 2, 9, 0, tzinfo=UTC)
_DRAFT = SessionDraft(
    occurred_on=date(2026, 10, 2),
    date_source="assumed_today",
    timezone="Europe/Warsaw",
    payload=THREE_6A_TWO_6B.to_payload().model_dump(mode="json"),
)


class _Climber:
    """An athlete with one conversation and one log in it, which every draft here comes from."""

    def __init__(self, factory: Factory, user_id: UUID, conversation_id: UUID, message_id: UUID):
        self.factory = factory
        self.user_id = user_id
        self.conversation_id = conversation_id
        self.message_id = message_id
        self.drafts = SqlAlchemySessionDraftRepository(factory, stores=STORES)
        self.venues = SqlAlchemyVenueRepository(factory)

    @classmethod
    async def create(cls, factory: Factory, sub: str) -> _Climber:
        user = await SqlAlchemyUsersRepository(factory).create(
            NewUser(
                sub=sub,
                email=f"{sub}@example.com",
                name=None,
                locale="en",
                status=UserStatus.ACTIVE,
            )
        )
        conversation = await SqlAlchemyConversationRepository(
            factory, clock=FixedClock(), retention_days=14
        ).create(user.id, "Climbed", _START)
        message = await SqlAlchemyChatRepository(factory).add(
            user.id, conversation.id, ChatRole.USER, "3 6A and 2 6B", _START
        )
        return cls(factory, user.id, conversation.id, message.id)

    async def gym(self, name: str) -> UUID:
        return (await self.venues.add(self.user_id, VenueDetails(name=name), when=_START)).id

    async def draft(
        self,
        extends: UUID | None = None,
        asks: Clarification | None = None,
        draft: SessionDraft = _DRAFT,
    ) -> StoredDraft:
        return await self.drafts.add(
            self.user_id,
            self.conversation_id,
            self.message_id,
            "climbing",
            draft,
            payload_version=1,
            created_at=_START,
            extends_session_id=extends,
            asks=asks,
        )

    async def pick(self, draft: StoredDraft, gym: UUID | None) -> StoredDraft:
        """The athlete's pick on the card; `None` is Outdoors."""
        return await self.drafts.set_gym(self.user_id, draft.id, gym, outdoors=gym is None)

    async def confirm(self, draft: StoredDraft) -> tuple[StoredDraft, UUID]:
        done = await self.drafts.confirm(self.user_id, draft.id, confirmed_at=_START)
        assert done.session_id is not None
        return done, done.session_id

    async def session(self, gym: UUID | None = None) -> UUID:
        """A saved session, at `gym` when given."""
        draft = await self.draft()
        if gym is not None:
            await self.pick(draft, gym)
        return (await self.confirm(draft))[1]

    async def stored(self, draft: StoredDraft) -> StoredDraft:
        return await self.drafts.get(self.user_id, draft.id)

    async def session_gym(self, session_id: UUID) -> UUID | None:
        async with self.factory() as db:
            row = await db.execute(
                select(TrainingSessionOrm.athlete_venue_id).where(
                    TrainingSessionOrm.id == session_id, TrainingSessionOrm.user_id == self.user_id
                )
            )
            return row.scalar_one()


async def test_confirm_saves_the_picked_gym(db_session_factory: Factory) -> None:
    ada = await _Climber.create(db_session_factory, "gym-confirm")
    murall = await ada.gym("Murall")
    draft = await ada.draft()
    assert draft.athlete_venue_id is None

    picked = await ada.pick(draft, murall)
    confirmed, session_id = await ada.confirm(draft)

    assert (picked.athlete_venue_id, picked.draft.outdoors) == (murall, False)
    assert confirmed.athlete_venue_id == murall
    assert await ada.session_gym(session_id) == murall


async def test_outdoors_is_kept_on_the_draft_and_saved_as_no_gym(
    db_session_factory: Factory,
) -> None:
    ada = await _Climber.create(db_session_factory, "gym-outdoors")
    draft = await ada.draft()
    await ada.pick(draft, await ada.gym("Murall"))

    picked = await ada.pick(draft, None)
    _, session_id = await ada.confirm(draft)

    assert (picked.athlete_venue_id, picked.draft.outdoors) == (None, True)
    assert await ada.session_gym(session_id) is None


async def test_foreign_or_removed_gym_is_refused_and_changes_nothing(
    db_session_factory: Factory,
) -> None:
    ada = await _Climber.create(db_session_factory, "gym-ada")
    ben = await _Climber.create(db_session_factory, "gym-ben")
    murall, bens, removed = await ada.gym("Murall"), await ben.gym("Makak"), await ada.gym("Volta")
    await ada.venues.remove(ada.user_id, removed)
    draft = await ada.draft(extends=await ada.session())
    before = await ada.pick(draft, murall)

    for gym in (bens, removed, uuid4()):
        with pytest.raises(VenueNotFoundError):
            await ada.pick(draft, gym)
    with pytest.raises(DraftNotFoundError):
        await ben.pick(draft, bens)

    assert await ada.stored(draft) == before
    assert before.extends is not None


async def test_a_resolved_draft_takes_no_gym(db_session_factory: Factory) -> None:
    ada = await _Climber.create(db_session_factory, "gym-resolved")
    murall = await ada.gym("Murall")
    saved, thrown = await ada.draft(), await ada.draft()
    await ada.confirm(saved)
    await ada.drafts.discard(ada.user_id, thrown.id, discarded_at=_START)

    with pytest.raises(DraftConfirmedError):
        await ada.pick(saved, murall)
    with pytest.raises(DraftDiscardedError):
        await ada.pick(thrown, murall)


async def test_removed_gym_clears_sessions_and_drafts_and_the_draft_confirms(
    db_session_factory: Factory,
) -> None:
    ada = await _Climber.create(db_session_factory, "gym-removed")
    murall = await ada.gym("Murall")
    session_id = await ada.session(murall)
    draft = await ada.draft()
    await ada.pick(draft, murall)

    await ada.venues.remove(ada.user_id, murall)

    assert await ada.session_gym(session_id) is None
    assert (await ada.stored(draft)).athlete_venue_id is None
    _, second = await ada.confirm(draft)
    assert await ada.session_gym(second) is None


async def test_change_sport_clears_the_gym_and_outdoors(db_session_factory: Factory) -> None:
    ada = await _Climber.create(db_session_factory, "gym-sport")
    at_gym, outside = await ada.draft(), await ada.draft()
    assert (await ada.pick(at_gym, await ada.gym("Murall"))).athlete_venue_id is not None
    assert (await ada.pick(outside, None)).draft.outdoors

    for draft in (at_gym, outside):
        changed = await ada.drafts.change_sport(
            ada.user_id, draft.id, "gym", _DRAFT, payload_version=1, extends_session_id=None
        )
        assert (changed.athlete_venue_id, changed.draft.outdoors) == (None, False)


async def _extend(climber: _Climber, draft: StoredDraft, session_id: UUID) -> None:
    """A join left on the row, as a pick made before the session got its gym leaves it."""
    async with climber.factory() as db:
        await db.execute(
            text("UPDATE session_drafts SET extends_session_id = :session WHERE id = :id"),
            {"session": session_id, "id": draft.id},
        )
        await db.commit()


@pytest.mark.parametrize("outdoors", [False, True], ids=["another-gym", "outdoors"])
async def test_addition_at_another_gym_or_outdoors_is_its_own_session(
    db_session_factory: Factory, outdoors: bool
) -> None:
    ada = await _Climber.create(db_session_factory, f"gym-own-{outdoors}")
    murall, makak = await ada.gym("Murall"), await ada.gym("Makak")
    morning = await ada.session(murall)
    draft = await ada.draft()
    await ada.pick(draft, None if outdoors else makak)
    await _extend(ada, draft, morning)

    confirmed, session_id = await ada.confirm(draft)

    assert session_id != morning
    assert confirmed.extends is None
    assert await ada.session_gym(session_id) == (None if outdoors else makak)
    assert await ada.session_gym(morning) == murall


async def test_gym_change_clears_the_join(db_session_factory: Factory) -> None:
    ada = await _Climber.create(db_session_factory, "gym-join")
    murall, makak = await ada.gym("Murall"), await ada.gym("Makak")
    draft = await ada.draft(extends=await ada.session(murall))

    same = await ada.pick(draft, murall)
    other = await ada.pick(draft, makak)

    assert same.extends is not None
    assert other.extends is None


async def test_outdoors_clears_the_join_even_when_the_session_has_no_gym(
    db_session_factory: Factory,
) -> None:
    ada = await _Climber.create(db_session_factory, "gym-join-out")
    draft = await ada.draft(extends=await ada.session())
    assert draft.extends is not None

    assert (await ada.pick(draft, None)).extends is None


async def test_session_without_a_gym_takes_the_drafts(db_session_factory: Factory) -> None:
    ada = await _Climber.create(db_session_factory, "gym-take")
    murall = await ada.gym("Murall")
    session_id = await ada.session()
    draft = await ada.draft(extends=session_id)

    picked = await ada.pick(draft, murall)
    _, joined = await ada.confirm(draft)

    assert picked.extends is not None
    assert joined == session_id
    assert await ada.session_gym(session_id) == murall
    # It stays after that log's undo, as the other envelope fields do (ADR-0014).
    await ada.drafts.undo(ada.user_id, draft.id, undone_at=_START + timedelta(minutes=1))
    assert await ada.session_gym(session_id) == murall


async def test_a_drafts_span_carries_the_gym_its_session_took_since(
    db_session_factory: Factory,
) -> None:
    ada = await _Climber.create(db_session_factory, "gym-span")
    murall, avatar = await ada.gym("Murall"), await ada.gym("Avatar")
    session_id = await ada.session()
    first, second = (
        await ada.draft(extends=session_id),
        await ada.draft(extends=session_id),
    )
    await ada.pick(first, murall)
    await ada.pick(second, avatar)
    await ada.confirm(first)

    stale = await ada.drafts.get(ada.user_id, second.id)

    assert stale.extends is not None
    assert stale.extends.athlete_venue_id == murall


async def test_draft_without_a_gym_takes_the_joined_sessions(db_session_factory: Factory) -> None:
    ada = await _Climber.create(db_session_factory, "gym-inherit")
    murall = await ada.gym("Murall")
    session_id = await ada.session(murall)

    confirmed, joined = await ada.confirm(await ada.draft(extends=session_id))

    assert joined == session_id
    assert confirmed.athlete_venue_id == murall


@pytest.mark.parametrize("fits", [True, False], ids=["same-gym", "another-gym"])
async def test_the_same_session_answer_joins_only_at_a_gym_that_fits(
    db_session_factory: Factory, fits: bool
) -> None:
    ada = await _Climber.create(db_session_factory, f"gym-same-{fits}")
    murall, makak = await ada.gym("Murall"), await ada.gym("Makak")
    # Start without a gym in the mismatch case so `pick` doesn't already abandon the question
    # (#973), then move the session to Murall before the answer arrives.
    session_id = await ada.session(murall if fits else None)
    asks = Clarification(
        question="Was this part of your earlier session?",
        options=(ChoiceOption(id=str(session_id), copy_key=SAME_SESSION_ADD_COPY_KEY),),
        allow_free_text=True,
        pending=LOG_KIND,
    )
    draft = await ada.draft(asks=asks)
    await ada.pick(draft, murall if fits else makak)
    if not fits:
        async with db_session_factory() as db:
            await db.execute(
                text("UPDATE training_sessions SET athlete_venue_id = :gym WHERE id = :id"),
                {"gym": murall, "id": session_id},
            )
            await db.commit()
    clarifications = SqlAlchemyClarificationRepository(db_session_factory)
    [question] = await clarifications.list_shown(ada.user_id, ada.conversation_id)

    settled = await ada.drafts.settle_session(
        ada.user_id,
        draft.id,
        question.id,
        str(session_id),
        extends_session_id=session_id,
        answered_at=_START,
    )

    assert (settled.extends is not None) == fits


@pytest.mark.parametrize("taken", ["Murall", "bloc"], ids=["another-gym", "same-name"])
async def test_the_same_session_answer_never_takes_a_new_gym_to_another_gyms_session(
    db_session_factory: Factory, taken: str
) -> None:
    """The offered session got its gym after the question was asked (#976, AC 3)."""
    ada = await _Climber.create(db_session_factory, f"gym-new-{taken}")
    session_id = await ada.session(None)
    asks = Clarification(
        question="Was this part of your earlier session?",
        options=(ChoiceOption(id=str(session_id), copy_key=SAME_SESSION_ADD_COPY_KEY),),
        allow_free_text=True,
        pending=LOG_KIND,
    )
    draft = await ada.draft(asks=asks, draft=_DRAFT.model_copy(update={"new_gym_name": "Bloc"}))
    gym = await ada.gym(taken)
    async with db_session_factory() as db:
        await db.execute(
            text("UPDATE training_sessions SET athlete_venue_id = :gym WHERE id = :id"),
            {"gym": gym, "id": session_id},
        )
        await db.commit()
    clarifications = SqlAlchemyClarificationRepository(db_session_factory)
    [question] = await clarifications.list_shown(ada.user_id, ada.conversation_id)

    settled = await ada.drafts.settle_session(
        ada.user_id,
        draft.id,
        question.id,
        str(session_id),
        extends_session_id=session_id,
        answered_at=_START,
    )

    assert (settled.extends is not None) == (taken == "bloc")
    assert (settled.athlete_venue_id, settled.draft.new_gym_name) == (None, "Bloc")
    confirmed, joined = await ada.confirm(settled)
    assert (joined == session_id) == (taken == "bloc")
    assert (confirmed.athlete_venue_id == gym) == (taken == "bloc")


class _PausingSession(AsyncSession):
    """Stops after its first query, a lock on the draft row, until the test lets it go on."""

    locked: asyncio.Event
    resume: asyncio.Event

    async def scalar(self, *args: Any, **kwargs: Any) -> Any:
        result = await super().scalar(*args, **kwargs)
        if not self.locked.is_set():
            self.locked.set()
            await self.resume.wait()
        return result


async def test_removing_a_gym_during_a_confirm_does_not_deadlock() -> None:
    """On real connections, cleaned up by deleting the user: the confirm holds the draft and then
    needs the gym, so a removal that took the gym first would deadlock with it."""
    engine = build_engine(str(Settings().database_url))
    setup = async_sessionmaker(engine, expire_on_commit=False)
    _PausingSession.locked, _PausingSession.resume = asyncio.Event(), asyncio.Event()
    pausing = async_sessionmaker(engine, class_=_PausingSession, expire_on_commit=False)
    ada: _Climber | None = None
    try:
        ada = await _Climber.create(setup, f"gym-race-{uuid4()}")
        murall = await ada.gym("Murall")
        draft = await ada.draft()
        await ada.pick(draft, murall)
        drafts = SqlAlchemySessionDraftRepository(pausing, stores=STORES)

        confirm = asyncio.create_task(drafts.confirm(ada.user_id, draft.id, confirmed_at=_START))
        await _PausingSession.locked.wait()
        remove = asyncio.create_task(ada.venues.remove(ada.user_id, murall))
        # Long enough for the removal to reach the lock it waits on.
        await asyncio.wait({remove}, timeout=0.5)
        _PausingSession.resume.set()
        confirmed, _ = await asyncio.wait_for(asyncio.gather(confirm, remove), timeout=20)

        assert confirmed.session_id is not None
        assert await ada.session_gym(confirmed.session_id) is None
        assert (await ada.stored(draft)).athlete_venue_id is None
    finally:
        if ada is not None:
            async with setup() as db:
                await db.execute(text("DELETE FROM users WHERE id = :id"), {"id": ada.user_id})
                await db.commit()
        await engine.dispose()


async def test_a_gym_removed_while_it_is_picked_is_refused() -> None:
    """The gym is read, then removed by another request before the pick is saved: the foreign key
    refuses it, and the pick reads as a gym no longer there."""
    engine = build_engine(str(Settings().database_url))
    setup = async_sessionmaker(engine, expire_on_commit=False)
    ada: _Climber | None = None

    class _RemovesGym(AsyncSession):
        async def flush(self, *args: Any, **kwargs: Any) -> None:
            assert ada is not None
            await ada.venues.remove(ada.user_id, murall)
            await super().flush(*args, **kwargs)

    try:
        ada = await _Climber.create(setup, f"gym-gone-{uuid4()}")
        murall = await ada.gym("Murall")
        draft = await ada.draft()
        drafts = SqlAlchemySessionDraftRepository(
            async_sessionmaker(engine, class_=_RemovesGym, expire_on_commit=False), stores=STORES
        )

        with pytest.raises(VenueNotFoundError):
            await drafts.set_gym(ada.user_id, draft.id, murall, outdoors=False)

        assert await ada.stored(draft) == draft
    finally:
        if ada is not None:
            async with setup() as db:
                await db.execute(text("DELETE FROM users WHERE id = :id"), {"id": ada.user_id})
                await db.commit()
        await engine.dispose()


async def test_any_other_broken_constraint_is_not_read_as_a_missing_gym(
    db_session_factory: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    ada = await _Climber.create(db_session_factory, "gym-other-key")
    draft = await ada.draft()

    async def broken(*args: object, **kwargs: object) -> None:
        raise IntegrityError("UPDATE session_drafts", None, Exception("another constraint"))

    monkeypatch.setattr(AsyncSession, "flush", broken)
    with pytest.raises(IntegrityError):
        await ada.pick(draft, None)


async def test_join_and_pick_same_session_inherit_session_gym(
    db_session_factory: Factory,
) -> None:
    ada = await _Climber.create(db_session_factory, "gym-inherit-both")
    murall = await ada.gym("Murall")
    session_id = await ada.session(murall)

    offered = await ada.drafts.add(
        ada.user_id,
        ada.conversation_id,
        ada.message_id,
        "climbing",
        _DRAFT,
        payload_version=1,
        created_at=_START,
        extends_session_id=session_id,
        athlete_venue_id=murall,
    )
    assert offered.athlete_venue_id == murall

    asks = Clarification(
        question="Was this part of your earlier session?",
        options=(ChoiceOption(id=str(session_id), copy_key=SAME_SESSION_ADD_COPY_KEY),),
        allow_free_text=True,
        pending=LOG_KIND,
    )
    draft = await ada.draft(asks=asks)
    clarifications = SqlAlchemyClarificationRepository(db_session_factory)
    [question] = await clarifications.list_shown(ada.user_id, ada.conversation_id)

    settled = await ada.drafts.settle_session(
        ada.user_id,
        draft.id,
        question.id,
        str(session_id),
        extends_session_id=session_id,
        answered_at=_START,
    )

    assert settled.extends is not None
    assert settled.athlete_venue_id == murall


async def test_add_with_reply_persists_inherited_gym(db_session_factory: Factory) -> None:
    from ai_trainer.application.ports.drafts import ReplyLine

    ada = await _Climber.create(db_session_factory, "gym-add-with-reply")
    murall = await ada.gym("Murall")
    session_id = await ada.session(murall)

    stored, _ = await ada.drafts.add_with_reply(
        ada.user_id,
        ada.conversation_id,
        ada.message_id,
        "climbing",
        _DRAFT,
        payload_version=1,
        created_at=_START,
        reply=ReplyLine(
            text="Logged",
            created_at=_START,
            sports=("climbing",),
            template_id="climbing.extract",
            template_version=1,
        ),
        extends_session_id=session_id,
        athlete_venue_id=murall,
    )

    assert stored.athlete_venue_id == murall
    assert (await ada.stored(stored)).athlete_venue_id == murall


async def test_changing_gym_or_outdoors_drops_the_offer(db_session_factory: Factory) -> None:
    ada = await _Climber.create(db_session_factory, "gym-drop-offer")
    murall, makak = await ada.gym("Murall"), await ada.gym("Makak")
    morning = await ada.session(murall)
    other_draft = await ada.draft(extends=morning)
    outdoors_draft = await ada.draft(extends=morning)

    assert (await ada.pick(other_draft, makak)).extends is None
    assert (await ada.pick(outdoors_draft, None)).extends is None


@pytest.mark.parametrize(
    ("pick_kind", "expected_status"),
    [("same", "open"), ("other", "abandoned"), ("outdoors", "abandoned")],
    ids=["same-gym", "other-gym", "outdoors"],
)
async def test_setting_different_gym_or_outdoors_closes_same_session_question(
    db_session_factory: Factory, pick_kind: str, expected_status: str
) -> None:
    ada = await _Climber.create(db_session_factory, f"gym-close-q-{pick_kind}")
    murall, makak = await ada.gym("Murall"), await ada.gym("Makak")
    morning = await ada.session(murall)
    asks = Clarification(
        question="Was this part of your earlier session?",
        options=(
            ChoiceOption(id=str(morning), copy_key=SAME_SESSION_ADD_COPY_KEY),
            ChoiceOption(id="new", copy_key="same_session_new"),
        ),
        allow_free_text=False,
        pending=LOG_KIND,
    )
    draft = await ada.draft(asks=asks)
    target = {"same": murall, "other": makak, "outdoors": None}[pick_kind]

    await ada.pick(draft, target)

    clarifications = SqlAlchemyClarificationRepository(db_session_factory)
    [question] = await clarifications.list_shown(ada.user_id, ada.conversation_id)
    assert question.status == expected_status


async def test_setting_gym_abandons_same_session_question_when_offered_session_is_gone(
    db_session_factory: Factory,
) -> None:
    ada = await _Climber.create(db_session_factory, "gym-close-q-gone")
    murall = await ada.gym("Murall")
    asks = Clarification(
        question="Was this part of your earlier session?",
        options=(
            ChoiceOption(id=str(uuid4()), copy_key=SAME_SESSION_ADD_COPY_KEY),
            ChoiceOption(id="new", copy_key="same_session_new"),
        ),
        allow_free_text=False,
        pending=LOG_KIND,
    )
    draft = await ada.draft(asks=asks)

    await ada.pick(draft, murall)

    clarifications = SqlAlchemyClarificationRepository(db_session_factory)
    [question] = await clarifications.list_shown(ada.user_id, ada.conversation_id)
    assert question.status == "abandoned"


async def test_outdoors_closes_same_session_question_for_no_gym_session(
    db_session_factory: Factory,
) -> None:
    ada = await _Climber.create(db_session_factory, "gym-close-q-outdoors-nogym")
    morning = await ada.session()
    asks = Clarification(
        question="Was this part of your earlier session?",
        options=(
            ChoiceOption(id=str(morning), copy_key=SAME_SESSION_ADD_COPY_KEY),
            ChoiceOption(id="new", copy_key="same_session_new"),
        ),
        allow_free_text=False,
        pending=LOG_KIND,
    )
    draft = await ada.draft(asks=asks)

    await ada.pick(draft, None)

    clarifications = SqlAlchemyClarificationRepository(db_session_factory)
    [question] = await clarifications.list_shown(ada.user_id, ada.conversation_id)
    assert question.status == "abandoned"


async def test_session_with_no_gym_takes_logs_gym_and_keeps_it_after_undo(
    db_session_factory: Factory,
) -> None:
    ada = await _Climber.create(db_session_factory, "gym-ac4")
    murall = await ada.gym("Murall")
    session_id = await ada.session()
    draft = await ada.draft(extends=session_id)

    await ada.pick(draft, murall)
    _, joined = await ada.confirm(draft)
    assert joined == session_id
    assert await ada.session_gym(session_id) == murall

    await ada.drafts.undo(ada.user_id, draft.id, undone_at=_START + timedelta(minutes=1))
    assert await ada.session_gym(session_id) == murall


async def test_confirm_starts_new_session_when_extended_session_gym_changed(
    db_session_factory: Factory,
) -> None:
    ada = await _Climber.create(db_session_factory, "gym-ac5")
    murall, makak = await ada.gym("Murall"), await ada.gym("Makak")
    morning = await ada.session(murall)
    draft = await ada.draft()
    await ada.pick(draft, makak)
    await _extend(ada, draft, morning)

    confirmed, session_id = await ada.confirm(draft)

    assert session_id != morning
    assert confirmed.extends is None
    assert await ada.session_gym(session_id) == makak
    assert await ada.session_gym(morning) == murall


async def test_inheriting_a_deleted_gym_falls_back_to_none(db_session_factory: Factory) -> None:
    ada = await _Climber.create(db_session_factory, "gym-inherit-deleted")
    murall = await ada.gym("Murall")
    session_id = await ada.session(murall)
    await ada.venues.remove(ada.user_id, murall)

    draft = await ada.drafts.add(
        ada.user_id,
        ada.conversation_id,
        ada.message_id,
        "climbing",
        _DRAFT,
        payload_version=1,
        created_at=_START,
        extends_session_id=session_id,
        athlete_venue_id=murall,
    )
    assert draft.athlete_venue_id is None


async def test_removing_a_gym_during_inherited_draft_insert_does_not_deadlock() -> None:
    """On real connections: `add` locks `users` -> `training_sessions` -> `athlete_venues`
    (`FOR KEY SHARE`), so a concurrent `venues.remove` waits on `training_sessions` and never
    deadlocks with it."""
    engine = build_engine(str(Settings().database_url))
    setup = async_sessionmaker(engine, expire_on_commit=False)
    locked, resume = asyncio.Event(), asyncio.Event()
    calls = 0

    class _PauseAfterSessionLock(AsyncSession):
        async def scalar(self, *args: Any, **kwargs: Any) -> Any:
            nonlocal calls
            result = await super().scalar(*args, **kwargs)
            calls += 1
            if calls == 2 and not locked.is_set():
                locked.set()
                await resume.wait()
            return result

    pausing = async_sessionmaker(engine, class_=_PauseAfterSessionLock, expire_on_commit=False)
    ada: _Climber | None = None
    try:
        ada = await _Climber.create(setup, f"gym-add-race-{uuid4()}")
        murall = await ada.gym("Murall")
        session_id = await ada.session(murall)
        drafts = SqlAlchemySessionDraftRepository(pausing, stores=STORES)

        add = asyncio.create_task(
            drafts.add(
                ada.user_id,
                ada.conversation_id,
                ada.message_id,
                "climbing",
                _DRAFT,
                payload_version=1,
                created_at=_START,
                extends_session_id=session_id,
                athlete_venue_id=murall,
            )
        )
        await locked.wait()
        remove = asyncio.create_task(ada.venues.remove(ada.user_id, murall))
        await asyncio.wait({remove}, timeout=0.5)
        assert not remove.done()
        resume.set()
        created, _ = await asyncio.wait_for(asyncio.gather(add, remove), timeout=20)

        assert (await ada.stored(created)).athlete_venue_id is None
        assert await ada.session_gym(session_id) is None
    finally:
        if ada is not None:
            async with setup() as db:
                await db.execute(text("DELETE FROM users WHERE id = :id"), {"id": ada.user_id})
                await db.commit()
        await engine.dispose()


async def test_change_sport_inheriting_a_deleted_gym_falls_back_to_none(
    db_session_factory: Factory,
) -> None:
    ada = await _Climber.create(db_session_factory, "gym-change-sport-deleted")
    murall = await ada.gym("Murall")
    session_id = await ada.session(murall)
    draft = await ada.draft()
    await ada.venues.remove(ada.user_id, murall)

    changed = await ada.drafts.change_sport(
        ada.user_id,
        draft.id,
        "gym",
        _DRAFT,
        payload_version=1,
        extends_session_id=session_id,
        athlete_venue_id=murall,
    )

    assert changed.athlete_venue_id is None
