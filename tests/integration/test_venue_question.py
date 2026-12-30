"""The gym question on a climbing draft's card, from the athlete's log to the saved session, on
PostgreSQL (PRD 0015 B29, F9, ADR-0014, ADR-0015, ADR-0027, #981)."""

import asyncio
from collections.abc import Callable
from uuid import uuid4

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ai_trainer.adapters.db import build_engine
from ai_trainer.adapters.orm import AthleteVenueOrm, SessionDraftOrm, TrainingSessionOrm
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.application.drafts import set_draft_gym
from ai_trainer.application.reply import (
    SessionSettled,
    abandon_clarification,
    answer_clarification,
    change_draft_sport,
)
from ai_trainer.domain.clarification import (
    ClarificationNotFoundError,
    ClarificationResolvedError,
    StoredClarification,
)
from ai_trainer.domain.training import (
    DraftAwaitingAnswerError,
    DraftDiscardedError,
    DraftNotFoundError,
    StoredDraft,
)
from ai_trainer.domain.venues import VenueNotFoundError
from ai_trainer.settings import Settings
from tests.integration.test_climbing_gym_grades import _START
from tests.integration.test_climbing_named_gym import (
    _AVATAR,
    _MURALL,
    _Climber,
    _grade,
    _one_6,
)

type Factory = Callable[[], AsyncSession]


async def _questions(ada: _Climber, draft: StoredDraft) -> list[StoredClarification]:
    shown = await ada.base.clarifications.list_shown(ada.user_id, draft.conversation_id)
    return [question for question in shown if question.draft_id == draft.id]


async def _open(ada: _Climber, draft: StoredDraft) -> StoredClarification:
    found = [question for question in await _questions(ada, draft) if question.status == "open"]
    assert [question.purpose for question in found] == ["venue"], "the card asks no gym question"
    return found[0]


async def _answer(ada: _Climber, question: StoredClarification, option: str) -> StoredDraft:
    settled = await answer_clarification(
        ada.user_id, question.id, [option], timezone="Europe/Warsaw", services=ada.services
    )
    assert isinstance(settled, SessionSettled)
    return settled.draft


async def _asking(factory: Factory, sub: str) -> tuple[_Climber, StoredDraft, StoredClarification]:
    ada = await _Climber.create(factory, sub, _MURALL, _AVATAR)
    draft, _ = await ada.log("one 6 boulder", _one_6(None))
    return ada, draft, await _open(ada, draft)


# AC 1 (#981)
async def test_picking_a_gym_sets_it_and_rereads_the_grade(db_session_factory: Factory) -> None:
    ada, draft, question = await _asking(db_session_factory, "venue-q-pick")
    murall, avatar = await ada.gym("Murall"), await ada.gym("Avatar")
    offered = [option.id for option in question.clarification.options]
    assert offered == [str(murall.id), str(avatar.id), "outdoors", "another"]
    assert _grade(draft) == ("6", None)

    picked = await _answer(ada, question, str(murall.id))

    assert picked.athlete_venue_id == murall.id
    assert _grade(picked) == ("6", "gym")
    [closed] = await _questions(ada, draft)
    assert (closed.status, closed.answer_option_ids) == ("answered", (str(murall.id),))
    saved = await ada.base.drafts.confirm(ada.user_id, draft.id, confirmed_at=_START)
    assert saved.session_id is not None


# AC 2 (#981)
async def test_new_session_asks_the_gym_next_when_several_fit(db_session_factory: Factory) -> None:
    ada = await _Climber.create(db_session_factory, "venue-q-new", _MURALL, _AVATAR)
    await ada.session_at_murall()
    draft, done = await ada.log("one 6 boulder", _one_6(None), minutes=180)
    [same_session] = done.clarifications
    assert same_session.purpose == "same_session"

    settled = await _answer(ada, same_session, "new")

    assert (settled.extends, settled.athlete_venue_id) == (None, None)
    question = await _open(ada, draft)
    murall = await ada.gym("Murall")
    assert question.clarification.options[0].id == str(murall.id)
    assert _grade(await _answer(ada, question, str(murall.id))) == ("6", "gym")


# AC 3 (#981)
@pytest.mark.parametrize("choice", ["Avatar", "outdoors", "new"])
async def test_setting_the_gym_by_hand_closes_the_question_and_confirm_saves(
    db_session_factory: Factory, choice: str
) -> None:
    ada, draft, _ = await _asking(db_session_factory, f"venue-q-hand-{choice}")
    picked = str((await ada.gym("Avatar")).id) if choice == "Avatar" else choice

    await set_draft_gym(
        ada.user_id,
        draft.id,
        picked,
        drafts=ada.base.drafts,
        sports=ada.base.sports,
        new_gym_name="Bloc" if choice == "new" else None,
    )

    [closed] = await _questions(ada, draft)
    assert (closed.status, closed.answer_option_ids) == ("abandoned", None)
    saved = await ada.base.drafts.confirm(ada.user_id, draft.id, confirmed_at=_START)
    assert saved.session_id is not None


async def test_asking_writes_only_the_question_and_holds_the_confirm_back(
    db_session_factory: Factory,
) -> None:
    ada, draft, _ = await _asking(db_session_factory, "venue-q-writes")

    with pytest.raises(DraftAwaitingAnswerError):
        await ada.base.drafts.confirm(ada.user_id, draft.id, confirmed_at=_START)

    async with db_session_factory() as session:
        for table, count in ((TrainingSessionOrm, 0), (SessionDraftOrm, 1), (AthleteVenueOrm, 2)):
            stored = await session.scalar(
                select(func.count()).select_from(table).where(table.user_id == ada.user_id)
            )
            assert stored == count
    assert draft.athlete_venue_id is None


async def test_a_deleted_gym_leaves_the_question_open(db_session_factory: Factory) -> None:
    ada, draft, question = await _asking(db_session_factory, "venue-q-deleted")
    murall = await ada.gym("Murall")
    await ada.base.venues.remove(ada.user_id, murall.id)

    with pytest.raises(VenueNotFoundError):
        await _answer(ada, question, str(murall.id))

    assert (await _open(ada, draft)).id == question.id
    await _answer(ada, question, str((await ada.gym("Avatar")).id))


async def test_two_answers_at_once_set_one_gym() -> None:
    # Two real connections, so the second answer waits for the first one's lock.
    engine = build_engine(str(Settings().database_url))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    users = SqlAlchemyUsersRepository(factory)
    sub = f"venue-q-race-{uuid4()}"
    try:
        ada, draft, question = await _asking(factory, sub)
        options = [str((await ada.gym(name)).id) for name in ("Murall", "Avatar")]

        outcomes = await asyncio.gather(
            *(_answer(ada, question, option) for option in options), return_exceptions=True
        )

        [won] = [outcome for outcome in outcomes if isinstance(outcome, StoredDraft)]
        assert [type(o) for o in outcomes if o is not won] == [ClarificationResolvedError]
        [closed] = await _questions(ada, draft)
        assert closed.answer_option_ids == (str(won.athlete_venue_id),)
        stored = await ada.base.drafts.get(ada.user_id, draft.id)
        assert stored.athlete_venue_id == won.athlete_venue_id
    finally:
        user = await users.get_by_sub(sub)
        assert user is not None
        await users.delete(user.id)
        await engine.dispose()


async def test_deleting_an_account_during_a_sport_change_that_asks_does_not_deadlock() -> None:
    # The deletion holds `users` and cascades to the draft, so the change must not hold the draft
    # while its question's foreign key waits for `users`.
    engine = build_engine(str(Settings().database_url))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    users = SqlAlchemyUsersRepository(factory)
    sub = f"venue-q-delete-{uuid4()}"
    try:
        ada, draft, question = await _asking(factory, sub)
        async with factory() as deletion:
            await deletion.execute(
                text("SELECT id FROM users WHERE id = :id FOR UPDATE"), {"id": ada.user_id}
            )
            change = asyncio.create_task(
                ada.base.drafts.change_sport(
                    ada.user_id,
                    draft.id,
                    draft.sport_id,
                    draft.draft,
                    payload_version=1,
                    extends_session_id=None,
                    asks=question.clarification,
                )
            )
            # Long enough for the change to reach the lock it waits on.
            await asyncio.wait({change}, timeout=0.5)
            await deletion.execute(text("DELETE FROM users WHERE id = :id"), {"id": ada.user_id})
            await deletion.commit()

        with pytest.raises(DraftNotFoundError):
            await change
    finally:
        user = await users.get_by_sub(sub)
        if user is not None:
            await users.delete(user.id)
        await engine.dispose()


@pytest.mark.parametrize("option", ["another", None], ids=["another-gym", "typing-instead"])
async def test_closing_it_without_a_gym_lets_the_draft_be_saved(
    db_session_factory: Factory, option: str | None
) -> None:
    ada, draft, question = await _asking(db_session_factory, f"venue-q-close-{option}")

    if option is None:
        settled = await abandon_clarification(ada.user_id, question.id, services=ada.services)
        assert isinstance(settled, SessionSettled)
    else:
        await _answer(ada, question, option)

    [closed] = await _questions(ada, draft)
    assert closed.answer_option_ids == (() if option is None else (option,))
    saved = await ada.base.drafts.confirm(ada.user_id, draft.id, confirmed_at=_START)
    assert (saved.session_id is not None, saved.athlete_venue_id) == (True, None)


async def test_a_discarded_draft_and_another_user_are_refused(db_session_factory: Factory) -> None:
    ada, draft, question = await _asking(db_session_factory, "venue-q-ada")
    eve = await _Climber.create(db_session_factory, "venue-q-eve", _MURALL)

    with pytest.raises(ClarificationNotFoundError):
        await _answer(eve, question, "outdoors")
    with pytest.raises(DraftNotFoundError):
        await eve.base.drafts.set_gym(eve.user_id, draft.id, None, outdoors=True)
    await ada.base.drafts.discard(ada.user_id, draft.id, discarded_at=_START)
    with pytest.raises(DraftDiscardedError):
        await _answer(ada, question, "outdoors")

    assert (await _open(ada, draft)).id == question.id


async def _ridden_and_back(ada: _Climber, draft: StoredDraft) -> StoredDraft:
    """The draft moved to cycling and back to climbing on its sport chip (B23)."""
    outputs = {
        "cycling": {
            "occurred_on": "2026-10-02",
            "date_source": "assumed_today",
            "activities": [{"distance_km": 20, "duration_min": 60}],
        },
        "climbing": _one_6(None),
    }
    for sport, output in outputs.items():
        ada.gateway.run_output = output
        moved = await change_draft_sport(
            ada.user_id, draft.id, sport, timezone="Europe/Warsaw", services=ada.services
        )
        assert isinstance(moved, StoredDraft)
        draft = moved
    return draft


async def test_a_sport_change_drops_the_question_and_moving_back_asks_it(
    db_session_factory: Factory,
) -> None:
    ada, draft, first = await _asking(db_session_factory, "venue-q-sport")

    back = await _ridden_and_back(ada, draft)

    assert (await _open(ada, back)).id != first.id


async def test_an_answered_question_is_not_asked_again_after_a_sport_change(
    db_session_factory: Factory,
) -> None:
    ada, draft, question = await _asking(db_session_factory, "venue-q-sport-answered")
    await _answer(ada, question, "another")

    back = await _ridden_and_back(ada, draft)

    assert [q.status for q in await _questions(ada, back)] == ["answered"]
    assert back.athlete_venue_id is None


async def test_an_answered_question_is_not_asked_again_after_another_new_session(
    db_session_factory: Factory,
) -> None:
    ada = await _Climber.create(db_session_factory, "venue-q-new-twice", _MURALL, _AVATAR)
    await ada.session_at_murall()
    draft, done = await ada.log("one 6 boulder", _one_6(None), minutes=180)
    await _answer(ada, done.clarifications[0], "new")
    await _answer(ada, await _open(ada, draft), "another")

    back = await _ridden_and_back(ada, draft)
    [same_session] = [q for q in await _questions(ada, back) if q.status == "open"]
    assert same_session.purpose == "same_session"
    settled = await _answer(ada, same_session, "new")

    assert [q.status for q in await _questions(ada, back)] == ["answered"] * 3
    assert settled.athlete_venue_id is None
