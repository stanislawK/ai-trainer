"""Adding a gym by name from the climbing draft card (PRD 0015 B27, B29, ADR-0022, ADR-0027,
#975): the name waits on `SessionDraft.new_gym_name` until confirm creates or reuses the
`athlete_venues` row in the same transaction; matching an existing gym reuses it; an invalid
name returns 422 and keeps the draft intact."""

from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ai_trainer.adapters.chat_repository import SqlAlchemyChatRepository
from ai_trainer.adapters.clarification_repository import SqlAlchemyClarificationRepository
from ai_trainer.adapters.conversation_repository import SqlAlchemyConversationRepository
from ai_trainer.adapters.db import build_engine
from ai_trainer.adapters.orm import TrainingSessionOrm
from ai_trainer.adapters.session_draft_gym import resolve_new_gym
from ai_trainer.adapters.session_draft_repository import SqlAlchemySessionDraftRepository
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.adapters.venue_repository import SqlAlchemyVenueRepository
from ai_trainer.application.venues import MyGyms
from ai_trainer.domain.chat import ChatRole
from ai_trainer.domain.clarification import (
    SAME_SESSION_ADD_COPY_KEY,
    ChoiceOption,
    Clarification,
)
from ai_trainer.domain.conversation import LOG_KIND
from ai_trainer.domain.training import SessionDraft, StoredDraft
from ai_trainer.domain.users import NewUser, UserStatus
from ai_trainer.domain.venues import VenueDetails
from ai_trainer.settings import Settings
from ai_trainer.web.templating import build_templates
from tests.activity_support import STORES
from tests.chat_support import (
    THREE_6A_TWO_6B,
    FixedClock,
    InMemoryDraftRepository,
    InMemoryVenues,
    include_chat,
    pending_draft,
    sign_in_as,
)

type Factory = Callable[[], AsyncSession]

_HTMX = {"HX-Request": "true"}
_START = datetime(2026, 10, 2, 9, 0, tzinfo=UTC)
_DRAFT = SessionDraft(
    occurred_on=date(2026, 10, 2),
    date_source="assumed_today",
    timezone="Europe/Warsaw",
    payload=THREE_6A_TWO_6B.to_payload().model_dump(mode="json"),
)


class _Climber:
    def __init__(self, factory: Factory, user_id: UUID, conversation_id: UUID, message_id: UUID):
        self.factory = factory
        self.user_id = user_id
        self.conversation_id = conversation_id
        self.message_id = message_id
        self.drafts = SqlAlchemySessionDraftRepository(factory, stores=STORES)
        self.venues = SqlAlchemyVenueRepository(factory)
        self.clarifications = SqlAlchemyClarificationRepository(factory)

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
        self, extends: UUID | None = None, asks: Clarification | None = None
    ) -> StoredDraft:
        return await self.drafts.add(
            self.user_id,
            self.conversation_id,
            self.message_id,
            "climbing",
            _DRAFT,
            payload_version=1,
            created_at=_START,
            extends_session_id=extends,
            asks=asks,
        )

    async def session(self, gym: UUID | None = None) -> UUID:
        draft = await self.draft()
        if gym is not None:
            await self.drafts.set_gym(self.user_id, draft.id, gym, outdoors=False)
        done = await self.drafts.confirm(self.user_id, draft.id, confirmed_at=_START)
        assert done.session_id is not None
        return done.session_id

    async def session_gym(self, session_id: UUID) -> UUID | None:
        async with self.factory() as db:
            row = await db.execute(
                select(TrainingSessionOrm.athlete_venue_id).where(
                    TrainingSessionOrm.id == session_id, TrainingSessionOrm.user_id == self.user_id
                )
            )
            return row.scalar_one()


async def test_confirm_new_gym_creates_venue_and_attaches_session(
    db_session_factory: Factory,
) -> None:
    ada = await _Climber.create(db_session_factory, "new-gym-confirm")
    draft = await ada.draft()

    picked = await ada.drafts.set_gym(
        ada.user_id, draft.id, None, outdoors=False, new_gym_name="Camp4"
    )
    assert picked.athlete_venue_id is None
    assert picked.draft.outdoors is False
    assert picked.draft.new_gym_name == "Camp4"
    # Not created yet before confirm.
    assert await ada.venues.list(ada.user_id) == []

    confirmed = await ada.drafts.confirm(ada.user_id, draft.id, confirmed_at=_START)
    assert confirmed.session_id is not None
    gyms = await ada.venues.list(ada.user_id)
    assert [g.name for g in gyms] == ["Camp4"]
    assert gyms[0].disciplines == ()
    assert gyms[0].boulder_grading is None
    assert gyms[0].route_grading is None
    assert confirmed.athlete_venue_id == gyms[0].id
    assert confirmed.draft.new_gym_name is None
    assert await ada.session_gym(confirmed.session_id) == gyms[0].id


async def test_new_gym_case_insensitive_match_reuses_existing_gym(
    db_session_factory: Factory,
) -> None:
    ada = await _Climber.create(db_session_factory, "new-gym-reuse")
    murall = await ada.gym("Murall")
    draft = await ada.draft()

    picked = await ada.drafts.set_gym(
        ada.user_id, draft.id, None, outdoors=False, new_gym_name="murall"
    )
    assert picked.athlete_venue_id == murall
    assert picked.draft.outdoors is False
    assert picked.draft.new_gym_name is None
    assert len(await ada.venues.list(ada.user_id)) == 1


async def test_new_gym_on_addition_drops_extends_and_same_session_question(
    db_session_factory: Factory,
) -> None:
    ada = await _Climber.create(db_session_factory, "new-gym-drop-offer")
    murall = await ada.gym("Murall")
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
    draft = await ada.draft(extends=morning, asks=asks)

    picked = await ada.drafts.set_gym(
        ada.user_id, draft.id, None, outdoors=False, new_gym_name="Camp4"
    )

    assert picked.extends is None
    assert picked.draft.new_gym_name == "Camp4"
    [question] = await ada.clarifications.list_shown(ada.user_id, ada.conversation_id)
    assert question.status == "abandoned"


async def test_discard_creates_no_gym_and_double_confirm_creates_one(
    db_session_factory: Factory,
) -> None:
    ada = await _Climber.create(db_session_factory, "new-gym-discard-double")
    discarded_draft = await ada.draft()
    await ada.drafts.set_gym(
        ada.user_id, discarded_draft.id, None, outdoors=False, new_gym_name="NeverSaved"
    )
    await ada.drafts.discard(ada.user_id, discarded_draft.id, discarded_at=_START)
    assert await ada.venues.list(ada.user_id) == []

    saved_draft = await ada.draft()
    await ada.drafts.set_gym(
        ada.user_id, saved_draft.id, None, outdoors=False, new_gym_name="Camp4"
    )
    first = await ada.drafts.confirm(ada.user_id, saved_draft.id, confirmed_at=_START)
    second = await ada.drafts.confirm(ada.user_id, saved_draft.id, confirmed_at=_START)

    assert first.session_id == second.session_id
    assert [g.name for g in await ada.venues.list(ada.user_id)] == ["Camp4"]


async def test_confirm_new_gym_reuses_gym_added_after_pick(
    db_session_factory: Factory,
) -> None:
    ada = await _Climber.create(db_session_factory, "new-gym-race-reuse")
    draft = await ada.draft()
    await ada.drafts.set_gym(ada.user_id, draft.id, None, outdoors=False, new_gym_name="camp4")
    existing_id = await ada.gym("Camp4")

    confirmed = await ada.drafts.confirm(ada.user_id, draft.id, confirmed_at=_START)

    assert confirmed.athlete_venue_id == existing_id
    assert confirmed.draft.new_gym_name is None
    assert [g.name for g in await ada.venues.list(ada.user_id)] == ["Camp4"]


async def test_picking_saved_gym_or_outdoors_clears_pending_new_gym_name(
    db_session_factory: Factory,
) -> None:
    ada = await _Climber.create(db_session_factory, "new-gym-clear")
    murall = await ada.gym("Murall")
    draft = await ada.draft()
    await ada.drafts.set_gym(ada.user_id, draft.id, None, outdoors=False, new_gym_name="Camp4")

    picked_gym = await ada.drafts.set_gym(ada.user_id, draft.id, murall, outdoors=False)
    assert picked_gym.draft.new_gym_name is None
    assert picked_gym.athlete_venue_id == murall

    await ada.drafts.set_gym(ada.user_id, draft.id, None, outdoors=False, new_gym_name="Volta")
    picked_out = await ada.drafts.set_gym(ada.user_id, draft.id, None, outdoors=True)
    assert picked_out.draft.new_gym_name is None
    assert picked_out.draft.outdoors is True


@pytest.mark.parametrize("bad_name", ["", "   ", "X" * 81], ids=["empty", "spaces", "too-long"])
async def test_invalid_new_gym_name_returns_422_and_preserves_draft_edits(
    bad_name: str,
) -> None:
    app = FastAPI()
    drafts = InMemoryDraftRepository()
    venues = InMemoryVenues()
    drafts.venues = venues
    include_chat(app, build_templates(), drafts=drafts, gyms=MyGyms(venues, FixedClock()))
    user = sign_in_as(app)
    client = TestClient(app)
    draft = await pending_draft(drafts, user.id)
    edited = draft.draft.model_copy(update={"notes": "Felt strong"})
    await drafts.update(user.id, draft.id, edited, payload_version=draft.payload_version)
    before = await drafts.get(user.id, draft.id)

    response = client.post(
        f"/drafts/{draft.id}/gym",
        data={"gym": "new", "new_gym_name": bad_name},
        headers=_HTMX,
    )

    assert response.status_code == 422
    assert 'role="alert"' in response.text
    assert 'aria-invalid="true"' in response.text
    assert f'aria-describedby="new-gym-err-{draft.id}"' in response.text
    assert "1 and 80" in response.text
    assert 'class="group/venue" data-venue-picker open' in response.text
    assert 'class="group/new-gym" open' in response.text
    assert f'value="{bad_name}"' in response.text
    assert await drafts.get(user.id, draft.id) == before


async def test_new_gym_name_is_scoped_per_user(db_session_factory: Factory) -> None:
    ada = await _Climber.create(db_session_factory, "new-gym-tenancy-ada")
    ben = await _Climber.create(db_session_factory, "new-gym-tenancy-ben")
    ada_gym = await ada.gym("Murall")
    ben_draft = await ben.draft()

    await ben.drafts.set_gym(ben.user_id, ben_draft.id, None, outdoors=False, new_gym_name="murall")
    confirmed = await ben.drafts.confirm(ben.user_id, ben_draft.id, confirmed_at=_START)

    assert confirmed.athlete_venue_id is not None
    assert confirmed.athlete_venue_id != ada_gym
    ben_gyms = await ben.venues.list(ben.user_id)
    assert [gym.id for gym in ben_gyms] == [confirmed.athlete_venue_id]


async def test_confirm_new_gym_drops_unfitting_extended_session(
    db_session_factory: Factory,
) -> None:
    ada = await _Climber.create(db_session_factory, "new-gym-unfit-ext")
    murall = await ada.gym("Murall")
    morning = await ada.session(murall)
    draft = await ada.draft()
    await ada.drafts.set_gym(ada.user_id, draft.id, None, outdoors=False, new_gym_name="Camp4")
    async with db_session_factory() as db:
        await db.execute(
            text("UPDATE session_drafts SET extends_session_id = :session WHERE id = :id"),
            {"session": morning, "id": draft.id},
        )
        await db.commit()

    confirmed = await ada.drafts.confirm(ada.user_id, draft.id, confirmed_at=_START)

    assert confirmed.session_id is not None
    assert confirmed.session_id != morning
    assert confirmed.extends is None
    assert await ada.session_gym(morning) == murall


async def test_resolve_new_gym_savepoint_handles_unique_race_and_reraises_other() -> None:
    engine = build_engine(str(Settings().database_url))
    setup = async_sessionmaker(engine, expire_on_commit=False)
    ada: _Climber | None = None
    try:
        ada = await _Climber.create(setup, f"new-gym-savepoint-race-{uuid4()}")
        user_id = ada.user_id
        other_venues = ada.venues
        first_lookup = True

        class _RacingInsertSession(AsyncSession):
            async def scalar(self, *args: Any, **kwargs: Any) -> Any:
                nonlocal first_lookup
                if first_lookup:
                    first_lookup = False
                    await other_venues.add(user_id, VenueDetails(name="Camp4"), when=_START)
                    return None
                return await super().scalar(*args, **kwargs)

        async with _RacingInsertSession(bind=engine, expire_on_commit=False) as racing:
            resolved = await resolve_new_gym(racing, user_id, "camp4", created_at=_START)
            assert resolved.name == "Camp4"
            await racing.rollback()

        from types import SimpleNamespace

        import psycopg

        from ai_trainer.adapters.orm.venues import VENUE_NAME_KEY

        class _UniqueNameError(psycopg.Error):
            diag: Any = SimpleNamespace(constraint_name=VENUE_NAME_KEY)

        conflict_once = True

        class _DeleteAfterConflictSession(AsyncSession):
            async def scalar(self, *args: Any, **kwargs: Any) -> Any:
                return None

            async def flush(self, *args: Any, **kwargs: Any) -> None:
                nonlocal conflict_once
                if conflict_once:
                    conflict_once = False
                    raise IntegrityError("INSERT athlete_venues", None, _UniqueNameError())
                await super().flush(*args, **kwargs)

        async with _DeleteAfterConflictSession(bind=engine, expire_on_commit=False) as retried:
            # First insert hits VENUE_NAME_KEY, re-read finds None (deleted), retry inserts cleanly.
            created = await resolve_new_gym(retried, user_id, "RetryGym", created_at=_START)
            assert created.name == "RetryGym"
            await retried.rollback()

        class _OtherErrorSession(AsyncSession):
            async def flush(self, *args: Any, **kwargs: Any) -> None:
                raise IntegrityError("INSERT athlete_venues", None, Exception("other constraint"))

        async with _OtherErrorSession(bind=engine, expire_on_commit=False) as broken:
            with pytest.raises(IntegrityError):
                await resolve_new_gym(broken, user_id, "OtherGym", created_at=_START)
    finally:
        if ada is not None:
            async with setup() as db:
                await db.execute(text("DELETE FROM users WHERE id = :id"), {"id": ada.user_id})
                await db.commit()
        await engine.dispose()
