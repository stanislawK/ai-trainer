"""An arrival at a gym once read as a gym log leaves an exercise card; a typed "it is not an
exercise, I want to log climbing" retires it and asks to use the gym instead, on PostgreSQL
(PRD 0015 B17, B23, B29, ADR-0015, #1027). The model's output is scripted."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import func, select

from ai_trainer.adapters.chat_repository import SqlAlchemyChatRepository
from ai_trainer.adapters.exercise_repository import SqlAlchemyExerciseRepository
from ai_trainer.adapters.orm import (
    AthleteVenueOrm,
    ExerciseAliasOrm,
    ExerciseOrm,
    SessionDraftOrm,
    TrainingSessionOrm,
)
from ai_trainer.adapters.session_draft_repository import SqlAlchemySessionDraftRepository
from ai_trainer.adapters.venue_proposal_repository import SqlAlchemyVenueProposalRepository
from ai_trainer.application.exercise_resolution import ResolutionLimits, ResolveExercises
from ai_trainer.application.reply import (
    ReplyDone,
    answer_clarification,
    find_saved_reply,
    keep_typed_name,
)
from ai_trainer.domain.chat import ChatMessage
from ai_trainer.domain.clarification import (
    KEEP_NAME_OPTION,
    ClarificationResolvedError,
    StoredClarification,
)
from ai_trainer.domain.conversation import Intent
from ai_trainer.domain.exercises import ExerciseMeasure
from ai_trainer.domain.training import StoredDraft
from tests.activity_support import STORES
from tests.chat_support import ScriptedFastRouter, ScriptedSafetyScreen
from tests.integration.test_climbing_gym_grades import _START
from tests.integration.test_climbing_named_gym import _Climber
from tests.integration.test_eiger_arrival import (
    _BATCH,
    _EIGER,
    _OPENER,
    Factory,
    _batch,
    _confirm,
    _kinds,
)
from tests.picker_support import ScriptedPicker

_CORRECTION = "It is not excercise. I want to log in clombing"
_LIMITS = ResolutionLimits(near_match=0.75, candidate_floor=0.25, shortlist_size=4)


def _gym_log(name: str) -> dict[str, Any]:
    return {
        "occurred_on": "2026-10-02",
        "date_source": "assumed_today",
        "activities": [{"name": name, "sets": 1, "reps": 1}],
    }


def _routed(kind: str, sport: str | None = None) -> ScriptedFastRouter:
    return ScriptedFastRouter(intents=[Intent.model_validate({"kind": kind, "sport": sport})])


@dataclass
class _Mistaken:
    """An athlete with the card of a gym draft wrongly made from `opener`, and proposals on."""

    ada: _Climber
    draft: StoredDraft
    card: StoredClarification
    candidate: UUID

    async def correct(self, text: str = _CORRECTION, *, minutes: int = 2) -> ReplyDone:
        return await self.ada.send(text, _batch(), _START + timedelta(minutes=minutes))

    async def state(self) -> tuple[str, str]:
        """The draft's status and its question's."""
        base = self.ada.base
        draft = await base.drafts.get(self.ada.user_id, self.draft.id)
        card = await base.clarifications.get(self.ada.user_id, self.card.id)
        return draft.status, card.status

    async def proposals(self) -> list[StoredClarification]:
        base = self.ada.base
        asked = await base.clarifications.list_shown(self.ada.user_id, base.conversation_id)
        return [question for question in asked if question.purpose == "venue_proposal"]

    async def written(self) -> dict[str, int]:
        """What the athlete has of all a card's answer or a confirm could write."""
        owners = {
            "drafts": SessionDraftOrm.user_id,
            "sessions": TrainingSessionOrm.user_id,
            "gyms": AthleteVenueOrm.user_id,
            "aliases": ExerciseAliasOrm.user_id,
            "exercises": ExerciseOrm.owner_user_id,
        }
        async with self.ada.base.factory() as session:
            return {
                name: await session.scalar(
                    select(func.count()).where(owner == self.ada.user_id),
                )
                or 0
                for name, owner in owners.items()
            }


async def _card(ada: _Climber, opener: str, name: str, *, minutes: int = 1) -> _Mistaken:
    """`opener` read as a gym log of `name`, as before #1026 asked about the gym."""
    exercises = SqlAlchemyExerciseRepository(ada.base.factory)
    own = await exercises.create_custom(
        ada.user_id, sport_id="gym", name=f"{name} wall", default_measure=ExerciseMeasure.REPS
    )
    ada.services = replace(
        ada.services,
        venue_proposals=None,
        fast_router=_routed("log_session", "gym"),
        settlers={
            "gym": ResolveExercises(
                exercises,
                ScriptedPicker(),
                question=ada.services.conversation.exercise_question,
                limits=_LIMITS,
            )
        },
    )
    done = await ada.send(opener, _gym_log(name), _START + timedelta(minutes=minutes))
    [draft], [card] = done.drafts, done.clarifications
    assert (draft.sport_id, card.purpose, card.draft_id) == ("gym", "exercise", draft.id)
    assert {str(own.id), KEEP_NAME_OPTION} <= {o.id for o in card.clarification.options}
    ada.services = replace(
        ada.services,
        venue_proposals=SqlAlchemyVenueProposalRepository(ada.base.factory),
        fast_router=_routed("chitchat"),
    )
    return _Mistaken(ada, draft, card, own.id)


async def _mistaken(factory: Factory, sub: str) -> _Mistaken:
    return await _card(await _Climber.create(factory, sub), _OPENER, "lead climbing")


# AC 1 (#1027)
async def test_eiger_correction_retires_the_card_and_proposes_eiger_lead(
    db_session_factory: Factory,
) -> None:
    chat = await _mistaken(db_session_factory, "correction-retires")

    done = await chat.correct()

    assert [question.purpose for question in done.clarifications] == ["venue_proposal"]
    [question] = done.clarifications
    assert question.status == "open"
    assert question.clarification.context == {
        "name": "eiger Wroclaw",
        "discipline": "lead",
        "venue_id": None,
    }
    assert await chat.state() == ("discarded", "abandoned")
    assert await chat.proposals() == [question]


# AC 1 (#1027)
async def test_eiger_correction_first_batch_is_lead_at_eiger_after_confirm(
    db_session_factory: Factory,
) -> None:
    chat = await _mistaken(db_session_factory, "correction-batch")
    asked = (await chat.correct()).clarifications
    assert [question.purpose for question in asked] == ["venue_proposal"]

    venue_id = await _confirm(chat.ada, asked[0])
    chat.ada.services = replace(chat.ada.services, fast_router=_routed("log_session", "climbing"))
    first, _ = await chat.ada.log(_BATCH, _batch())

    assert (first.athlete_venue_id, _kinds(first)) == (venue_id, ["lead"] * 3)


# AC 2 (#1027)
async def test_eiger_correction_writes_no_alias_exercise_or_session(
    db_session_factory: Factory,
) -> None:
    chat = await _mistaken(db_session_factory, "correction-writes")
    before = await chat.written()
    assert before == {"drafts": 1, "sessions": 0, "gyms": 0, "aliases": 0, "exercises": 1}
    runs = len(chat.ada.gateway.runs)

    done = await chat.correct()

    assert [message.template_id for message in done.messages] == ["venue_proposal"]
    assert done.drafts == ()
    assert await chat.written() == before
    assert len(chat.ada.gateway.runs) == runs


# AC 2 (#1027)
async def test_eiger_correction_refuses_a_later_tap_on_the_old_card(
    db_session_factory: Factory,
) -> None:
    chat = await _mistaken(db_session_factory, "correction-tap")
    before = await chat.written()
    await chat.correct()

    for option in (str(chat.candidate), KEEP_NAME_OPTION):
        with pytest.raises(ClarificationResolvedError):
            await answer_clarification(
                chat.ada.user_id,
                chat.card.id,
                [option],
                timezone="Europe/Warsaw",
                services=chat.ada.services,
            )
    with pytest.raises(ClarificationResolvedError):
        await keep_typed_name(
            chat.ada.user_id, chat.card.id, "Lead climbing", services=chat.ada.services
        )

    assert await chat.state() == ("discarded", "abandoned")
    assert await chat.written() == before


# AC 3 (#1027)
@pytest.mark.parametrize("text", ["lead clombing", "It is lead climing"])
async def test_eiger_correction_ambiguous_spelling_keeps_the_card_open(
    db_session_factory: Factory, text: str
) -> None:
    chat = await _mistaken(db_session_factory, f"correction-vague-{len(text)}")

    done = await chat.correct(text)

    assert done.clarifications == ()
    assert await chat.state() == ("pending", "open")
    assert await chat.proposals() == []


# AC 3 (#1027)
async def test_eiger_correction_leaves_other_chats_alone(db_session_factory: Factory) -> None:
    ada = await _Climber.create(db_session_factory, "correction-here")
    here = ada.base.conversation_id
    ada.base.conversation_id = (
        await ada.base.conversations.create(ada.user_id, "Another chat", _START)
    ).id
    elsewhere = await _card(ada, _OPENER, "lead climbing")
    theirs = await _mistaken(db_session_factory, "correction-theirs")

    # In a chat with no card of its own, the correction reaches for no other chat's.
    ada.base.conversation_id = here
    assert (await elsewhere.correct()).clarifications == ()
    assert await elsewhere.state() == ("pending", "open")

    mine = await _card(ada, _OPENER, "lead climbing on a rope", minutes=3)
    assert len((await mine.correct(minutes=4)).clarifications) == 1

    assert await mine.state() == ("discarded", "abandoned")
    assert await elsewhere.state() == ("pending", "open")
    assert await theirs.state() == ("pending", "open")


async def test_eiger_correction_with_pain_gets_the_safety_reply(
    db_session_factory: Factory,
) -> None:
    chat = await _mistaken(db_session_factory, "correction-pain")
    chat.ada.services = replace(chat.ada.services, safety_screen=ScriptedSafetyScreen(pain=True))

    done = await chat.correct()

    assert done.clarifications == ()
    assert done.messages[0].template_id == "chitchat"
    assert await chat.state() == ("pending", "open")


async def test_eiger_correction_is_a_plain_message_with_no_proposals(
    db_session_factory: Factory,
) -> None:
    chat = await _mistaken(db_session_factory, "correction-off")
    chat.ada.services = replace(chat.ada.services, venue_proposals=None)

    done = await chat.correct()

    assert done.messages[0].template_id == "chitchat"
    assert await chat.state() == ("pending", "open")
    assert await chat.proposals() == []


async def test_eiger_correction_of_a_real_gym_log_is_left_alone(
    db_session_factory: Factory,
) -> None:
    ada = await _Climber.create(db_session_factory, "correction-real", _EIGER)
    chat = await _card(ada, "Did one rope climb at the gym", "rope climb")

    done = await chat.correct()

    assert done.messages[0].template_id == "chitchat"
    assert await chat.state() == ("pending", "open")
    assert await chat.proposals() == []


async def _keep_and_confirm(chat: _Mistaken) -> None:
    await answer_clarification(
        chat.ada.user_id,
        chat.card.id,
        [KEEP_NAME_OPTION],
        timezone="Europe/Warsaw",
        services=chat.ada.services,
    )
    await chat.ada.base.drafts.confirm(chat.ada.user_id, chat.draft.id, confirmed_at=_START)


async def test_eiger_correction_after_the_draft_was_confirmed_changes_nothing(
    db_session_factory: Factory,
) -> None:
    chat = await _mistaken(db_session_factory, "correction-confirmed")
    await _keep_and_confirm(chat)

    done = await chat.correct()

    assert done.messages[0].template_id == "chitchat"
    assert await chat.state() == ("confirmed", "answered")
    assert await chat.proposals() == []


class _RacedDrafts(SqlAlchemySessionDraftRepository):
    """Another tab goes first: `before` runs just before a discard takes the draft's lock."""

    def __init__(self, factory: Factory, before: Callable[[], Any]) -> None:
        super().__init__(factory, stores=STORES)
        self._before = before

    async def discard(
        self, user_id: UUID, draft_id: UUID, *, discarded_at: datetime
    ) -> StoredDraft:
        await self._before()
        return await super().discard(user_id, draft_id, discarded_at=discarded_at)


async def test_eiger_correction_losing_to_a_confirm_changes_nothing(
    db_session_factory: Factory,
) -> None:
    chat = await _mistaken(db_session_factory, "correction-raced")
    plain = chat.ada.services

    async def confirm_first() -> None:
        chat.ada.services = plain
        await _keep_and_confirm(chat)

    chat.ada.services = replace(plain, drafts=_RacedDrafts(db_session_factory, confirm_first))

    done = await chat.correct()

    assert done.messages[0].template_id == "chitchat"
    assert await chat.state() == ("confirmed", "answered")
    assert await chat.proposals() == []


async def test_eiger_correction_racing_a_tap_still_proposes(db_session_factory: Factory) -> None:
    chat = await _mistaken(db_session_factory, "correction-tapped")
    plain = chat.ada.services

    async def tap_first() -> None:
        await answer_clarification(
            chat.ada.user_id,
            chat.card.id,
            [KEEP_NAME_OPTION],
            timezone="Europe/Warsaw",
            services=plain,
        )

    chat.ada.services = replace(plain, drafts=_RacedDrafts(db_session_factory, tap_first))

    assert len((await chat.correct()).clarifications) == 1
    # The tap's answer stands on the question, and its draft is gone all the same.
    assert await chat.state() == ("discarded", "answered")


class _FailingChat(SqlAlchemyChatRepository):
    async def add(self, *_: Any, **__: Any) -> ChatMessage:
        raise ConnectionError("the database went away")


async def test_eiger_correction_sent_again_finishes_a_half_done_recovery(
    db_session_factory: Factory,
) -> None:
    chat = await _mistaken(db_session_factory, "correction-again")
    working = chat.ada.services
    chat.ada.services = replace(working, chat=_FailingChat(db_session_factory))
    with pytest.raises(ConnectionError):
        await chat.correct()
    assert await chat.state() == ("discarded", "open")
    assert await chat.proposals() == []

    chat.ada.services = working
    done = await chat.correct(minutes=3)

    assert await chat.proposals() == list(done.clarifications)
    assert len(done.clarifications) == 1
    assert await chat.state() == ("discarded", "abandoned")

    # Nothing is left to recover, so a third one is a plain message.
    assert (await chat.correct(minutes=4)).clarifications == ()
    assert await chat.proposals() == list(done.clarifications)


async def test_eiger_correction_replays_its_proposal(db_session_factory: Factory) -> None:
    chat = await _mistaken(db_session_factory, "correction-replay")
    done = await chat.correct()
    [question] = done.clarifications

    replayed = await find_saved_reply(
        chat.ada.user_id, question.message_id, services=chat.ada.services
    )

    assert replayed == done
