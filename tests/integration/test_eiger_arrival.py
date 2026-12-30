"""A message that only says the athlete is at a gym for lead climbing asks to use that gym before
any climb is logged, and the first batch after the confirm is at it, on PostgreSQL (PRD 0015 B27,
B29, ADR-0015, ADR-0027, #1026). The model's output is scripted."""

import asyncio
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ai_trainer.adapters.db import build_engine
from ai_trainer.adapters.orm import (
    AthleteVenueOrm,
    ClarificationOrm,
    SessionDraftOrm,
    TrainingSessionOrm,
)
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.adapters.venue_proposal_repository import SqlAlchemyVenueProposalRepository
from ai_trainer.application.reply import (
    ClarificationAnswered,
    ReplyDone,
    abandon_clarification,
    answer_clarification,
    change_draft_sport,
)
from ai_trainer.domain.chat import ChatRole
from ai_trainer.domain.clarification import (
    ClarificationNotFoundError,
    ClarificationResolvedError,
    StoredClarification,
    UnknownOptionError,
)
from ai_trainer.domain.sports.climbing.payload import ClimbingPayload
from ai_trainer.domain.training import StoredDraft
from ai_trainer.domain.venues import (
    ColoursGrading,
    Discipline,
    StandardGrading,
    Venue,
    VenueDetails,
    VenueNotFoundError,
)
from ai_trainer.settings import Settings
from tests.chat_support import ScriptedSafetyScreen
from tests.integration.test_climbing_gym_grades import _START
from tests.integration.test_climbing_named_gym import _AVATAR, _PLAIN_CLIMB, _Climber

type Factory = Callable[[], AsyncSession]

_OPENER = "I am on eiger Wroclaw climbing gym for lead climbing"
_BATCH = "Climbed vi, vi+ and vi.1 all os"
_EIGER = VenueDetails(
    name="Eiger Wroclaw",
    disciplines=(Discipline.BOULDER, Discipline.TOP_ROPE),
    boulder_grading=ColoursGrading(colours=("yellow", "blue")),
    route_grading=StandardGrading(scale="kurtyka"),
)


def _batch(*kinds: str, gym: str | None = None, board: str | None = None) -> dict[str, Any]:
    """The batch as a model that heard no kind may read it: top rope, unless `kinds` say."""
    grades = ("vi", "vi+", "vi.1")
    return {
        "occurred_on": "2026-10-02",
        "date_source": "assumed_today",
        "activities": [
            {"kind": kind, "count": 1, "grade": grade, "style": "onsight", "board": board}
            for kind, grade in zip(kinds or ("top_rope",) * 3, grades, strict=False)
        ],
        "gym": gym,
    }


async def _arriving(factory: Factory, sub: str, *gyms: VenueDetails) -> _Climber:
    ada = await _Climber.create(factory, sub, *gyms)
    ada.services = replace(ada.services, venue_proposals=SqlAlchemyVenueProposalRepository(factory))
    return ada


async def _open(ada: _Climber, text: str = _OPENER, *, minutes: int = 1) -> ReplyDone:
    return await ada.send(text, _batch(), _START + timedelta(minutes=minutes))


async def _proposed(ada: _Climber) -> StoredClarification:
    asked = (await _open(ada)).clarifications
    assert [question.purpose for question in asked] == ["venue_proposal"], "no gym was proposed"
    return asked[0]


async def _confirm(ada: _Climber, question: StoredClarification) -> UUID:
    settled = await answer_clarification(
        ada.user_id, question.id, ["confirm"], timezone="Europe/Warsaw", services=ada.services
    )
    assert isinstance(settled, ClarificationAnswered)
    assert settled.reply.messages == []
    venue_id = settled.clarification.clarification.context["venue_id"]
    assert isinstance(venue_id, str)
    return UUID(venue_id)


async def _gyms(ada: _Climber) -> list[Venue]:
    return list(await ada.base.venues.list(ada.user_id))


async def _stored(ada: _Climber, question: StoredClarification) -> StoredClarification:
    return await ada.base.clarifications.get(ada.user_id, question.id)


async def _written(ada: _Climber) -> tuple[int, int, int]:
    """How many drafts, sessions and gyms the athlete has."""
    counts = []
    async with ada.base.factory() as session:
        for table in (SessionDraftOrm, TrainingSessionOrm, AthleteVenueOrm):
            found = await session.scalar(
                select(func.count()).select_from(table).where(table.user_id == ada.user_id)
            )
            counts.append(found or 0)
    drafts, sessions, gyms = counts
    return drafts, sessions, gyms


def _kinds(draft: StoredDraft) -> list[str]:
    return [climb.kind for climb in ClimbingPayload.model_validate(draft.draft.payload).climbs]


# AC 1 (#1026)
async def test_eiger_arrival_proposes_the_typed_gym_with_lead_and_no_grading(
    db_session_factory: Factory,
) -> None:
    ada = await _arriving(db_session_factory, "eiger-proposes")

    question = await _proposed(ada)

    assert question.status == "open"
    assert question.draft_id is None
    assert [option.id for option in question.clarification.options] == ["confirm"]
    assert question.clarification.allow_free_text
    assert question.clarification.context == {
        "name": "eiger Wroclaw",
        "discipline": "lead",
        "venue_id": None,
    }
    assert ada.gateway.runs == []
    assert await _written(ada) == (0, 0, 0)


# AC 2 (#1026)
async def test_eiger_arrival_confirmed_twice_creates_one_gym(db_session_factory: Factory) -> None:
    ada = await _arriving(db_session_factory, "eiger-twice")
    question = await _proposed(ada)

    created = await _confirm(ada, question)
    with pytest.raises(ClarificationResolvedError):
        await _confirm(ada, question)

    [gym] = await _gyms(ada)
    assert (gym.id, gym.name, gym.disciplines) == (created, "eiger Wroclaw", (Discipline.LEAD,))
    assert (gym.boulder_grading, gym.route_grading) == (None, None)
    closed = await _stored(ada, question)
    assert (closed.status, closed.answer_option_ids) == ("answered", ("confirm",))
    assert await _written(ada) == (0, 0, 1)


# AC 2 (#1026)
async def test_eiger_arrival_confirmed_twice_at_once_creates_one_gym() -> None:
    # Two real connections, so the second confirm waits for the first one's lock.
    engine = build_engine(str(Settings().database_url))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    users = SqlAlchemyUsersRepository(factory)
    sub = f"eiger-race-{uuid4()}"
    try:
        ada = await _arriving(factory, sub)
        question = await _proposed(ada)
        proposals = ada.services.venue_proposals
        assert proposals is not None

        outcomes = await asyncio.gather(
            *(proposals.confirm(ada.user_id, question.id, confirmed_at=_START) for _ in range(2)),
            return_exceptions=True,
        )

        [won] = [found for found in outcomes if isinstance(found, StoredClarification)]
        assert [type(o) for o in outcomes if o is not won] == [ClarificationResolvedError]
        [gym] = await _gyms(ada)
        assert won.clarification.context["venue_id"] == str(gym.id)
    finally:
        user = await users.get_by_sub(sub)
        assert user is not None
        await users.delete(user.id)
        await engine.dispose()


# AC 2 (#1026)
async def test_eiger_arrival_reuses_a_saved_gym(db_session_factory: Factory) -> None:
    ada = await _arriving(db_session_factory, "eiger-saved", _EIGER)
    [before] = await _gyms(ada)

    question = await _proposed(ada)
    assert question.clarification.context["venue_id"] == str(before.id)
    assert question.clarification.context["name"] == "eiger Wroclaw"

    assert await _confirm(ada, question) == before.id
    assert await _gyms(ada) == [before]


# AC 3 (#1026)
async def test_eiger_arrival_cancel_writes_nothing(db_session_factory: Factory) -> None:
    ada = await _arriving(db_session_factory, "eiger-cancel")
    question = await _proposed(ada)

    await abandon_clarification(ada.user_id, question.id, services=ada.services)

    assert (await _stored(ada, question)).status == "abandoned"
    with pytest.raises(ClarificationResolvedError):
        await _confirm(ada, question)
    assert await _written(ada) == (0, 0, 0)
    draft, _ = await ada.log(_BATCH, _batch())
    assert (draft.athlete_venue_id, _kinds(draft)) == (None, ["top_rope"] * 3)


# AC 3 (#1026)
async def test_eiger_arrival_rejects_another_athletes_proposal_and_gym(
    db_session_factory: Factory,
) -> None:
    ada = await _arriving(db_session_factory, "eiger-ada")
    eve = await _arriving(db_session_factory, "eiger-eve", _EIGER)
    question = await _proposed(ada)
    proposals = eve.services.venue_proposals
    assert proposals is not None

    with pytest.raises(ClarificationNotFoundError):
        await _confirm(eve, question)
    with pytest.raises(ClarificationNotFoundError):
        await proposals.confirm(eve.user_id, question.id, confirmed_at=_START)
    [theirs] = await _gyms(eve)
    document = question.clarification.model_dump(mode="json")
    document["context"]["venue_id"] = str(theirs.id)
    async with db_session_factory() as session:
        await session.execute(
            update(ClarificationOrm)
            .where(ClarificationOrm.id == question.id)
            .values(clarification=document)
        )
        await session.commit()
    with pytest.raises(VenueNotFoundError):
        await _confirm(ada, question)

    assert (await _stored(ada, question)).status == "open"
    assert await _written(ada) == (0, 0, 0)
    assert await _gyms(eve) == [theirs]


# AC 4 (#1026)
async def test_eiger_arrival_first_batch_inherits_after_history_rolls_over(
    db_session_factory: Factory,
) -> None:
    ada = await _arriving(db_session_factory, "eiger-first", _AVATAR)
    venue_id = await _confirm(ada, await _proposed(ada))
    for turn in range(ada.services.history_turns + 1):
        for role in (ChatRole.USER, ChatRole.ASSISTANT):
            await ada.base.chat.add(
                ada.user_id,
                ada.base.conversation_id,
                role,
                "Warming up",
                _START + timedelta(minutes=2, seconds=2 * turn + (role is ChatRole.ASSISTANT)),
            )

    draft, _ = await ada.log(_BATCH, _batch())

    assert _OPENER not in ada.gateway.runs[-1]["instructions"]
    assert draft.athlete_venue_id == venue_id
    assert _kinds(draft) == ["lead"] * 3


# AC 4 (#1026)
async def test_eiger_arrival_second_batch_and_other_chat_inherit_nothing(
    db_session_factory: Factory,
) -> None:
    ada = await _arriving(db_session_factory, "eiger-second", _AVATAR)
    venue_id = await _confirm(ada, await _proposed(ada))
    here = ada.base.conversation_id
    ada.base.conversation_id = (
        await ada.base.conversations.create(ada.user_id, "Another chat", _START)
    ).id

    elsewhere, _ = await ada.log(_BATCH, _batch(), minutes=3)
    assert (elsewhere.athlete_venue_id, _kinds(elsewhere)) == (None, ["top_rope"] * 3)

    ada.base.conversation_id = here
    first, _ = await ada.log(_BATCH, _batch(), minutes=4)
    assert (first.athlete_venue_id, _kinds(first)) == (venue_id, ["lead"] * 3)
    second, _ = await ada.log(_BATCH, _batch(), minutes=5)
    assert (second.athlete_venue_id, _kinds(second)) == (None, ["top_rope"] * 3)


async def test_eiger_arrival_with_pain_gets_the_safety_reply(db_session_factory: Factory) -> None:
    ada = await _arriving(db_session_factory, "eiger-pain")
    ada.services = replace(ada.services, safety_screen=ScriptedSafetyScreen(pain=True))

    done = await _open(ada)

    assert done.clarifications == ()
    assert done.messages[0].template_id == "chitchat"


async def test_eiger_arrival_again_closes_the_first_proposal(db_session_factory: Factory) -> None:
    ada = await _arriving(db_session_factory, "eiger-again")
    first = await _proposed(ada)

    done = await _open(ada, "I'm at Makak gym for lead climbing", minutes=2)

    [second] = done.clarifications
    assert second.clarification.context["name"] == "Makak"
    assert (await _stored(ada, first)).status == "abandoned"

    [third] = (await _open(ada, minutes=3)).clarifications
    assert [(await _stored(ada, question)).status for question in (first, second, third)] == [
        "abandoned",
        "abandoned",
        "open",
    ]


async def test_eiger_arrival_is_a_plain_message_with_no_proposals(
    db_session_factory: Factory,
) -> None:
    ada = await _arriving(db_session_factory, "eiger-off")
    await _confirm(ada, await _proposed(ada))
    other = await _arriving(db_session_factory, "eiger-off-open")
    still_open = await _proposed(other)
    ada.services = replace(ada.services, venue_proposals=None)
    other.services = replace(other.services, venue_proposals=None)

    [draft] = (await _open(ada, minutes=2)).drafts

    assert draft.athlete_venue_id is None
    assert _kinds(draft) == ["top_rope"] * 3
    with pytest.raises(ClarificationNotFoundError):
        await _confirm(other, still_open)


async def test_eiger_arrival_takes_only_its_own_option(db_session_factory: Factory) -> None:
    ada = await _arriving(db_session_factory, "eiger-option")
    question = await _proposed(ada)

    with pytest.raises(UnknownOptionError):
        await answer_clarification(
            ada.user_id, question.id, ["lead"], timezone="Europe/Warsaw", services=ada.services
        )

    assert (await _stored(ada, question)).status == "open"


@pytest.mark.parametrize(
    ("text", "output", "at", "kinds"),
    [
        (
            "At Avatar: vi, vi+ and vi.1",
            _batch(gym="Avatar"),
            "Avatar",
            ["lead"] * 3,
        ),
        ("vi, vi+ i vi.1 na Arenie", _batch(gym="Arena"), None, ["lead"] * 3),
        ("Climbed vi, vi+ and vi.1", _batch(gym="Eiger"), "eiger Wroclaw", ["lead"] * 3),
        ("Bouldered vi", _batch("boulder"), "eiger Wroclaw", ["boulder"]),
        ("Led vi, then vi+ on top rope", _batch("lead", "top_rope"), "eiger Wroclaw", None),
        ("Climbed vi and vi+ outdoors", _batch("lead", "top_rope"), None, None),
        ("vi on the Kilter", _batch("boulder", board="Kilter"), "eiger Wroclaw", ["boulder"]),
    ],
    ids=[
        "another-gym",
        "unsaved-gym",
        "gym-in-short",
        "another-discipline",
        "two-disciplines",
        "outdoors",
        "board",
    ],
)
async def test_eiger_arrival_batch_keeps_what_its_message_says(
    db_session_factory: Factory,
    text: str,
    output: dict[str, Any],
    at: str | None,
    kinds: list[str] | None,
) -> None:
    ada = await _arriving(db_session_factory, f"eiger-says-{uuid4()}", _AVATAR)
    await _confirm(ada, await _proposed(ada))

    draft, _ = await ada.log(text, output)

    assert draft.athlete_venue_id == (None if at is None else (await ada.gym(at)).id)
    assert _kinds(draft) == (kinds or [climb["kind"] for climb in output["activities"]])


async def test_eiger_arrival_gym_deleted_after_the_confirm_is_not_inherited(
    db_session_factory: Factory,
) -> None:
    ada = await _arriving(db_session_factory, "eiger-deleted")
    venue_id = await _confirm(ada, await _proposed(ada))
    await ada.base.venues.remove(ada.user_id, venue_id)

    draft, _ = await ada.log(_BATCH, _batch())

    assert (draft.athlete_venue_id, _kinds(draft)) == (None, ["top_rope"] * 3)


async def test_eiger_arrival_keeps_the_kind_question_quiet(db_session_factory: Factory) -> None:
    ada = await _arriving(db_session_factory, "eiger-quiet")
    await _confirm(ada, await _proposed(ada))

    await ada.log(_BATCH, _batch())

    # Told the kind, the template can only draft (ADR-0015, #164).
    assert ada.gateway.runs[-1]["output_type"].__name__ == "ClimbingExtraction"
    assert "The athlete has answered what kind" in ada.gateway.runs[-1]["instructions"]


async def test_eiger_arrival_is_not_inherited_by_an_earlier_log(
    db_session_factory: Factory,
) -> None:
    ada = await _arriving(db_session_factory, "eiger-earlier")
    log = await ada.base.chat.add(
        ada.user_id, ada.base.conversation_id, ChatRole.USER, _BATCH, _START
    )
    ride = {"sport": "cycling", "activities": [{"distance_km": 20}]}
    climbed = await ada.base.draft(ClimbingPayload.model_validate(_PLAIN_CLIMB))
    draft = await ada.base.drafts.add(
        ada.user_id,
        log.conversation_id,
        log.id,
        "cycling",
        climbed.draft.model_copy(update={"payload": ride}),
        payload_version=1,
        created_at=_START,
    )
    await ada.base.drafts.discard(ada.user_id, climbed.id, discarded_at=_START)
    await _confirm(ada, await _proposed(ada))
    ada.gateway.run_output = _batch()

    moved = await change_draft_sport(
        ada.user_id, draft.id, "climbing", timezone="Europe/Warsaw", services=ada.services
    )

    assert isinstance(moved, StoredDraft)
    assert _kinds(moved) == ["top_rope"] * 3


async def test_eiger_arrival_first_batch_read_again_still_inherits(
    db_session_factory: Factory,
) -> None:
    ada = await _arriving(db_session_factory, "eiger-reread")
    venue_id = await _confirm(ada, await _proposed(ada))
    climbed = await ada.base.draft(ClimbingPayload.model_validate(_PLAIN_CLIMB))
    await ada.base.drafts.discard(ada.user_id, climbed.id, discarded_at=_START)
    ride = {"sport": "cycling", "activities": [{"distance_km": 20}]}
    logged = []
    for minutes, sport, payload in ((3, "cycling", ride), (6, "climbing", climbed.draft.payload)):
        at = ada.services.clock.now() + timedelta(minutes=minutes)
        log = await ada.base.chat.add(
            ada.user_id, ada.base.conversation_id, ChatRole.USER, _BATCH, at
        )
        logged.append(
            await ada.base.drafts.add(
                ada.user_id,
                log.conversation_id,
                log.id,
                sport,
                climbed.draft.model_copy(update={"payload": payload}),
                payload_version=1,
                created_at=at,
            )
        )
    ada.gateway.run_output = _batch()

    moved = await change_draft_sport(
        ada.user_id, logged[0].id, "climbing", timezone="Europe/Warsaw", services=ada.services
    )

    assert isinstance(moved, StoredDraft)
    assert (moved.athlete_venue_id, _kinds(moved)) == (venue_id, ["lead"] * 3)


@pytest.mark.parametrize(
    ("saved", "typed", "matched"),
    [
        (("Murall",), "the Murall", "Murall"),
        (("The Arch",), "the arch", "The Arch"),
        (("Arch",), "The Arch", "Arch"),
        (("Arch", "The Arch"), "The Arch", "The Arch"),
    ],
    ids=["article-typed", "article-lowercase", "article-not-saved", "both-saved"],
)
async def test_eiger_arrival_matches_a_saved_gym_whatever_its_article(
    db_session_factory: Factory, saved: tuple[str, ...], typed: str, matched: str
) -> None:
    ada = await _arriving(
        db_session_factory, f"eiger-article-{uuid4()}", *(VenueDetails(name=name) for name in saved)
    )

    done = await _open(ada, f"I'm at {typed} climbing gym for lead climbing")

    [question] = done.clarifications
    assert question.clarification.context["venue_id"] == str((await ada.gym(matched)).id)
