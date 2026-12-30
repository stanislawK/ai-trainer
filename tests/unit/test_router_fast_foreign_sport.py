"""A log of a sport outside the athlete's own (ADR-0020, ticket #1022): Jev is offered every sport
its set describes, and a log it reads as someone else's sport is the LLM router's to decide, never
the nearest own sport's. The messages are the owner's EIGER session's, which gym matching took."""

from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
import yaml
from pydantic import BaseModel

from ai_trainer.application.exercise_resolution import ResolutionLimits, ResolveExercises
from ai_trainer.application.ports.conversation import Routing
from ai_trainer.application.ports.decision_gateway import DecisionResult
from ai_trainer.application.ports.fast_router import FastRoute
from ai_trainer.application.reply import ReplyDone, start_reply
from ai_trainer.application.reply.route import route_message
from ai_trainer.domain.chat import ChatRole
from ai_trainer.domain.conversation import Intent
from ai_trainer.domain.llm_calls import LlmCallOutcome
from ai_trainer.domain.sports.gym.extraction import GymExtraction
from ai_trainer.domain.training import SessionDraft
from ai_trainer.llm.decisions.loader import DecisionSetLoader
from ai_trainer.llm.router_fast import JevFastRouter, router_fast_set
from tests.chat_support import (
    FROZEN_NOW,
    InMemoryChatRepository,
    InMemoryClarificationRepository,
    InMemoryDraftRepository,
    InMemoryProfile,
    ScriptedConversation,
    ScriptedSafetyScreen,
    reply_services,
)
from tests.picker_support import ScriptedPicker
from tests.unit.test_chat_exercise_question import _BARBELL, _Names
from tests.unit.test_router_fast import ALL_SPORTS, SPORT_QUESTIONS, THRESHOLDS, _context

_OPENER = "I am on eiger Wroclaw climbing gym for lead climbing"
_FIRST_BATCH = "Climbed vi, vi+ and vi.1 all os"
_SECOND_BATCH = "Vi.1+ vi.2 vi.3 all os"
_NO_CLIMBING = ("gym", "cycling")
_CLIMBING_LOG = Intent(kind="log_session", sport="climbing")
_GYM_LOG = Intent(kind="log_session", sport="gym")
_CLIMBING = {"climbing": 0.97, "gym": 0.028, "cycling": 0.002}
_SMOKE = Path(__file__).resolve().parents[2] / "evals" / "smoke" / "router_fast.yaml"
_EIGER = "evals/field/climbing/2026-12-27-eiger.md"


@dataclass
class LeaningJev:
    """Jev with a fixed leaning over all sports: like the real one, it spreads its answer over
    the sports it is offered, so an own sport takes the share of one left out."""

    leaning: dict[str, float]
    multi: float = 0.05
    intent: str = "log_session"
    drill: float = 0.02
    offered: list[tuple[str, ...]] = field(default_factory=list)

    async def decide[OutputT: BaseModel](
        self,
        *,
        user_id: UUID,
        decision_id: str,
        decision_version: int,
        output_type: type[OutputT],
        state: str,
    ) -> DecisionResult[OutputT]:
        values: dict[str, object] = {"multi_request": self.multi, "intent": self.intent}
        probabilities = {"intent": {self.intent: 0.97}}
        questions = output_type.model_json_schema()["properties"]
        if "sport" in questions:
            options = tuple(option["const"] for option in questions["sport"]["anyOf"])
            self.offered.append(options)
            total = sum(self.leaning[option] for option in options)
            probabilities["sport"] = {name: self.leaning[name] / total for name in options}
            values["sport"] = max(options, key=self.leaning.__getitem__)
        if "drill" in questions:
            values["drill"] = self.drill
        return DecisionResult(
            output=output_type.model_validate(values),
            outcome=LlmCallOutcome.SUCCESS,
            probabilities=probabilities,
        )


def _router(jev: LeaningJev) -> JevFastRouter:
    return JevFastRouter(jev, thresholds=THRESHOLDS, sport_questions=SPORT_QUESTIONS)


async def _routed(
    message: str,
    jev: LeaningJev,
    sports: tuple[str, ...],
    conversation: ScriptedConversation | None = None,
) -> Routing:
    services = reply_services(
        InMemoryChatRepository(), conversation=conversation, fast_router=_router(jev)
    )
    return await route_message(_context(uuid4(), message, sports=sports), services)


@dataclass
class _Reply:
    done: ReplyDone
    conversation: ScriptedConversation
    asked: list[object]


async def _reply(
    message: str,
    jev: LeaningJev,
    sports: tuple[str, ...],
    *,
    pain: bool = False,
    after_gym_draft: bool = False,
) -> _Reply:
    """The whole reply, with gym matching that has a card ready for any lift it is given."""
    chat, user_id = InMemoryChatRepository(), uuid4()
    drafts, cards = InMemoryDraftRepository(), InMemoryClarificationRepository()
    conversation_id = await chat.conversation_of(user_id)
    if after_gym_draft:
        sent = FROZEN_NOW - timedelta(minutes=5)
        log = await chat.add(user_id, conversation_id, ChatRole.USER, "Bench 3x8", sent)
        await drafts.add(
            user_id,
            conversation_id,
            log.id,
            "gym",
            SessionDraft(
                occurred_on=FROZEN_NOW.date(),
                date_source="assumed_today",
                timezone="Europe/Warsaw",
                payload={},
            ),
            payload_version=1,
            created_at=sent,
        )
    asked = await chat.add(user_id, conversation_id, ChatRole.USER, message, FROZEN_NOW)
    conversation = ScriptedConversation(
        intents=[[_CLIMBING_LOG]],
        sport_extractions={
            "gym": GymExtraction.model_validate(
                {
                    "occurred_on": "2026-10-02",
                    "date_source": "assumed_today",
                    "activities": [{"name": message, "sets": 1, "reps": 1}],
                }
            )
        },
    )
    services = reply_services(
        chat,
        drafts=drafts,
        clarifications=cards,
        profile=InMemoryProfile(sports={user_id: sports}),
        conversation=conversation,
        fast_router=_router(jev),
        safety_screen=ScriptedSafetyScreen(pain=pain),
        settlers={
            "gym": ResolveExercises(
                _Names((_BARBELL,)),
                ScriptedPicker(),
                question=conversation.exercise_question,
                limits=ResolutionLimits(near_match=0.75, candidate_floor=0.25, shortlist_size=4),
            )
        },
    )
    stream = await start_reply(user_id, asked.id, timezone="Europe/Warsaw", services=services)
    done = [event async for event in stream][-1]
    assert isinstance(done, ReplyDone)
    return _Reply(done, conversation, list(cards.all_of(user_id)))


# AC 1
@pytest.mark.parametrize(
    ("sports", "router_calls"),
    [(ALL_SPORTS, 0), (_NO_CLIMBING, 1)],
    ids=["climbs", "climbing not in the profile"],
)
async def test_the_eiger_opener_routes_to_climbing(
    sports: tuple[str, ...], router_calls: int
) -> None:
    conversation = ScriptedConversation(intents=[[_CLIMBING_LOG]])

    routing = await _routed(_OPENER, LeaningJev(_CLIMBING), sports, conversation)

    assert (list(routing.intents), routing.sport_choice) == ([_CLIMBING_LOG], ())
    assert routing.plausible_sports == ("climbing",)
    assert len(conversation.routed) == router_calls


# AC 2
@pytest.mark.parametrize("sports", [ALL_SPORTS, _NO_CLIMBING], ids=["climbs", "no climbing"])
@pytest.mark.parametrize(
    ("message", "multi"),
    [(_FIRST_BATCH, 0.05), (_SECOND_BATCH, 0.5)],
    ids=["first batch", "second batch"],
)
async def test_polish_grade_batches_never_reach_gym_matching(
    message: str, multi: float, sports: tuple[str, ...]
) -> None:
    """Jev leaves the second batch, bare grades, to the LLM router whatever the sports."""
    reply = await _reply(message, LeaningJev(_CLIMBING, multi=multi), sports)

    assert [sport for _, sport in reply.conversation.extracted] == ["climbing"]
    assert [draft.sport_id for draft in reply.done.drafts] == ["climbing"]
    assert reply.asked == []


async def test_a_foreign_log_is_not_given_the_conversations_gym_draft() -> None:
    """Gym stays likely enough to be plausible, and the chat's latest draft is a gym one."""
    leaning = {"climbing": 0.6, "gym": 0.38, "cycling": 0.02}

    reply = await _reply(_FIRST_BATCH, LeaningJev(leaning), _NO_CLIMBING, after_gym_draft=True)

    assert len(reply.conversation.routed) == 1
    assert [sport for _, sport in reply.conversation.extracted] == ["climbing"]


# AC 3
@pytest.mark.parametrize("sports", [("climbing", "gym"), _NO_CLIMBING], ids=["climbs", "cycles"])
async def test_a_strength_log_stays_gym_with_every_sport_offered(sports: tuple[str, ...]) -> None:
    jev = LeaningJev({"gym": 0.98, "climbing": 0.01, "cycling": 0.01})
    conversation = ScriptedConversation()

    routing = await _routed("Bench press 3x8 65kg", jev, sports, conversation)

    assert jev.offered == [ALL_SPORTS]
    assert (list(routing.intents), routing.plausible_sports) == ([_GYM_LOG], ("gym",))
    assert conversation.routed == []


async def test_pain_leads_a_log_of_a_foreign_sport() -> None:
    """The safety screen's pain comes before the log the LLM router settled (G3)."""
    reply = await _reply(
        f"{_FIRST_BATCH}, my finger hurts", LeaningJev(_CLIMBING), _NO_CLIMBING, pain=True
    )

    assert reply.done.messages[0].template_id == "chitchat"
    assert [sport for _, sport in reply.conversation.extracted] == ["climbing"]


# AC 4
def test_committed_router_fast_set_holds_the_eiger_fallback_cases() -> None:
    cases = yaml.safe_load(_SMOKE.read_text())["cases"]
    eiger = {
        (case["inputs"]["prompt"], tuple(case["inputs"]["deps"]["athlete_sports"])): (
            case["expected_output"]["intents"]
        )
        for case in cases
        if case["metadata"].get("field") == _EIGER
    }

    climbing = [{"kind": "log_session", "sport": "climbing"}]
    assert len(cases) == 12
    assert eiger == {
        (_OPENER, ALL_SPORTS): climbing,
        (_FIRST_BATCH, ALL_SPORTS): climbing,
        (_SECOND_BATCH, ALL_SPORTS): None,
        (_OPENER, _NO_CLIMBING): None,
    }


# The rule


def test_a_multi_sport_athlete_is_offered_every_described_sport() -> None:
    decision_set = router_fast_set(
        _NO_CLIMBING, loader=DecisionSetLoader(), sport_questions=SPORT_QUESTIONS
    )
    answer = {"multi_request": 0.1, "intent": "chitchat"}

    # The drill question is climbing's own, so an athlete who does not climb is not asked it.
    assert list(decision_set.output_type.model_fields) == ["multi_request", "intent", "sport"]
    for sport in ALL_SPORTS:
        decision_set.output_type.model_validate({**answer, "sport": sport})
    with pytest.raises(ValueError, match="sport"):
        decision_set.output_type.model_validate({**answer, "sport": "rowing"})


async def test_an_unsure_foreign_pick_is_left_to_the_router() -> None:
    """Two own sports stay above the floor, yet neither is offered on a card."""
    jev = LeaningJev({"climbing": 0.4, "gym": 0.3, "cycling": 0.3})
    conversation = ScriptedConversation(intents=[[_CLIMBING_LOG]])

    route = await _router(jev).route(_context(uuid4(), "An hour of it", sports=_NO_CLIMBING))
    routing = await _routed("An hour of it", jev, _NO_CLIMBING, conversation)

    assert route == FastRoute(intents=None, plausible_sports=None)
    assert (len(conversation.routed), routing.sport_choice) == (1, ())


async def test_a_sure_own_drill_beats_an_unsure_foreign_pick() -> None:
    jev = LeaningJev({"cycling": 0.5, "climbing": 0.3, "gym": 0.2}, drill=0.95)

    route = await _router(jev).route(
        _context(uuid4(), "4 min on, 4 min off on the board", sports=("climbing", "gym"))
    )

    assert route == FastRoute(
        intents=[_CLIMBING_LOG], plausible_sports=("climbing",), single_intent="log_session"
    )


async def test_a_profile_request_about_a_foreign_sport_keeps_its_route() -> None:
    jev = LeaningJev({"cycling": 0.98, "climbing": 0.01, "gym": 0.01}, intent="update_profile")

    route = await _router(jev).route(
        _context(uuid4(), "Add cycling to my sports", sports=("climbing", "gym"))
    )

    assert route == FastRoute(
        intents=[Intent(kind="update_profile")],
        plausible_sports=(),
        single_intent="update_profile",
    )


@pytest.mark.parametrize("sport", ["gym", "cycling"])
async def test_one_sport_athletes_are_unchanged(sport: str) -> None:
    """Their sport is theirs without a question, even for a climbing log (B23)."""
    jev = LeaningJev(_CLIMBING)

    route = await _router(jev).route(_context(uuid4(), _FIRST_BATCH, sports=(sport,)))

    assert route == FastRoute(
        intents=[Intent(kind="log_session", sport=sport)],
        plausible_sports=(sport,),
        single_intent="log_session",
    )
    assert jev.offered == []
