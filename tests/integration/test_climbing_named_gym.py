"""A climbing log that names its gym drafts there (PRD 0015 B16, B28, B29, ADR-0014, ADR-0027,
#976): from the athlete's message to the stored draft and its card, on PostgreSQL. The model's
output is scripted; everything around it is the app's own code."""

from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.application.ports.conversation import TemplateRef
from ai_trainer.application.reply import (
    ClarificationAnswered,
    ReplyDone,
    RetriedDraft,
    SessionSettled,
    answer_clarification,
    change_draft_sport,
    retry_draft,
    start_reply,
)
from ai_trainer.application.reply.shared import ReplyServices
from ai_trainer.application.venue_settling import ClimbingVenueSettler
from ai_trainer.domain.chat import ChatRole
from ai_trainer.domain.clarification import (
    NEW_SESSION_OPTION,
    READING_PURPOSE,
    SAME_SESSION_PURPOSE,
)
from ai_trainer.domain.conversation import Intent
from ai_trainer.domain.sports.climbing.payload import CLIMBING_SPORT_ID, ClimbingPayload
from ai_trainer.domain.training import DRAFT_FAILED_TEMPLATE_ID, StoredDraft
from ai_trainer.domain.venues import (
    ColoursGrading,
    Discipline,
    NumbersGrading,
    StandardGrading,
    Venue,
    VenueDetails,
)
from ai_trainer.web.draft_gym import draft_gyms
from ai_trainer.web.drafts import draft_card
from ai_trainer.web.templating import build_templates
from tests.chat_support import InMemoryProfile, ScriptedFastRouter, ScriptedSafetyScreen
from tests.integration.test_climbing_gym_grades import _START, _GymClimber
from tests.unit.test_llm_conversation import RecordingGateway, _conversation

type Factory = Callable[[], AsyncSession]

_MURALL = VenueDetails(
    name="Murall",
    disciplines=(Discipline.BOULDER, Discipline.LEAD),
    boulder_grading=NumbersGrading(min=1, max=9),
    route_grading=StandardGrading(scale="french"),
)
_AVATAR = VenueDetails(
    name="Avatar",
    disciplines=(Discipline.BOULDER,),
    boulder_grading=ColoursGrading(colours=("yellow", "blue")),
)


def _one_6(gym: str | None, *, grade: str = "6") -> dict[str, Any]:
    return {
        "occurred_on": "2026-10-02",
        "date_source": "assumed_today",
        "activities": [{"kind": "boulder", "count": 1, "grade": grade}],
        "gym": gym,
    }


class _Climber:
    """An athlete whose messages all route to climbing and read as the scripted `output`."""

    def __init__(self, base: _GymClimber) -> None:
        self.base = base
        self.gateway = RecordingGateway()
        self.services = ReplyServices(
            chat=base.chat,
            conversations=base.conversations,
            drafts=base.drafts,
            clarifications=base.clarifications,
            sessions=base.sessions,
            sports=base.sports,
            profile=InMemoryProfile({base.user_id: ["climbing", "cycling"]}),
            conversation=_conversation(self.gateway),
            fast_router=ScriptedFastRouter(intents=[Intent(kind="log_session", sport="climbing")]),
            safety_screen=ScriptedSafetyScreen(),
            clock=base.clock,
            history_turns=10,
            merge_window=timedelta(minutes=30),
            max_clarification_options=4,
            recent_sessions=5,
            gyms=base.gyms,
            venue_settlers={CLIMBING_SPORT_ID: ClimbingVenueSettler(base.gyms)},
        )

    @classmethod
    async def create(cls, factory: Factory, sub: str, *gyms: VenueDetails) -> _Climber:
        climber = cls(await _GymClimber.create(factory, sub))
        for gym in gyms:
            await climber.base.add_gym(gym)
        return climber

    @property
    def user_id(self) -> UUID:
        return self.base.user_id

    async def gym(self, name: str) -> Venue:
        return next(g for g in await self.base.venues.list(self.user_id) if g.name == name)

    async def send(self, text: str, output: dict[str, Any], at: datetime) -> ReplyDone:
        self.gateway.run_output = output
        message = await self.base.chat.add(
            self.user_id, self.base.conversation_id, ChatRole.USER, text, at
        )
        events = await start_reply(
            self.user_id, message.id, timezone="Europe/Warsaw", services=self.services
        )
        done = [event async for event in events][-1]
        assert isinstance(done, ReplyDone)
        return done

    async def log(
        self, text: str, output: dict[str, Any], *, minutes: int = 5
    ) -> tuple[StoredDraft, ReplyDone]:
        done = await self.send(text, output, _START + timedelta(minutes=minutes))
        [draft] = done.drafts
        return draft, done

    async def session_at_murall(self) -> UUID:
        """A saved session at Murall, logged at `_START`."""
        draft, _ = await self.log("At Murall, one 5", _one_6("Murall", grade="5"), minutes=0)
        murall = await self.gym("Murall")
        await self.base.drafts.set_gym(self.user_id, draft.id, murall.id, outdoors=False)
        saved = await self.base.drafts.confirm(self.user_id, draft.id, confirmed_at=_START)
        assert saved.session_id is not None
        return saved.session_id

    async def card(self, draft: StoredDraft) -> str:
        views = await draft_gyms(
            self.user_id, [draft], sports=self.base.sports, gyms=self.base.gyms
        )
        card = draft_card(
            draft, sports=self.base.sports, today=date(2026, 10, 2), gym=views[draft.id]
        )
        assert card is not None
        body = build_templates().env.get_template("partials/chat/draft_climbing.html")
        return body.render(card=card, draft=draft)


def _grade(draft: StoredDraft) -> tuple[str, str | None]:
    grade = ClimbingPayload.model_validate(draft.draft.payload).activities[0].grade
    assert grade is not None
    return grade.original, grade.scale


# AC 1 (#976)
@pytest.mark.parametrize("named", ["Murall", "murall", "MURALL"])
async def test_a_log_naming_a_saved_gym_drafts_there_with_its_grade(
    db_session_factory: Factory, named: str
) -> None:
    ada = await _Climber.create(db_session_factory, f"named-{named}", _MURALL, _AVATAR)

    draft, _ = await ada.log(f"At {named}, one 6 in the 3rd try", _one_6(named))

    assert draft.athlete_venue_id == (await ada.gym("Murall")).id
    assert draft.draft.new_gym_name is None
    assert _grade(draft) == ("6", "gym")
    assert "6 (Murall)" in await ada.card(draft)


# AC 2 (#976)
async def test_a_log_naming_no_gym_drafts_at_none(db_session_factory: Factory) -> None:
    ada = await _Climber.create(db_session_factory, "named-none", _MURALL)

    draft, _ = await ada.log("Did 5 blue problems at the gym", _one_6(None, grade="blue"))

    assert (draft.athlete_venue_id, draft.draft.new_gym_name) == (None, None)
    assert _grade(draft) == ("blue", None)


# AC 3 (#976)
@pytest.mark.parametrize("minutes", [10, 180], ids=["within-the-window", "later-that-day"])
async def test_an_unsaved_gym_is_a_new_gym_outside_a_murall_session(
    db_session_factory: Factory, minutes: int
) -> None:
    ada = await _Climber.create(db_session_factory, f"named-new-{minutes}", _MURALL)
    at_murall = await ada.session_at_murall()

    draft, done = await ada.log("At Bloc, one 6", _one_6("Bloc"), minutes=minutes)

    assert (draft.athlete_venue_id, draft.draft.new_gym_name) == (None, "Bloc")
    assert _grade(draft) == ("6", None)
    assert draft.extends is None
    assert done.clarifications == ()
    saved = await ada.base.drafts.confirm(ada.user_id, draft.id, confirmed_at=_START)
    assert saved.session_id not in (None, at_murall)


# AC 4 (#976)
async def test_naming_another_saved_gym_starts_a_new_session(db_session_factory: Factory) -> None:
    ada = await _Climber.create(db_session_factory, "named-another", _MURALL, _AVATAR)
    at_murall = await ada.session_at_murall()

    draft, done = await ada.log("At Avatar, one blue", _one_6("Avatar", grade="blue"), minutes=10)

    assert draft.athlete_venue_id == (await ada.gym("Avatar")).id
    assert _grade(draft) == ("blue", "gym")
    assert draft.extends is None
    assert done.clarifications == ()
    saved = await ada.base.drafts.confirm(ada.user_id, draft.id, confirmed_at=_START)
    assert saved.session_id not in (None, at_murall)


async def test_naming_the_sessions_own_gym_still_joins_it(db_session_factory: Factory) -> None:
    ada = await _Climber.create(db_session_factory, "named-same", _MURALL)
    at_murall = await ada.session_at_murall()

    draft, _ = await ada.log("one more 6 at Murall", _one_6("Murall"), minutes=10)

    assert draft.extends is not None
    assert draft.extends.id == at_murall
    assert _grade(draft) == ("6", "gym")


# AC 5 (#976)
async def test_only_the_athletes_own_gyms_reach_the_prompt(db_session_factory: Factory) -> None:
    ada = await _Climber.create(db_session_factory, "named-ada", _MURALL)
    ben = await _Climber.create(db_session_factory, "named-ben", _AVATAR)

    await ada.log("one 6", _one_6(None))
    await ben.log("one blue", _one_6(None, grade="blue"))

    [adas], [bens] = ada.gateway.runs, ben.gateway.runs
    assert (
        "- Murall (boulder, lead); boulders graded 1-9; routes graded french"
        in (adas["instructions"])
    )
    assert "- Avatar (boulder); boulders graded yellow, blue\n" in bens["instructions"]
    # The template's own example names a gym, so other gyms are looked for in the list only.
    listed = adas["instructions"].partition("The athlete's climbing gyms:")[2]
    assert "Avatar" not in listed
    assert "Murall" not in bens["instructions"]
    murall = await ada.gym("Murall")
    for identity in (str(ada.user_id), str(murall.id), "named-ada", "@example.com"):
        assert identity not in adas["instructions"]


async def test_a_retried_log_keeps_the_gym_it_names(db_session_factory: Factory) -> None:
    ada = await _Climber.create(db_session_factory, "named-retry", _MURALL)
    ada.gateway.run_output = _one_6("Murall")
    log = await ada.base.chat.add(
        ada.user_id, ada.base.conversation_id, ChatRole.USER, "At Murall, one 6", _START
    )
    failed = await ada.base.chat.add(
        ada.user_id,
        log.conversation_id,
        ChatRole.ASSISTANT,
        "That one didn't come through.",
        _START + timedelta(microseconds=1),
        sports=("climbing",),
        template_id=DRAFT_FAILED_TEMPLATE_ID,
        template_version=1,
    )

    retried = await retry_draft(
        ada.user_id, failed.id, timezone="Europe/Warsaw", services=ada.services
    )

    assert isinstance(retried, RetriedDraft)
    assert retried.draft.athlete_venue_id == (await ada.gym("Murall")).id
    assert _grade(retried.draft) == ("6", "gym")


async def test_a_draft_moved_to_climbing_takes_the_gym_its_log_names(
    db_session_factory: Factory,
) -> None:
    ada = await _Climber.create(db_session_factory, "named-switch", _MURALL)
    ada.gateway.run_output = _one_6("Murall")
    log = await ada.base.chat.add(
        ada.user_id, ada.base.conversation_id, ChatRole.USER, "At Murall, one 6", _START
    )
    climbed = await ada.base.draft(ClimbingPayload.model_validate(_PLAIN_CLIMB))
    ride = await ada.base.drafts.add(
        ada.user_id,
        log.conversation_id,
        log.id,
        "cycling",
        climbed.draft,
        payload_version=1,
        created_at=_START,
    )

    switched = await change_draft_sport(
        ada.user_id, ride.id, "climbing", timezone="Europe/Warsaw", services=ada.services
    )

    assert isinstance(switched, StoredDraft)
    assert switched.athlete_venue_id == (await ada.gym("Murall")).id
    assert _grade(switched) == ("6", "gym")


_PLAIN_CLIMB = {"sport": "climbing", "activities": [{"kind": "lead", "count": 1, "grade": None}]}


async def test_a_log_that_answers_the_kind_question_keeps_its_gym(
    db_session_factory: Factory,
) -> None:
    ada = await _Climber.create(db_session_factory, "named-answer", _MURALL)
    readings = {
        "readings": [{"kind": "boulder", "grade": "6"}, {"kind": "lead", "grade": "6"}],
    }
    asked = await ada.send("At Murall, one 6", readings, _START)
    [question] = asked.clarifications
    assert question.purpose == READING_PURPOSE

    ada.gateway.run_output = _one_6("Murall")
    answered = await answer_clarification(
        ada.user_id, question.id, ["boulder"], timezone="Europe/Warsaw", services=ada.services
    )

    assert isinstance(answered, ClarificationAnswered)
    assert answered.reply is not None
    [draft] = answered.reply.drafts
    assert draft.athlete_venue_id == (await ada.gym("Murall")).id
    assert _grade(draft) == ("6", "gym")


async def test_a_named_gym_deleted_before_the_save_leaves_no_gym(
    db_session_factory: Factory,
) -> None:
    from ai_trainer.application.reply.extract import extract
    from ai_trainer.application.reply.save import save
    from ai_trainer.application.reply.shared import Answer, reply_context

    ada = await _Climber.create(db_session_factory, "named-deleted", _MURALL)
    ada.gateway.run_output = _one_6("Murall")
    log = await ada.base.chat.add(
        ada.user_id, ada.base.conversation_id, ChatRole.USER, "At Murall, one 6", _START
    )
    context = await reply_context(ada.user_id, log, "Europe/Warsaw", ada.services)
    answer = await extract(context, "climbing", ada.services)
    assert isinstance(answer, Answer)
    murall = await ada.gym("Murall")
    assert answer.venue_id == murall.id
    await ada.base.venues.remove(ada.user_id, murall.id)

    done = await save(ada.user_id, log, [answer], ada.services)

    [draft] = done.drafts
    assert (draft.athlete_venue_id, draft.draft.new_gym_name) == (None, None)
    assert _grade(draft) == ("6", None)
    assert answer.template == TemplateRef(id="climbing.extract", version=5)


# AC 1 (#980)
async def test_new_climbing_draft_fills_only_gym_as_gym_grade_without_question(
    db_session_factory: Factory,
) -> None:
    ada = await _Climber.create(db_session_factory, "only-gym-ac1", _MURALL)

    draft, done = await ada.log("one 6", _one_6(None))

    assert draft.athlete_venue_id == (await ada.gym("Murall")).id
    assert _grade(draft) == ("6", "gym")
    assert done.clarifications == ()


# AC 2 (#980)
async def test_new_session_pick_fills_only_gym_and_rereads_grade(
    db_session_factory: Factory,
) -> None:
    ada = await _Climber.create(db_session_factory, "only-gym-ac2", _MURALL)
    await ada.session_at_murall()

    draft, done = await ada.log("one 6", _one_6(None), minutes=180)
    [question] = done.clarifications
    assert question.purpose == SAME_SESSION_PURPOSE
    # While the same-session question is open, nothing is filled yet.
    assert draft.athlete_venue_id is None
    assert _grade(draft) == ("6", None)

    settled = await answer_clarification(
        ada.user_id,
        question.id,
        [NEW_SESSION_OPTION],
        timezone="Europe/Warsaw",
        services=ada.services,
    )

    assert isinstance(settled, SessionSettled)
    assert settled.draft.athlete_venue_id == (await ada.gym("Murall")).id
    assert _grade(settled.draft) == ("6", "gym")


# AC 3 (#980)
async def test_new_draft_with_unsaved_gym_name_keeps_it(
    db_session_factory: Factory,
) -> None:
    ada = await _Climber.create(db_session_factory, "only-gym-ac3", _MURALL)

    draft, done = await ada.log("At Bloc, one 6", _one_6("Bloc"))

    assert (draft.athlete_venue_id, draft.draft.new_gym_name) == (None, "Bloc")
    assert _grade(draft) == ("6", None)
    assert done.clarifications == ()


# AC 1 (#980) — retry & sport-switch parity with save.py
async def test_retried_climbing_draft_fills_only_gym_as_gym_grade(
    db_session_factory: Factory,
) -> None:
    ada = await _Climber.create(db_session_factory, "only-gym-retry", _MURALL)
    ada.gateway.run_output = _one_6(None)
    log = await ada.base.chat.add(
        ada.user_id, ada.base.conversation_id, ChatRole.USER, "one 6", _START
    )
    failed = await ada.base.chat.add(
        ada.user_id,
        log.conversation_id,
        ChatRole.ASSISTANT,
        "That one didn't come through.",
        _START + timedelta(microseconds=1),
        sports=("climbing",),
        template_id=DRAFT_FAILED_TEMPLATE_ID,
        template_version=1,
    )

    retried = await retry_draft(
        ada.user_id, failed.id, timezone="Europe/Warsaw", services=ada.services
    )

    assert isinstance(retried, RetriedDraft)
    assert retried.draft.athlete_venue_id == (await ada.gym("Murall")).id
    assert _grade(retried.draft) == ("6", "gym")


async def test_draft_switched_to_climbing_fills_only_gym_as_gym_grade(
    db_session_factory: Factory,
) -> None:
    ada = await _Climber.create(db_session_factory, "only-gym-switch", _MURALL)
    ada.gateway.run_output = _one_6(None)
    log = await ada.base.chat.add(
        ada.user_id, ada.base.conversation_id, ChatRole.USER, "one 6", _START
    )
    climbed = await ada.base.draft(ClimbingPayload.model_validate(_PLAIN_CLIMB))
    ride = await ada.base.drafts.add(
        ada.user_id,
        log.conversation_id,
        log.id,
        "cycling",
        climbed.draft,
        payload_version=1,
        created_at=_START,
    )

    switched = await change_draft_sport(
        ada.user_id, ride.id, "climbing", timezone="Europe/Warsaw", services=ada.services
    )

    assert isinstance(switched, StoredDraft)
    assert switched.athlete_venue_id == (await ada.gym("Murall")).id
    assert _grade(switched) == ("6", "gym")
