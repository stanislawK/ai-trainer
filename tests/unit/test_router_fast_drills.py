"""A sport's own `router_fast` question (B56, ticket #984): a sure climbing drill is filed as
climbing with no sport question. The climbing plugin declares the question; nothing in the fast
path names a sport (ADR-0006)."""

from collections.abc import Mapping
from pathlib import Path
from uuid import uuid4

import pytest
import yaml

from ai_trainer.application.ports.conversation import Routing
from ai_trainer.application.ports.fast_router import FastRoute
from ai_trainer.application.reply import ReplyDone, start_reply
from ai_trainer.application.reply.route import route_message
from ai_trainer.domain.chat import ChatRole
from ai_trainer.domain.conversation import Intent
from ai_trainer.domain.llm_calls import LlmCallOutcome
from ai_trainer.domain.sports.base import SportPlugin
from ai_trainer.domain.sports.registry import SportRegistry, default_sport_registry
from ai_trainer.llm.decisions.loader import DECISIONS_ROOT, DecisionSetLoader
from ai_trainer.llm.router_fast import (
    ROUTER_FAST_ID,
    ROUTER_FAST_VERSION,
    JevFastRouter,
    router_fast_set,
)
from tests.chat_support import (
    FROZEN_NOW,
    InMemoryChatRepository,
    InMemoryProfile,
    ScriptedConversation,
    ScriptedSafetyScreen,
    reply_services,
)
from tests.unit.test_router_fast import SPORT_QUESTIONS, THRESHOLDS, FakeDecisions, _context

_BOARD = "Did 4×4s on the board"  # noqa: RUF001 -- the ticket's own wording
_HANGBOARD = "Hangboard 5 x 10 s on 20 mm"
_CLIMBER_LIFTER = ("climbing", "gym")
_CLIMBING_LOG = Intent(kind="log_session", sport="climbing")
_GYM_LOG = Intent(kind="log_session", sport="gym")


def _jev(
    *,
    drill: float,
    gym: float = 0.68,
    multi: float = 0.05,
    intent: str = "log_session",
    p_intent: float = 0.97,
) -> FakeDecisions:
    """Jev on a board session: its sport split between gym and climbing, as ADR-0020 measured."""
    return FakeDecisions(
        values={"multi_request": multi, "intent": intent, "sport": "gym", "drill": drill},
        probabilities={
            "intent": {intent: p_intent},
            "sport": {"gym": gym, "climbing": 1 - gym},
        },
    )


def _router(
    decisions: FakeDecisions,
    *,
    sport_questions: Mapping[str, str] = SPORT_QUESTIONS,
    loader: DecisionSetLoader | None = None,
) -> JevFastRouter:
    return JevFastRouter(
        decisions, thresholds=THRESHOLDS, sport_questions=sport_questions, loader=loader
    )


async def _route_message(
    message: str, decisions: FakeDecisions, conversation: ScriptedConversation | None = None
) -> Routing:
    services = reply_services(
        InMemoryChatRepository(), conversation=conversation, fast_router=_router(decisions)
    )
    return await route_message(_context(uuid4(), message, sports=_CLIMBER_LIFTER), services)


async def test_route_message_sends_a_sure_drill_to_climbing_without_a_sport_choice() -> None:
    conversation = ScriptedConversation()

    routing = await _route_message(_BOARD, _jev(drill=0.95), conversation)

    assert routing == Routing(
        intents=[_CLIMBING_LOG],
        outcome=LlmCallOutcome.SUCCESS,
        plausible_sports=("climbing",),
    )
    assert routing.sport_choice == ()
    assert conversation.routed == []


async def test_route_message_asks_the_sport_when_the_drill_answer_is_below_its_threshold() -> None:
    routing = await _route_message(_BOARD, _jev(drill=0.79))

    assert routing.sport_choice == ("gym", "climbing")


async def test_a_drill_at_its_threshold_is_climbing() -> None:
    routing = await _route_message(_BOARD, _jev(drill=0.8))

    assert (list(routing.intents), routing.sport_choice) == ([_CLIMBING_LOG], ())


async def test_a_hangboard_log_is_climbing_and_pull_ups_stay_gym() -> None:
    """The hangboard log is climbing even when the sport question leans to gym."""
    hangboard = await _route_message(_HANGBOARD, _jev(drill=0.96, gym=0.79))
    pull_ups = await _route_message("Pull-ups 3x8", _jev(drill=0.03, gym=0.97))

    assert list(hangboard.intents) == [_CLIMBING_LOG]
    assert (list(pull_ups.intents), pull_ups.plausible_sports) == ([_GYM_LOG], ("gym",))


async def test_finger_pain_in_a_drill_log_comes_first() -> None:
    """The screen's pain leads a drill the fast path routed itself (G3)."""
    chat, user_id = InMemoryChatRepository(), uuid4()
    asked = await chat.add(
        user_id,
        await chat.conversation_of(user_id),
        ChatRole.USER,
        f"{_HANGBOARD}, my ring finger hurts",
        FROZEN_NOW,
    )
    conversation = ScriptedConversation()
    services = reply_services(
        chat,
        profile=InMemoryProfile(sports={user_id: _CLIMBER_LIFTER}),
        conversation=conversation,
        fast_router=_router(_jev(drill=0.95)),
        safety_screen=ScriptedSafetyScreen(pain=True),
    )

    stream = await start_reply(user_id, asked.id, timezone="Europe/Warsaw", services=services)
    events = [event async for event in stream]

    done = events[-1]
    assert isinstance(done, ReplyDone)
    assert done.messages[0].template_id == "chitchat"
    assert [sport for _, sport in conversation.extracted] == ["climbing"]


async def test_a_drill_with_pain_is_left_to_the_router() -> None:
    """Several requests win over a sure drill, so the router puts the pain first (G3)."""
    pain_first = [Intent(kind="wellbeing_or_injury"), _CLIMBING_LOG]
    conversation = ScriptedConversation(intents=[pain_first])

    routing = await _route_message(
        f"{_HANGBOARD}, my ring finger hurts", _jev(drill=0.99, multi=0.6), conversation
    )

    assert len(conversation.routed) == 1
    assert list(routing.intents) == pain_first


async def test_a_sure_drill_beside_another_sure_sport_is_left_to_the_router() -> None:
    """Lifts with a drill can score a low P(several): two sure sports mean two logs, and filing
    all of it as climbing would lose the lifts."""
    both = [_GYM_LOG, _CLIMBING_LOG]
    conversation = ScriptedConversation(intents=[both])

    routing = await _route_message(
        "Bench press 3x8 65 kg, squat 3x5 105 kg and 4x4s on the board",
        _jev(drill=0.93, gym=0.8, multi=0.16),
        conversation,
    )

    assert len(conversation.routed) == 1
    assert (list(routing.intents), routing.sport_choice) == (both, ())
    assert set(routing.plausible_sports) == {"climbing", "gym"}


@pytest.mark.parametrize(
    "answer",
    [{"p_intent": 0.79}, {"intent": "unclear", "p_intent": 0.99}],
    ids=["unsure intent", "unclear"],
)
async def test_a_sure_drill_never_overrides_an_unsure_intent(answer: dict[str, object]) -> None:
    decisions = _jev(drill=0.99, **answer)  # type: ignore[arg-type]

    route = await _router(decisions).route(_context(uuid4(), _BOARD, sports=_CLIMBER_LIFTER))

    assert route == FastRoute(intents=None, plausible_sports=None)


async def test_a_sure_drill_changes_nothing_for_an_intent_other_than_a_log() -> None:
    """A question about hangboarding keeps its intent and its sport distribution."""
    decisions = _jev(drill=0.99, intent="ask_training_question")

    route = await _router(decisions).route(
        _context(uuid4(), "How long should I hang?", sports=_CLIMBER_LIFTER)
    )

    assert route == FastRoute(
        intents=[Intent(kind="ask_training_question")],
        plausible_sports=("gym", "climbing"),
        single_intent="ask_training_question",
    )


@pytest.mark.parametrize(
    ("sports", "asked"),
    [
        (("climbing", "gym"), True),
        (("climbing", "gym", "cycling"), True),
        (("gym", "cycling"), False),
        (("climbing",), False),
        ((), False),
    ],
    ids=["climber-lifter", "all three", "does not climb", "only climbs", "no sport"],
)
def test_the_drill_question_is_asked_only_of_a_climber_with_another_sport(
    sports: tuple[str, ...], asked: bool
) -> None:
    decision_set = router_fast_set(
        sports, loader=DecisionSetLoader(), sport_questions=SPORT_QUESTIONS
    )

    assert ("drill" in decision_set.output_type.model_fields) is asked


@pytest.mark.parametrize("version", [1, 2, 3])
def test_a_version_without_sport_questions_still_loads_for_comparison(version: int) -> None:
    decision_set = router_fast_set(
        _CLIMBER_LIFTER,
        loader=DecisionSetLoader(),
        sport_questions=SPORT_QUESTIONS,
        version=version,
    )

    assert list(decision_set.output_type.model_fields) == ["multi_request", "intent", "sport"]


def test_every_question_a_sport_declares_is_a_probability_in_the_active_set() -> None:
    path = DECISIONS_ROOT / ROUTER_FAST_ID / f"v{ROUTER_FAST_VERSION}.en.yaml"
    questions = yaml.safe_load(path.read_text())["questions"]

    assert default_sport_registry().sure_log_questions() == {"drill": "climbing"}
    for question in SPORT_QUESTIONS:
        assert questions[question]["kind"] == "probability"


def _made_up_sports(root: Path) -> tuple[SportRegistry, DecisionSetLoader]:
    """Rowing and darts, each with a question of its own, in a set only this test has."""
    registry = SportRegistry(
        [
            SportPlugin(id="rowing", label_key="r", icon="route", sure_log_question="on_the_water"),
            SportPlugin(id="darts", label_key="d", icon="route", sure_log_question="at_the_oche"),
            SportPlugin(id="chess", label_key="c", icon="route"),
        ]
    )
    source = DECISIONS_ROOT / ROUTER_FAST_ID / f"v{ROUTER_FAST_VERSION}.en.yaml"
    data = yaml.safe_load(source.read_text())
    del data["questions"]["drill"]
    data["questions"]["sport"]["options"] = {plugin.id: plugin.id for plugin in registry.all()}
    for name in registry.sure_log_questions():
        data["questions"][name] = {"kind": "probability", "question": name}
    (root / ROUTER_FAST_ID).mkdir()
    (root / ROUTER_FAST_ID / source.name).write_text(yaml.safe_dump(data, sort_keys=False))
    return registry, DecisionSetLoader(root=root)


@pytest.mark.parametrize(
    ("answers", "routed_to"),
    [
        ({"on_the_water": 0.9, "at_the_oche": 0.1}, "rowing"),
        ({"on_the_water": 0.1, "at_the_oche": 0.9}, "darts"),
        # Two sports can't both own one log, so neither answer applies.
        ({"on_the_water": 0.9, "at_the_oche": 0.9}, None),
    ],
    ids=["one sure", "the other sure", "both sure"],
)
async def test_any_sport_may_declare_a_question_of_its_own(
    tmp_path: Path, answers: dict[str, float], routed_to: str | None
) -> None:
    registry, loader = _made_up_sports(tmp_path)
    decisions = FakeDecisions(
        values={"multi_request": 0.02, "intent": "log_session", "sport": "chess", **answers},
        probabilities={
            "intent": {"log_session": 0.97},
            "sport": {"chess": 0.4, "rowing": 0.3, "darts": 0.3},
        },
    )
    router = _router(decisions, sport_questions=registry.sure_log_questions(), loader=loader)

    route = await router.route(
        _context(uuid4(), "An hour of it", sports=("rowing", "darts", "chess"))
    )

    if routed_to is None:
        assert route.intents is None
        assert route.plausible_sports == ("chess", "rowing", "darts")
    else:
        assert route.intents == [Intent(kind="log_session", sport=routed_to)]
        assert route.plausible_sports == (routed_to,)
