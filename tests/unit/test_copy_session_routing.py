"""Unit tests for routing and copy-session wiring of past-session copy requests and
open-card correction follow-ups (ticket #954)."""

from collections.abc import Sequence
from datetime import UTC, date, datetime
from uuid import UUID, uuid4

import pytest

from ai_trainer.application.gym_copy import GymPastSessionCopier
from ai_trainer.application.ports.conversation import ReplyContext
from ai_trainer.application.reply.copy_session import copy_past_session
from ai_trainer.application.reply.extract import extract
from ai_trainer.application.reply.route import route_message
from ai_trainer.application.reply.shared import reply_context
from ai_trainer.application.reply.turn import start_reply
from ai_trainer.domain.chat import ChatRole
from ai_trainer.domain.clarification import (
    BAND_PURPOSE,
    COPY_SESSION_PURPOSE,
    EXERCISE_PURPOSE,
    READING_PURPOSE,
    SAME_SESSION_PURPOSE,
    SPORT_PURPOSE,
    ChoiceOption,
    Clarification,
    ClarificationResolvedError,
    ClarificationStatus,
    StoredClarification,
)
from ai_trainer.domain.conversation import Intent
from ai_trainer.domain.history import StoredGymSession
from ai_trainer.domain.sports.gym.names import GYM_SPORT_ID
from ai_trainer.domain.sports.gym.payload import Exercise, GymSet, Load
from ai_trainer.domain.sports.registry import default_sport_registry
from ai_trainer.domain.training import SESSION_COPIED_TEMPLATE_ID, SessionSpan
from ai_trainer.llm.router import ACTIVE_ROUTER_VERSION, router_output_type
from tests.chat_support import (
    NOT_YET_TEXT,
    InMemoryChatRepository,
    InMemoryClarificationRepository,
    ScriptedConversation,
    ScriptedFastRouter,
    ScriptedSafetyScreen,
    reply_services,
)

_NOW = datetime(2026, 12, 26, 10, 0, tzinfo=UTC)
_NOV_6 = date(2026, 11, 6)
_YESTERDAY = date(2026, 12, 25)


class _InMemoryGymReader:
    def __init__(self, sessions: Sequence[tuple[UUID, StoredGymSession]] = ()) -> None:
        self._sessions = list(sessions)

    async def list_sessions(self, user_id: UUID) -> Sequence[StoredGymSession]:
        return [s for owner, s in self._sessions if owner == user_id]

    async def get_session(self, user_id: UUID, session_id: UUID) -> StoredGymSession | None:
        return next(
            (s for owner, s in self._sessions if owner == user_id and s.span.id == session_id),
            None,
        )

    async def list_sessions_in_range(
        self, user_id: UUID, *, start_date: date, end_date: date
    ) -> Sequence[StoredGymSession]:
        return [
            s
            for owner, s in self._sessions
            if owner == user_id and start_date <= s.span.occurred_on <= end_date
        ]


class _FixedClockAt:
    def __init__(self, now: datetime) -> None:
        self._now = now

    def now(self) -> datetime:
        return self._now


def _stored_session(
    *,
    occurred_on: date,
    logged_at: datetime,
    exercises: tuple[Exercise, ...],
) -> StoredGymSession:
    return StoredGymSession(
        span=SessionSpan(
            id=uuid4(),
            occurred_on=occurred_on,
            first_logged_at=logged_at,
            last_logged_at=logged_at,
        ),
        updated_at=logged_at,
        exercises=exercises,
        labels={},
        duration_min=50,
        rpe=8,
    )


def _upper_body_session() -> StoredGymSession:
    return _stored_session(
        occurred_on=_NOV_6,
        logged_at=datetime(2026, 11, 6, 17, 0, tzinfo=UTC),
        exercises=(
            Exercise(
                name_as_typed="Upper body Bench Press",
                measure="load_reps",
                sets=[GymSet(reps=6, load=Load(original="50kg", value=50.0, unit="kg", kg=50.0))],
            ),
            Exercise(name_as_typed="Pull-ups", measure="reps", sets=[GymSet(reps=8)]),
        ),
    )


def _legs_session() -> StoredGymSession:
    return _stored_session(
        occurred_on=_NOV_6,
        logged_at=datetime(2026, 11, 6, 8, 0, tzinfo=UTC),
        exercises=(
            Exercise(name_as_typed="Squat", measure="reps", sets=[GymSet(reps=5)]),
            Exercise(name_as_typed="RDL", measure="reps", sets=[GymSet(reps=8)]),
        ),
    )


async def _collect_reply(user_id: UUID, message_id: UUID, services: object) -> list[object]:
    stream = await start_reply(
        user_id,
        message_id,
        timezone="Europe/Warsaw",
        services=services,  # type: ignore[arg-type]
    )
    return [event async for event in stream]


@pytest.mark.parametrize(
    ("fast_router", "expect_llm_router"),
    [
        pytest.param(
            ScriptedFastRouter(
                intents=[Intent(kind="log_session", sport=GYM_SPORT_ID)],
                plausible_sports=(GYM_SPORT_ID,),
            ),
            False,
            id="fast-router-matches-log-session",
        ),
        pytest.param(
            ScriptedFastRouter(
                intents=None,
                single_intent="log_session",
                plausible_sports=("gym", "climbing"),
            ),
            True,
            id="fast-router-declines-with-split-sport",
        ),
        pytest.param(
            ScriptedFastRouter(intents=[Intent(kind="edit_session")], plausible_sports=()),
            True,
            id="fast-router-misclassifies-as-edit-session",
        ),
    ],
)
async def test_copy_request_reaches_copy_past_session_when_fast_router_matches_or_declines(
    fast_router: ScriptedFastRouter, expect_llm_router: bool
) -> None:
    """AC1: turn 1 reaches copy_past_session with source_date=2026-11-06 and target_date=yesterday
    whether fast_router matches log_session or declines/misroutes."""
    user_id = uuid4()
    chat = InMemoryChatRepository()
    chat.conversations.clock = _FixedClockAt(_NOW)
    conv_id = (await chat.conversations.create(user_id, "Gym", _NOW)).id
    msg = await chat.add(
        user_id,
        conv_id,
        ChatRole.USER,
        "For yesterday I would like to log the same session like on 6.11",
        _NOW,
    )
    source = _upper_body_session()
    conversation = ScriptedConversation(intents=[[Intent(kind="log_session", sport=GYM_SPORT_ID)]])
    services = reply_services(
        chat,
        conversation=conversation,
        fast_router=fast_router,
        clock=_FixedClockAt(_NOW),
        copiers={GYM_SPORT_ID: GymPastSessionCopier(_InMemoryGymReader([(user_id, source)]))},
    )

    events = await _collect_reply(user_id, msg.id, services)

    done = events[-1]
    assert len(done.drafts) == 1  # type: ignore[attr-defined]
    [draft] = done.drafts  # type: ignore[attr-defined]
    assert draft.template_id == SESSION_COPIED_TEMPLATE_ID
    assert draft.draft.copied_from == _NOV_6
    assert draft.draft.occurred_on == _YESTERDAY
    assert draft.draft.date_source == "relative"
    assert bool(conversation.routed) is expect_llm_router
    assert conversation.extracted == []


async def test_open_card_correction_redirects_to_copy_past_session_instead_of_not_yet() -> None:
    """AC2: turn 2 after an open choice card bypasses fast_router, passes
    has_open_clarification=True to the LLM router, and delegates to copy_past_session instead of
    returning `not_yet`."""
    user_id = uuid4()
    chat = InMemoryChatRepository()
    chat.conversations.clock = _FixedClockAt(_NOW)
    conv_id = (await chat.conversations.create(user_id, "Gym", _NOW)).id
    turn1 = await chat.add(
        user_id,
        conv_id,
        ChatRole.USER,
        "For yesterday I would like to log the same session like on 6.11",
        _NOW,
    )
    await chat.add(
        user_id,
        conv_id,
        ChatRole.ASSISTANT,
        "Which did you mean?",
        datetime(2026, 12, 26, 10, 0, 1, tzinfo=UTC),
    )
    clarifications = InMemoryClarificationRepository()
    await clarifications.add(
        user_id,
        conv_id,
        turn1.id,
        COPY_SESSION_PURPOSE,
        Clarification(
            question="Which did you mean?",
            options=(
                ChoiceOption(id=str(uuid4()), copy_key="copy_session_option"),
                ChoiceOption(id=str(uuid4()), copy_key="copy_session_option"),
            ),
            pending="log_session",
            sport=GYM_SPORT_ID,
        ),
        created_at=_NOW,
    )
    turn2 = await chat.add(
        user_id,
        conv_id,
        ChatRole.USER,
        "Not those - upper body excercises from 6th of November!",
        datetime(2026, 12, 26, 10, 1, tzinfo=UTC),
    )
    # Even if fast_router would return edit_session (not_yet), open card skips fast_router.
    fast_router = ScriptedFastRouter(intents=[Intent(kind="edit_session")], plausible_sports=())
    conversation = ScriptedConversation(intents=[[Intent(kind="log_session", sport=GYM_SPORT_ID)]])
    upper = _upper_body_session()
    legs = _legs_session()
    services = reply_services(
        chat,
        clarifications=clarifications,
        conversation=conversation,
        fast_router=fast_router,
        clock=_FixedClockAt(datetime(2026, 12, 26, 10, 1, tzinfo=UTC)),
        copiers={
            GYM_SPORT_ID: GymPastSessionCopier(
                _InMemoryGymReader([(user_id, legs), (user_id, upper)])
            )
        },
    )

    events = await _collect_reply(user_id, turn2.id, services)

    done = events[-1]
    assert fast_router.routed == []
    assert len(conversation.routed) == 1
    assert conversation.routed[0].has_open_clarification is True
    assert all(m.text != NOT_YET_TEXT for m in done.messages)  # type: ignore[attr-defined]
    assert len(done.drafts) == 1  # type: ignore[attr-defined]
    [draft] = done.drafts  # type: ignore[attr-defined]
    assert draft.template_id == SESSION_COPIED_TEMPLATE_ID
    assert draft.draft.copied_from == _NOV_6
    assert draft.draft.occurred_on == _YESTERDAY
    assert draft.draft.date_source == "relative"
    # Turn 1's superseded copy_session card is abandoned so it cannot create a duplicate draft.
    cards = await clarifications.list_shown(user_id, conv_id)
    assert len(cards) == 1
    assert cards[0].status == "abandoned"


def test_intent_and_router_schema_stay_lean_without_date_slots() -> None:
    """AC3: Intent and router output schema stay lean without date or filter slots (ADR-0026)."""
    assert tuple(Intent.model_fields) == ("kind", "sport")
    schema = router_output_type(
        default_sport_registry(), version=ACTIVE_ROUTER_VERSION
    ).model_json_schema()
    intent_props = list(schema["$defs"]["Intent"]["properties"])
    assert intent_props == ["kind", "sport", "span", "confidence"]


async def test_unrelated_plan_request_returns_not_yet_and_pain_prioritizes_wellbeing_first() -> (
    None
):
    """AC4: unrelated unsupported requests still return not_yet, and pain/injury mentions still
    prioritize wellbeing_or_injury first."""
    user_id = uuid4()
    chat = InMemoryChatRepository()
    chat.conversations.clock = _FixedClockAt(_NOW)
    conv_id = (await chat.conversations.create(user_id, "Gym", _NOW)).id

    plan_msg = await chat.add(user_id, conv_id, ChatRole.USER, "plan my next month", _NOW)
    plan_conv = ScriptedConversation(intents=[[Intent(kind="request_plan")]])
    plan_services = reply_services(
        chat,
        conversation=plan_conv,
        clock=_FixedClockAt(_NOW),
    )
    plan_events = await _collect_reply(user_id, plan_msg.id, plan_services)
    plan_done = plan_events[-1]
    assert [m.text for m in plan_done.messages] == [NOT_YET_TEXT]  # type: ignore[attr-defined]

    pain_msg = await chat.add(
        user_id,
        conv_id,
        ChatRole.USER,
        "My shoulder hurts, log the same session like on 6.11",
        datetime(2026, 12, 26, 10, 2, tzinfo=UTC),
    )
    pain_conv = ScriptedConversation(
        intents=[[Intent(kind="log_session", sport=GYM_SPORT_ID)]],
        chunks=["Take care of your shoulder."],
    )
    pain_services = reply_services(
        chat,
        conversation=pain_conv,
        safety_screen=ScriptedSafetyScreen(pain=True),
        clock=_FixedClockAt(datetime(2026, 12, 26, 10, 2, tzinfo=UTC)),
        copiers={
            GYM_SPORT_ID: GymPastSessionCopier(
                _InMemoryGymReader([(user_id, _upper_body_session())])
            )
        },
    )
    pain_events = await _collect_reply(user_id, pain_msg.id, pain_services)
    pain_done = pain_events[-1]
    assert pain_done.messages[0].text == "Take care of your shoulder."  # type: ignore[attr-defined]
    assert len(pain_done.drafts) == 1  # type: ignore[attr-defined]


async def test_copy_past_session_filter_hint_keeps_all_candidates_when_none_match() -> None:
    """When filter_hint matches no candidate summary, copy_past_session keeps all candidates and
    shows the choice card with filter_hint recorded in Clarification.context."""
    user_id = uuid4()
    chat = InMemoryChatRepository()
    conv_id = await chat.start(user_id)
    first = _stored_session(
        occurred_on=_NOV_6,
        logged_at=datetime(2026, 11, 6, 8, 0, tzinfo=UTC),
        exercises=(Exercise(name_as_typed="Bench press", measure="reps", sets=[GymSet(reps=5)]),),
    )
    second = _stored_session(
        occurred_on=_NOV_6,
        logged_at=datetime(2026, 11, 6, 17, 0, tzinfo=UTC),
        exercises=(Exercise(name_as_typed="Squat", measure="reps", sets=[GymSet(reps=5)]),),
    )
    services = reply_services(
        chat,
        copiers={
            GYM_SPORT_ID: GymPastSessionCopier(
                _InMemoryGymReader([(user_id, first), (user_id, second)])
            )
        },
    )
    ctx = ReplyContext(
        user_id=user_id,
        conversation_id=conv_id,
        message="Not those - upper body excercises from 6th of November!",
        history=(),
        athlete_sports=(GYM_SPORT_ID,),
        goals=(),
        now=_NOW,
        timezone="Europe/Warsaw",
    )

    answer = await copy_past_session(
        ctx,
        sport_id=GYM_SPORT_ID,
        source_date=_NOV_6,
        target_date=_YESTERDAY,
        date_source="relative",
        filter_hint="upper body",
        services=services,
    )

    assert answer.draft is None
    assert answer.question is not None
    assert len(answer.question.options) == 2
    assert answer.question.context["filter_hint"] == "upper body"


async def test_copy_past_session_narrows_by_fourth_exercise_and_polish_diacritics() -> None:
    """Narrowing searches all exercise names (beyond the 3-item summary) and folds Polish
    diacritics."""
    user_id = uuid4()
    chat = InMemoryChatRepository()
    conv_id = await chat.start(user_id)
    four_exercises = _stored_session(
        occurred_on=_NOV_6,
        logged_at=datetime(2026, 11, 6, 17, 0, tzinfo=UTC),
        exercises=(
            Exercise(name_as_typed="Bench press", measure="reps", sets=[GymSet(reps=6)]),
            Exercise(name_as_typed="Pull-ups", measure="reps", sets=[GymSet(reps=8)]),
            Exercise(name_as_typed="Rows", measure="reps", sets=[GymSet(reps=10)]),
            Exercise(name_as_typed="Góra facepull", measure="reps", sets=[GymSet(reps=12)]),
        ),
    )
    legs = _legs_session()
    services = reply_services(
        chat,
        copiers={
            GYM_SPORT_ID: GymPastSessionCopier(
                _InMemoryGymReader([(user_id, legs), (user_id, four_exercises)])
            )
        },
    )
    ctx = ReplyContext(
        user_id=user_id,
        conversation_id=conv_id,
        message="Nie te - gora facepull z 6 listopada",
        history=(),
        athlete_sports=(GYM_SPORT_ID,),
        goals=(),
        now=_NOW,
        timezone="Europe/Warsaw",
    )

    answer = await copy_past_session(
        ctx,
        sport_id=GYM_SPORT_ID,
        source_date=_NOV_6,
        target_date=_YESTERDAY,
        date_source="relative",
        filter_hint="gora facepull",
        services=services,
    )

    assert answer.draft is not None
    assert answer.question is None
    assert answer.draft[1].copied_from == _NOV_6


async def test_reply_context_sets_has_open_clarification_only_when_open_exists() -> None:
    user_id = uuid4()
    chat = InMemoryChatRepository()
    chat.conversations.clock = _FixedClockAt(_NOW)
    conv_id = (await chat.conversations.create(user_id, "Gym", _NOW)).id
    msg = await chat.add(user_id, conv_id, ChatRole.USER, "hello", _NOW)
    clarifications = InMemoryClarificationRepository()
    services = reply_services(chat, clarifications=clarifications, clock=_FixedClockAt(_NOW))

    ctx_none = await reply_context(user_id, msg, "Europe/Warsaw", services)
    assert ctx_none.has_open_clarification is False

    q = await clarifications.add(
        user_id,
        conv_id,
        msg.id,
        COPY_SESSION_PURPOSE,
        Clarification(
            question="Which?",
            options=(
                ChoiceOption(id="a", copy_key="copy_session_option"),
                ChoiceOption(id="b", copy_key="copy_session_option"),
            ),
            pending="log_session",
            sport=GYM_SPORT_ID,
        ),
        created_at=_NOW,
    )
    ctx_open = await reply_context(user_id, msg, "Europe/Warsaw", services)
    assert ctx_open.has_open_clarification is True

    await clarifications.resolve(user_id, q.id, "answered", option_ids=["a"], resolved_at=_NOW)
    ctx_closed = await reply_context(user_id, msg, "Europe/Warsaw", services)
    assert ctx_closed.has_open_clarification is False
    assert ctx_closed.open_copy_target is None


@pytest.mark.parametrize(
    "purpose",
    [BAND_PURPOSE, EXERCISE_PURPOSE, SAME_SESSION_PURPOSE, SPORT_PURPOSE],
)
async def test_reply_context_ignores_non_copy_open_clarification_purposes(purpose: str) -> None:
    """Non-blocking band cards, draft-card questions, and sport cards must not set
    has_open_clarification or hijack Jev fast-routing."""
    user_id = uuid4()
    chat = InMemoryChatRepository()
    chat.conversations.clock = _FixedClockAt(_NOW)
    conv_id = (await chat.conversations.create(user_id, "Gym", _NOW)).id
    msg = await chat.add(user_id, conv_id, ChatRole.USER, "Yesterday I rode 40 km", _NOW)
    clarifications = InMemoryClarificationRepository()
    await clarifications.add(
        user_id,
        conv_id,
        msg.id,
        purpose,
        Clarification(
            question="Which?",
            options=(
                ChoiceOption(id="a", copy_key="copy_session_option"),
                ChoiceOption(id="b", copy_key="copy_session_option"),
            ),
            pending="log_session",
            sport=GYM_SPORT_ID,
        ),
        created_at=_NOW,
    )
    services = reply_services(chat, clarifications=clarifications, clock=_FixedClockAt(_NOW))

    ctx = await reply_context(user_id, msg, "Europe/Warsaw", services)
    assert ctx.has_open_clarification is False
    assert ctx.open_copy_target is None


async def test_reply_context_reads_open_copy_target_and_skips_malformed_context() -> None:
    user_id = uuid4()
    chat = InMemoryChatRepository()
    chat.conversations.clock = _FixedClockAt(_NOW)
    conv_id = (await chat.conversations.create(user_id, "Gym", _NOW)).id
    msg = await chat.add(user_id, conv_id, ChatRole.USER, "Not those", _NOW)
    clarifications = InMemoryClarificationRepository()
    services = reply_services(chat, clarifications=clarifications, clock=_FixedClockAt(_NOW))

    await clarifications.add(
        user_id,
        conv_id,
        msg.id,
        COPY_SESSION_PURPOSE,
        Clarification(
            question="Which?",
            options=(
                ChoiceOption(id="a", copy_key="copy_session_option"),
                ChoiceOption(id="b", copy_key="copy_session_option"),
            ),
            pending="log_session",
            sport=GYM_SPORT_ID,
            context={"target_date": _YESTERDAY.isoformat(), "date_source": "relative"},
        ),
        created_at=_NOW,
    )
    # Add malformed cards after it to exercise every validation branch in _open_copy_target.
    for bad_ctx in (
        {"target_date": 123, "date_source": "relative"},
        {"target_date": _YESTERDAY.isoformat(), "date_source": "bogus"},
        {"target_date": "not-a-date", "date_source": "relative"},
    ):
        await clarifications.add(
            user_id,
            conv_id,
            msg.id,
            COPY_SESSION_PURPOSE,
            Clarification(
                question="Which?",
                options=(
                    ChoiceOption(id="a", copy_key="copy_session_option"),
                    ChoiceOption(id="b", copy_key="copy_session_option"),
                ),
                pending="log_session",
                sport=GYM_SPORT_ID,
                context=bad_ctx,  # type: ignore[arg-type]
            ),
            created_at=_NOW,
        )

    ctx = await reply_context(user_id, msg, "Europe/Warsaw", services)
    assert ctx.has_open_clarification is True
    assert ctx.has_open_copy_card is True
    assert ctx.open_copy_target == (_YESTERDAY, "relative")


async def test_open_reading_card_sets_router_flag_but_not_copy_card_flag() -> None:
    """An open READING_PURPOSE card informs the router but does not set has_open_copy_card,
    so a unit-less log like 'I went climbing on 25.12' is not hijacked into copy_past_session."""
    user_id = uuid4()
    chat = InMemoryChatRepository()
    chat.conversations.clock = _FixedClockAt(_NOW)
    conv_id = (await chat.conversations.create(user_id, "Climbing", _NOW)).id
    msg = await chat.add(user_id, conv_id, ChatRole.USER, "I went climbing on 25.12", _NOW)
    clarifications = InMemoryClarificationRepository()
    await clarifications.add(
        user_id,
        conv_id,
        msg.id,
        READING_PURPOSE,
        Clarification(
            question="Which did you mean?",
            options=(
                ChoiceOption(id="a", copy_key="boulder"),
                ChoiceOption(id="b", copy_key="route"),
            ),
            pending="log_session",
            sport="climbing",
        ),
        created_at=_NOW,
    )
    conversation = ScriptedConversation()
    services = reply_services(
        chat, clarifications=clarifications, conversation=conversation, clock=_FixedClockAt(_NOW)
    )

    ctx = await reply_context(user_id, msg, "Europe/Warsaw", services)
    assert ctx.has_open_clarification is True
    assert ctx.has_open_copy_card is False
    await extract(ctx, "climbing", services)
    assert len(conversation.extracted) == 1


async def test_replacing_open_copy_card_abandons_prior_and_tolerates_resolved_race() -> None:
    """Saving a replacement multi-candidate copy_session card keeps the new card open, abandons
    the prior open copy_session card, and tolerates ClarificationResolvedError on concurrent tap."""
    user_id = uuid4()
    chat = InMemoryChatRepository()
    chat.conversations.clock = _FixedClockAt(_NOW)
    conv_id = (await chat.conversations.create(user_id, "Gym", _NOW)).id
    turn1 = await chat.add(user_id, conv_id, ChatRole.USER, "copy 6.11", _NOW)
    clarifications = InMemoryClarificationRepository()
    prior_1 = await clarifications.add(
        user_id,
        conv_id,
        turn1.id,
        COPY_SESSION_PURPOSE,
        Clarification(
            question="Which?",
            options=(
                ChoiceOption(id="a", copy_key="copy_session_option"),
                ChoiceOption(id="b", copy_key="copy_session_option"),
            ),
            pending="log_session",
            sport=GYM_SPORT_ID,
        ),
        created_at=_NOW,
    )
    prior_2 = await clarifications.add(
        user_id,
        conv_id,
        turn1.id,
        COPY_SESSION_PURPOSE,
        Clarification(
            question="Which?",
            options=(
                ChoiceOption(id="c", copy_key="copy_session_option"),
                ChoiceOption(id="d", copy_key="copy_session_option"),
            ),
            pending="log_session",
            sport=GYM_SPORT_ID,
        ),
        created_at=_NOW,
    )
    orig_resolve = clarifications.resolve

    async def racing_resolve(
        user_id: UUID,
        clarification_id: UUID,
        status: ClarificationStatus,
        *,
        option_ids: Sequence[str] | None,
        resolved_at: datetime,
    ) -> StoredClarification:
        if clarification_id == prior_1.id:
            raise ClarificationResolvedError(clarification_id)
        return await orig_resolve(
            user_id,
            clarification_id,
            status,
            option_ids=option_ids,
            resolved_at=resolved_at,
        )

    clarifications.resolve = racing_resolve  # type: ignore[method-assign]
    turn2 = await chat.add(
        user_id,
        conv_id,
        ChatRole.USER,
        "Not those - arms from 6th of November!",
        datetime(2026, 12, 26, 10, 1, tzinfo=UTC),
    )
    first = _stored_session(
        occurred_on=_NOV_6,
        logged_at=datetime(2026, 11, 6, 8, 0, tzinfo=UTC),
        exercises=(Exercise(name_as_typed="Bench press", measure="reps", sets=[GymSet(reps=5)]),),
    )
    second = _stored_session(
        occurred_on=_NOV_6,
        logged_at=datetime(2026, 11, 6, 17, 0, tzinfo=UTC),
        exercises=(Exercise(name_as_typed="Squat", measure="reps", sets=[GymSet(reps=5)]),),
    )
    conversation = ScriptedConversation(intents=[[Intent(kind="log_session", sport=GYM_SPORT_ID)]])
    services = reply_services(
        chat,
        clarifications=clarifications,
        conversation=conversation,
        clock=_FixedClockAt(datetime(2026, 12, 26, 10, 1, tzinfo=UTC)),
        copiers={
            GYM_SPORT_ID: GymPastSessionCopier(
                _InMemoryGymReader([(user_id, first), (user_id, second)])
            )
        },
    )

    events = await _collect_reply(user_id, turn2.id, services)
    done = events[-1]
    assert len(done.clarifications) == 1  # type: ignore[attr-defined]
    new_card = done.clarifications[0]  # type: ignore[attr-defined]
    all_cards = {c.id: c for c in await clarifications.list_shown(user_id, conv_id)}
    assert all_cards[new_card.id].status == "open"
    assert all_cards[prior_2.id].status == "abandoned"


async def test_open_copy_card_does_not_hijack_non_copier_sport_date_log() -> None:
    """When a gym copy_session card is open, a unit-less climbing log with a date preposition
    must run normal climbing extraction rather than returning copy_session_gym_only."""
    user_id = uuid4()
    chat = InMemoryChatRepository()
    conv_id = await chat.start(user_id)
    conversation = ScriptedConversation()
    services = reply_services(
        chat,
        conversation=conversation,
        copiers={GYM_SPORT_ID: GymPastSessionCopier(_InMemoryGymReader())},
    )
    ctx = ReplyContext(
        user_id=user_id,
        conversation_id=conv_id,
        message="I went climbing on 25.12",
        history=(),
        athlete_sports=(GYM_SPORT_ID, "climbing"),
        goals=(),
        now=_NOW,
        timezone="Europe/Warsaw",
        has_open_clarification=True,
        has_open_copy_card=True,
    )

    await extract(ctx, "climbing", services)

    assert len(conversation.extracted) == 1


async def test_copy_request_skips_conversation_sport_even_with_recent_other_sport_draft() -> None:
    """When Jev declines a copy request with split plausible_sports and a recent non-gym draft
    sits inside the merge window, route_message skips _conversation_sport and calls the router."""
    from ai_trainer.domain.training import SessionDraft

    user_id = uuid4()
    chat = InMemoryChatRepository()
    chat.conversations.clock = _FixedClockAt(_NOW)
    conv_id = (await chat.conversations.create(user_id, "Mixed", _NOW)).id
    prior_msg = await chat.add(
        user_id, conv_id, ChatRole.USER, "Rode 20km", datetime(2026, 12, 26, 9, 50, tzinfo=UTC)
    )
    conversation = ScriptedConversation(intents=[[Intent(kind="log_session", sport=GYM_SPORT_ID)]])
    fast_router = ScriptedFastRouter(
        intents=None,
        single_intent="log_session",
        plausible_sports=("cycling", GYM_SPORT_ID),
    )
    services = reply_services(
        chat,
        conversation=conversation,
        fast_router=fast_router,
        clock=_FixedClockAt(_NOW),
    )
    await services.drafts.add(
        user_id,
        conv_id,
        prior_msg.id,
        "cycling",
        SessionDraft(
            occurred_on=date(2026, 12, 26),
            date_source="assumed_today",
            timezone="Europe/Warsaw",
            payload={},
        ),
        payload_version=1,
        created_at=datetime(2026, 12, 26, 9, 50, tzinfo=UTC),
    )
    ctx = ReplyContext(
        user_id=user_id,
        conversation_id=conv_id,
        message="Copy my gym session from 6.11",
        history=(prior_msg,),
        athlete_sports=("cycling", GYM_SPORT_ID),
        goals=(),
        now=_NOW,
        timezone="Europe/Warsaw",
    )

    routing = await route_message(ctx, services)

    assert len(conversation.routed) == 1
    assert list(routing.intents) == [Intent(kind="log_session", sport=GYM_SPORT_ID)]


async def test_extract_skips_copy_detection_when_resumed_with_choice_answer() -> None:
    """When extract() is resumed with an explicit ChoiceOption answer, it runs normal extraction."""
    user_id = uuid4()
    chat = InMemoryChatRepository()
    conv_id = await chat.start(user_id)
    conversation = ScriptedConversation()
    services = reply_services(chat, conversation=conversation)
    ctx = ReplyContext(
        user_id=user_id,
        conversation_id=conv_id,
        message="copy my gym session from 6.11",
        history=(),
        athlete_sports=("climbing",),
        goals=(),
        now=_NOW,
        timezone="Europe/Warsaw",
    )

    await extract(
        ctx,
        "climbing",
        services,
        answer=ChoiceOption(id="boulder", copy_key="boulder"),
    )

    assert len(conversation.extracted) == 1
    assert conversation.extract_options[0][1] == ("boulder",)


async def test_extract_skips_copy_detection_when_may_ask_is_false() -> None:
    """Callers requiring a draft (change_draft_sport, retry_draft) pass may_ask=False and must
    not be hijacked into copy_past_session (which can return draft=None)."""
    user_id = uuid4()
    chat = InMemoryChatRepository()
    conv_id = await chat.start(user_id)
    conversation = ScriptedConversation()
    services = reply_services(chat, conversation=conversation)
    ctx = ReplyContext(
        user_id=user_id,
        conversation_id=conv_id,
        message="copy my gym session from 6.11",
        history=(),
        athlete_sports=(GYM_SPORT_ID,),
        goals=(),
        now=_NOW,
        timezone="Europe/Warsaw",
    )

    answer = await extract(ctx, GYM_SPORT_ID, services, may_ask=False)

    assert len(conversation.extracted) == 1
    assert answer.draft is not None  # type: ignore[union-attr]


async def test_route_message_direct_llm_when_open_clarification_carries_logged_sports() -> None:
    user_id = uuid4()
    chat = InMemoryChatRepository()
    conv_id = await chat.start(user_id)
    fast_router = ScriptedFastRouter(intents=[Intent(kind="edit_session")], plausible_sports=())
    conversation = ScriptedConversation(intents=[[Intent(kind="log_session", sport=GYM_SPORT_ID)]])
    services = reply_services(chat, conversation=conversation, fast_router=fast_router)
    ctx = ReplyContext(
        user_id=user_id,
        conversation_id=conv_id,
        message="Not those - upper body excercises from 6th of November!",
        history=(),
        athlete_sports=(GYM_SPORT_ID, "climbing"),
        goals=(),
        now=_NOW,
        timezone="Europe/Warsaw",
        has_open_clarification=True,
    )

    routing = await route_message(ctx, services)

    assert fast_router.routed == []
    assert list(routing.intents) == [Intent(kind="log_session", sport=GYM_SPORT_ID)]
    assert routing.plausible_sports == (GYM_SPORT_ID,)


async def test_answer_copy_session_builds_copied_draft_when_option_picked() -> None:
    from ai_trainer.application.reply.clarification import (
        ClarificationAnswered,
        answer_clarification,
    )
    from ai_trainer.domain.clarification import COPY_SESSION_OPTION_COPY_KEY

    user_id = uuid4()
    chat = InMemoryChatRepository()
    chat.conversations.clock = _FixedClockAt(_NOW)
    conv_id = (await chat.conversations.create(user_id, "Gym", _NOW)).id
    msg = await chat.add(user_id, conv_id, ChatRole.USER, "copy 6.11", _NOW)
    upper = _upper_body_session()
    legs = _legs_session()
    clarifications = InMemoryClarificationRepository()
    services = reply_services(
        chat,
        clarifications=clarifications,
        clock=_FixedClockAt(_NOW),
        copiers={
            GYM_SPORT_ID: GymPastSessionCopier(
                _InMemoryGymReader([(user_id, upper), (user_id, legs)])
            )
        },
    )
    q = await clarifications.add(
        user_id,
        conv_id,
        msg.id,
        COPY_SESSION_PURPOSE,
        Clarification(
            question="Which?",
            options=(
                ChoiceOption(id=str(upper.span.id), copy_key=COPY_SESSION_OPTION_COPY_KEY),
                ChoiceOption(id=str(legs.span.id), copy_key=COPY_SESSION_OPTION_COPY_KEY),
            ),
            pending="log_session",
            sport=GYM_SPORT_ID,
            context={
                "source_date": _NOV_6.isoformat(),
                "target_date": _YESTERDAY.isoformat(),
                "date_source": "relative",
            },
        ),
        created_at=_NOW,
    )

    answered = await answer_clarification(
        user_id, q.id, [str(upper.span.id)], timezone="Europe/Warsaw", services=services
    )

    assert isinstance(answered, ClarificationAnswered)
    assert len(answered.reply.drafts) == 1
    assert answered.reply.drafts[0].template_id == SESSION_COPIED_TEMPLATE_ID
    assert answered.reply.drafts[0].draft.occurred_on == _YESTERDAY
