"""Unit tests for resolving open single-select choice cards and pending gym drafts from typed
chat replies (ticket #956, ADR-0015, ADR-0021, ADR-0022, G3, G14)."""

from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

import pytest

from ai_trainer.application.feedback import FeedbackRecorder
from ai_trainer.application.gym_copy import GymPastSessionCopier
from ai_trainer.application.reply.chat_resolution import resolve_open_turn
from ai_trainer.application.reply.shared import ReplyDone, ReplyFailed
from ai_trainer.application.reply.turn import start_reply
from ai_trainer.domain.chat import ChatRole
from ai_trainer.domain.clarification import (
    BAND_PURPOSE,
    COPY_SESSION_OPTION_COPY_KEY,
    COPY_SESSION_PURPOSE,
    DRAFT_FILTERED_TEMPLATE_ID,
    EXERCISE_PURPOSE,
    NOT_A_MACHINE_PURPOSE,
    OPEN_CARD_CLARIFY_TEMPLATE_ID,
    SAME_SESSION_PURPOSE,
    ChoiceOption,
    Clarification,
    ClarificationResolvedError,
    StoredClarification,
)
from ai_trainer.domain.conversation import LOG_KIND, Intent
from ai_trainer.domain.feedback import FeedbackKind
from ai_trainer.domain.history import StoredGymSession
from ai_trainer.domain.open_card_reply import (
    ChoiceAmbiguous,
    ChoiceMatched,
    ChoiceNoMatch,
    DraftFilterAllExcluded,
    DraftFilterAmbiguous,
    DraftFilterCommand,
    DraftFilterResolved,
    DraftFilterUnmatched,
    is_card_rejection,
    match_draft_activities,
    match_single_choice,
    parse_draft_filter,
)
from ai_trainer.domain.sports.gym.names import GYM_SPORT_ID
from ai_trainer.domain.sports.gym.payload import (
    GYM_PAYLOAD_VERSION,
    Exercise,
    GymPayload,
    GymSet,
    Load,
)
from ai_trainer.domain.training import DraftConfirmedError, SessionDraft, SessionSpan, StoredDraft
from tests.chat_support import (
    FROZEN_NOW,
    FixedClock,
    InMemoryChatRepository,
    InMemoryClarificationRepository,
    InMemoryDraftRepository,
    ScriptedConversation,
    ScriptedSafetyScreen,
    reply_services,
)
from tests.feedback_support import InMemoryFeedbackEvents

_NOV_6 = date(2026, 11, 6)
_TZ = "Europe/Warsaw"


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


def _six_exercise_payload() -> GymPayload:
    return GymPayload(
        activities=[
            Exercise(
                name_as_typed="Bench press",
                measure="load_reps",
                sets=[GymSet(reps=6, load=Load(original="50kg", value=50.0, unit="kg", kg=50.0))]
                * 4,
            ),
            Exercise(
                name_as_typed="Pull-ups",
                measure="reps",
                sets=[GymSet(reps=8)] * 4,
            ),
            Exercise(
                name_as_typed="Face pull",
                measure="load_reps",
                sets=[GymSet(reps=12, load=Load(original="12kg", value=12.0, unit="kg", kg=12.0))]
                * 3,
            ),
            Exercise(
                name_as_typed="Lateral raise",
                measure="load_reps",
                sets=[GymSet(reps=12, load=Load(original="6kg", value=6.0, unit="kg", kg=6.0))] * 3,
            ),
            Exercise(
                name_as_typed="Tricep extension",
                measure="load_reps",
                sets=[GymSet(reps=10, load=Load(original="14kg", value=14.0, unit="kg", kg=14.0))]
                * 3,
            ),
            Exercise(
                name_as_typed="Incline dumbbell curl",
                measure="load_reps",
                sets=[GymSet(reps=10, load=Load(original="10kg", value=10.0, unit="kg", kg=10.0))]
                * 3,
            ),
        ]
    )


def _stored_session(session_id: UUID, logged_at: datetime, payload: GymPayload) -> StoredGymSession:
    return StoredGymSession(
        span=SessionSpan(
            id=session_id,
            occurred_on=_NOV_6,
            first_logged_at=logged_at,
            last_logged_at=logged_at,
        ),
        updated_at=logged_at,
        exercises=tuple(payload.activities),
        labels={},
        duration_min=55,
        rpe=8,
    )


async def _run_turn(
    user_id: UUID,
    conversation_id: UUID,
    text: str,
    *,
    services: object,
) -> ReplyDone | ReplyFailed:
    from ai_trainer.application.reply.shared import ReplyServices

    assert isinstance(services, ReplyServices)
    msg = await services.chat.add(user_id, conversation_id, ChatRole.USER, text, FROZEN_NOW)
    stream = await start_reply(user_id, msg.id, timezone=_TZ, services=services)
    last: ReplyDone | ReplyFailed | None = None
    async for event in stream:
        if isinstance(event, (ReplyDone, ReplyFailed)):
            last = event
    assert last is not None
    return last


async def _seed_pending_gym_draft(
    user_id: UUID,
    conversation_id: UUID,
    chat: InMemoryChatRepository,
    drafts: InMemoryDraftRepository,
    *,
    payload: GymPayload | None = None,
) -> StoredDraft:
    msg = await chat.add(user_id, conversation_id, ChatRole.USER, "copy 6 Nov", FROZEN_NOW)
    active_payload = payload or _six_exercise_payload()
    return await drafts.add(
        user_id,
        conversation_id,
        msg.id,
        GYM_SPORT_ID,
        SessionDraft(
            occurred_on=_NOV_6,
            date_source="stated",
            timezone=_TZ,
            started_at=datetime(2026, 11, 6, 17, 0, tzinfo=UTC),
            duration_min=55,
            rpe=8,
            feeling="strong",
            notes="good session",
            copied_from=_NOV_6,
            outdoors=False,
            payload=active_payload.model_dump(mode="json"),
        ),
        payload_version=GYM_PAYLOAD_VERSION,
        created_at=FROZEN_NOW,
    )


async def _seed_copy_card(
    user_id: UUID,
    conversation_id: UUID,
    chat: InMemoryChatRepository,
    clarifications: InMemoryClarificationRepository,
    *,
    morning_id: UUID,
    evening_id: UUID,
) -> StoredClarification:
    msg = await chat.add(
        user_id,
        conversation_id,
        ChatRole.USER,
        "For yesterday I would like to log the same session like on 6.11",
        FROZEN_NOW,
    )
    return await clarifications.add(
        user_id,
        conversation_id,
        msg.id,
        COPY_SESSION_PURPOSE,
        Clarification(
            question="Which of your sessions from that day should I copy?",
            options=(
                ChoiceOption(
                    id=str(morning_id),
                    copy_key=COPY_SESSION_OPTION_COPY_KEY,
                    params={"time": "08:30", "summary": "RDL"},
                ),
                ChoiceOption(
                    id=str(evening_id),
                    copy_key=COPY_SESSION_OPTION_COPY_KEY,
                    params={"time": "18:15", "summary": "Bench press"},
                ),
            ),
            allow_free_text=True,
            pending=LOG_KIND,
            sport=GYM_SPORT_ID,
            context={
                "source_date": _NOV_6.isoformat(),
                "target_date": "2026-10-01",
                "date_source": "relative",
            },
        ),
        created_at=FROZEN_NOW,
    )


# AC1: Open single-select card resolved by typed exercise name and by time-of-day.
@pytest.mark.parametrize(
    ("typed_reply", "expected_target"),
    [
        ("RDL", "morning"),
        ("the evening one", "evening"),
        ("wieczorna", "evening"),
        ("1", "morning"),
        ("second", "evening"),
        ("18:15", "evening"),
    ],
    ids=["exercise", "evening_en", "evening_pl", "ordinal_num", "ordinal_word", "explicit_time"],
)
async def test_single_choice_card_resolves_by_exercise_and_time_of_day(
    typed_reply: str, expected_target: str
) -> None:
    user_id = uuid4()
    chat = InMemoryChatRepository()
    conversation_id = await chat.start(user_id)
    clarifications = InMemoryClarificationRepository()
    drafts = InMemoryDraftRepository()
    morning_id, evening_id = uuid4(), uuid4()
    morning_payload = GymPayload(
        activities=[
            Exercise(
                name_as_typed="RDL",
                measure="load_reps",
                sets=[GymSet(reps=10, load=Load(original="50kg", value=50.0, unit="kg", kg=50.0))],
            )
        ]
    )
    evening_payload = GymPayload(
        activities=[
            Exercise(
                name_as_typed="Bench press",
                measure="load_reps",
                sets=[GymSet(reps=6, load=Load(original="60kg", value=60.0, unit="kg", kg=60.0))],
            )
        ]
    )
    reader = _InMemoryGymReader(
        [
            (
                user_id,
                _stored_session(
                    morning_id, datetime(2026, 11, 6, 7, 30, tzinfo=UTC), morning_payload
                ),
            ),
            (
                user_id,
                _stored_session(
                    evening_id, datetime(2026, 11, 6, 17, 15, tzinfo=UTC), evening_payload
                ),
            ),
        ]
    )
    conversation = ScriptedConversation()
    services = reply_services(
        chat,
        drafts=drafts,
        clarifications=clarifications,
        conversation=conversation,
        copiers={GYM_SPORT_ID: GymPastSessionCopier(reader)},
    )
    card = await _seed_copy_card(
        user_id, conversation_id, chat, clarifications, morning_id=morning_id, evening_id=evening_id
    )

    result = await _run_turn(user_id, conversation_id, typed_reply, services=services)

    assert isinstance(result, ReplyDone)
    assert not conversation.routed
    updated_card = await clarifications.get(user_id, card.id)
    expected_id = str(morning_id if expected_target == "morning" else evening_id)
    assert updated_card.status == "answered"
    assert updated_card.answer_option_ids == (expected_id,)
    assert len(result.drafts) == 1
    assert result.drafts[0].status == "pending"
    parsed = GymPayload.model_validate(result.drafts[0].draft.payload)
    expected_name = "RDL" if expected_target == "morning" else "Bench press"
    assert parsed.activities[0].name_as_typed == expected_name


# AC2: Keep-only filter updates pending gym draft without saving/confirming.
async def test_pending_draft_keep_only_updates_without_saving() -> None:
    user_id = uuid4()
    chat = InMemoryChatRepository()
    conversation_id = await chat.start(user_id)
    drafts = InMemoryDraftRepository()
    conversation = ScriptedConversation()
    services = reply_services(chat, drafts=drafts, conversation=conversation)
    stored = await _seed_pending_gym_draft(user_id, conversation_id, chat, drafts)

    result = await _run_turn(
        user_id, conversation_id, "log bench press and pull ups only", services=services
    )

    assert isinstance(result, ReplyDone)
    assert not conversation.routed
    assert result.messages[0].template_id == DRAFT_FILTERED_TEMPLATE_ID
    assert len(result.drafts) == 1
    updated = await drafts.get(user_id, stored.id)
    assert updated.status == "pending"
    assert updated.session_id is None
    assert updated.draft.occurred_on == _NOV_6
    assert updated.draft.date_source == "stated"
    assert updated.draft.timezone == _TZ
    assert updated.draft.duration_min == 55
    assert updated.draft.rpe == 8
    assert updated.draft.feeling == "strong"
    assert updated.draft.notes == "good session"
    assert updated.draft.copied_from == _NOV_6
    parsed = GymPayload.model_validate(updated.draft.payload)
    assert [ex.name_as_typed for ex in parsed.activities] == ["Bench press", "Pull-ups"]


# AC3: Exclude filter removes only named exercise and keeps the other 5 intact.
async def test_pending_draft_without_removes_only_named_exercise() -> None:
    user_id = uuid4()
    chat = InMemoryChatRepository()
    conversation_id = await chat.start(user_id)
    drafts = InMemoryDraftRepository()
    conversation = ScriptedConversation()
    services = reply_services(chat, drafts=drafts, conversation=conversation)
    original_payload = _six_exercise_payload()
    stored = await _seed_pending_gym_draft(
        user_id, conversation_id, chat, drafts, payload=original_payload
    )

    result = await _run_turn(user_id, conversation_id, "without face pull", services=services)

    assert isinstance(result, ReplyDone)
    assert not conversation.routed
    assert result.messages[0].template_id == DRAFT_FILTERED_TEMPLATE_ID
    updated = await drafts.get(user_id, stored.id)
    assert updated.status == "pending"
    parsed = GymPayload.model_validate(updated.draft.payload)
    assert len(parsed.activities) == 5
    assert parsed.activities == [
        ex for ex in original_payload.activities if ex.name_as_typed != "Face pull"
    ]


# AC4: Explicit rejection hands off to #954 copy routing rather than forcing a match.
async def test_rejection_phrasing_hands_off_to_copy_routing() -> None:
    user_id = uuid4()
    chat = InMemoryChatRepository()
    conversation_id = await chat.start(user_id)
    clarifications = InMemoryClarificationRepository()
    morning_id, evening_id = uuid4(), uuid4()
    conversation = ScriptedConversation(intents=[[Intent(kind="log_session", sport=GYM_SPORT_ID)]])
    services = reply_services(chat, clarifications=clarifications, conversation=conversation)
    card = await _seed_copy_card(
        user_id, conversation_id, chat, clarifications, morning_id=morning_id, evening_id=evening_id
    )

    await _run_turn(
        user_id,
        conversation_id,
        "Not those - upper body exercises from 6th of November!",
        services=services,
    )

    assert len(conversation.routed) == 1
    assert conversation.routed[0].has_open_clarification is True
    assert (await clarifications.get(user_id, card.id)).status == "open"


# AC5: Unmatched/ambiguous reply leaves open card/draft unchanged and asks clearly.
async def test_unmatched_or_ambiguous_reply_keeps_card_and_draft_unchanged() -> None:
    user_id = uuid4()
    chat = InMemoryChatRepository()
    conversation_id = await chat.start(user_id)
    clarifications = InMemoryClarificationRepository()
    drafts = InMemoryDraftRepository()
    morning_id, evening_id = uuid4(), uuid4()
    conversation = ScriptedConversation()
    services = reply_services(
        chat, drafts=drafts, clarifications=clarifications, conversation=conversation
    )
    card = await _seed_copy_card(
        user_id, conversation_id, chat, clarifications, morning_id=morning_id, evening_id=evening_id
    )

    card_reply = await _run_turn(user_id, conversation_id, "Overhead press", services=services)

    assert isinstance(card_reply, ReplyDone)
    assert card_reply.messages[0].template_id == OPEN_CARD_CLARIFY_TEMPLATE_ID
    assert (await clarifications.get(user_id, card.id)).status == "open"

    # Close card so we test the pending draft unmatched/all-excluded path.
    await clarifications.resolve(
        user_id, card.id, "abandoned", option_ids=None, resolved_at=FROZEN_NOW
    )
    stored = await _seed_pending_gym_draft(user_id, conversation_id, chat, drafts)

    draft_reply = await _run_turn(
        user_id, conversation_id, "without Bulgarian split squat", services=services
    )

    assert isinstance(draft_reply, ReplyDone)
    assert draft_reply.messages[0].template_id == OPEN_CARD_CLARIFY_TEMPLATE_ID
    unchanged = await drafts.get(user_id, stored.id)
    assert unchanged.draft.payload == stored.draft.payload

    # Ambiguous spelling match through start_reply leaves draft unchanged and asks clearly.
    ambig_payload = GymPayload(
        activities=[
            _six_exercise_payload().activities[0],
            _six_exercise_payload()
            .activities[0]
            .model_copy(update={"name_as_typed": "Overhead press"}),
        ]
    )
    ambig_draft = await _seed_pending_gym_draft(
        user_id, conversation_id, chat, drafts, payload=ambig_payload
    )
    ambig_reply = await _run_turn(user_id, conversation_id, "without press", services=services)
    assert isinstance(ambig_reply, ReplyDone)
    assert ambig_reply.messages[0].template_id == OPEN_CARD_CLARIFY_TEMPLATE_ID
    assert (await drafts.get(user_id, ambig_draft.id)).draft.payload == ambig_draft.draft.payload


# ADR-0021: New conversation never sees another thread's open card or draft.
async def test_new_conversation_never_sees_previous_threads_open_card() -> None:
    user_id = uuid4()
    chat = InMemoryChatRepository()
    conv_a = await chat.start(user_id, title="Thread A")
    conv_b = await chat.start(user_id, title="Thread B")
    clarifications = InMemoryClarificationRepository()
    conversation = ScriptedConversation(intents=[[Intent(kind="chitchat")]])
    services = reply_services(chat, clarifications=clarifications, conversation=conversation)
    card = await _seed_copy_card(
        user_id, conv_a, chat, clarifications, morning_id=uuid4(), evening_id=uuid4()
    )

    await _run_turn(user_id, conv_b, "the evening one", services=services)

    assert len(conversation.routed) == 1
    assert (await clarifications.get(user_id, card.id)).status == "open"


# G3 safety screening: pain message always bypasses open-card resolution.
async def test_pain_message_bypasses_open_card_resolution() -> None:
    user_id = uuid4()
    chat = InMemoryChatRepository()
    conversation_id = await chat.start(user_id)
    clarifications = InMemoryClarificationRepository()
    conversation = ScriptedConversation(intents=[[Intent(kind="wellbeing_or_injury")]])
    safety_screen = ScriptedSafetyScreen(pain=True)
    services = reply_services(
        chat,
        clarifications=clarifications,
        conversation=conversation,
        safety_screen=safety_screen,
    )
    card = await _seed_copy_card(
        user_id, conversation_id, chat, clarifications, morning_id=uuid4(), evening_id=uuid4()
    )

    await _run_turn(user_id, conversation_id, "RDL hurt my back", services=services)

    assert len(conversation.routed) == 1
    assert (await clarifications.get(user_id, card.id)).status == "open"


# Non-blocking (`band`) and card-embedded (`same_session`, `exercise`) are ignored.
@pytest.mark.parametrize("purpose", [BAND_PURPOSE, SAME_SESSION_PURPOSE, EXERCISE_PURPOSE])
async def test_non_blocking_and_card_embedded_purposes_are_ignored(purpose: str) -> None:
    user_id = uuid4()
    chat = InMemoryChatRepository()
    conversation_id = await chat.start(user_id)
    clarifications = InMemoryClarificationRepository()
    conversation = ScriptedConversation(intents=[[Intent(kind="chitchat")]])
    services = reply_services(chat, clarifications=clarifications, conversation=conversation)
    msg = await chat.add(user_id, conversation_id, ChatRole.USER, "seed", FROZEN_NOW)
    card = await clarifications.add(
        user_id,
        conversation_id,
        msg.id,
        purpose,
        Clarification(
            question="Pick one",
            options=(
                ChoiceOption(id="a", copy_key="opt_a", params={"summary": "RDL"}),
                ChoiceOption(id="b", copy_key="opt_b", params={"summary": "Squat"}),
            ),
            pending=LOG_KIND,
        ),
        created_at=FROZEN_NOW,
    )

    await _run_turn(user_id, conversation_id, "RDL", services=services)

    assert len(conversation.routed) == 1
    assert (await clarifications.get(user_id, card.id)).status == "open"


# Pure domain helper coverage: rejection, choice matching, filter parsing & matching.
def test_domain_helpers_edge_cases() -> None:
    assert is_card_rejection("Not those - upper body!")
    assert is_card_rejection("nie te, inna sesja")
    assert not is_card_rejection("the evening one")

    clar = Clarification(
        question="Which?",
        options=(
            ChoiceOption(id="opt-a", copy_key="k", params={"time": "09:00", "summary": "Bench A"}),
            ChoiceOption(id="opt-b", copy_key="k", params={"time": "10:30", "summary": "Bench B"}),
        ),
        pending=LOG_KIND,
    )
    assert match_single_choice("opt-a", clar) == ChoiceMatched("opt-a")
    assert match_single_choice("morning", clar) == ChoiceAmbiguous()
    assert match_single_choice("Bench", clar) == ChoiceAmbiguous()
    assert match_single_choice("Deadlift", clar) == ChoiceNoMatch()
    assert match_single_choice("first", clar) == ChoiceMatched("opt-a")

    multi = clar.model_copy(update={"mode": "multi"})
    assert match_single_choice("opt-a", multi) == ChoiceNoMatch()

    assert parse_draft_filter("how are you doing") is None
    assert parse_draft_filter("bez face pull oraz lateral raise") == DraftFilterCommand(
        mode="exclude", items=("face pull", "lateral raise")
    )
    assert parse_draft_filter("tylko bench press") == DraftFilterCommand(
        mode="keep_only", items=("bench press",)
    )

    names = (("Bench press",), ("Incline bench",), ("Face pull",))
    assert match_draft_activities(
        DraftFilterCommand(mode="exclude", items=("face pull",)), names
    ) == DraftFilterResolved(frozenset({2}))
    assert match_draft_activities(
        DraftFilterCommand(mode="exclude", items=("bench",)), names
    ) == DraftFilterAmbiguous("bench")
    assert match_draft_activities(
        DraftFilterCommand(mode="exclude", items=("squat",)), names
    ) == DraftFilterUnmatched("squat")
    assert (
        match_draft_activities(
            DraftFilterCommand(mode="exclude", items=("bench press", "incline bench", "face pull")),
            names,
        )
        == DraftFilterAllExcluded()
    )
    assert match_draft_activities(
        DraftFilterCommand(mode="exclude", items=("",)), names
    ) == DraftFilterUnmatched("")
    assert match_draft_activities(
        DraftFilterCommand(mode="exclude", items=("rdl",)), (("RDL",), ("RDL",))
    ) == DraftFilterAmbiguous("rdl")
    assert match_single_choice("   ", clar) == ChoiceNoMatch()
    assert match_single_choice("the one", clar) == ChoiceNoMatch()
    assert match_single_choice("last", clar) == ChoiceMatched("opt-b")
    assert match_single_choice("19:00", clar) == ChoiceNoMatch()
    no_time = Clarification(
        question="Which?",
        options=(
            ChoiceOption(id="x", copy_key="k", params={}),
            ChoiceOption(id="y", copy_key="k", params={}),
        ),
        pending=LOG_KIND,
    )
    assert match_single_choice("evening", no_time) == ChoiceNoMatch()
    assert parse_draft_filter("   ") is None


async def test_chat_resolution_direct_edge_cases() -> None:
    from ai_trainer.application.reply.chat_resolution import resolve_open_turn
    from ai_trainer.domain.clarification import READING_PURPOSE
    from ai_trainer.domain.llm_calls import LlmCallOutcome

    user_id = uuid4()
    chat = InMemoryChatRepository()
    conversation_id = await chat.start(user_id)
    clarifications = InMemoryClarificationRepository()
    drafts = InMemoryDraftRepository()
    conversation = ScriptedConversation(extract_outcomes=[LlmCallOutcome.ERROR])
    services = reply_services(
        chat, drafts=drafts, clarifications=clarifications, conversation=conversation
    )

    msg = await chat.add(user_id, conversation_id, ChatRole.USER, "not those", FROZEN_NOW)
    assert await resolve_open_turn(user_id, msg, timezone=_TZ, services=services) is None

    plain_msg = await chat.add(user_id, conversation_id, ChatRole.USER, "hello", FROZEN_NOW)
    assert await resolve_open_turn(user_id, plain_msg, timezone=_TZ, services=services) is None

    # Confirmed draft is skipped by `_latest_filterable_draft`.
    stored = await _seed_pending_gym_draft(user_id, conversation_id, chat, drafts)
    drafts.set_status(stored.id, "confirmed")
    assert await resolve_open_turn(user_id, plain_msg, timezone=_TZ, services=services) is None

    # Pending draft with non-filter text falls through to normal routing.
    await _seed_pending_gym_draft(user_id, conversation_id, chat, drafts)
    assert await resolve_open_turn(user_id, plain_msg, timezone=_TZ, services=services) is None

    # Unmatched draft filter returns `open_card_clarify` without modifying the draft.
    bad_filter = await chat.add(
        user_id, conversation_id, ChatRole.USER, "without deadlift", FROZEN_NOW
    )
    unmatched = await resolve_open_turn(user_id, bad_filter, timezone=_TZ, services=services)
    assert isinstance(unmatched, ReplyDone)
    assert unmatched.messages[0].template_id == OPEN_CARD_CLARIFY_TEMPLATE_ID

    # Failed resumed extraction propagates `ReplyFailed`.
    seed_msg = await chat.add(user_id, conversation_id, ChatRole.USER, "3 6a", FROZEN_NOW)
    await clarifications.add(
        user_id,
        conversation_id,
        seed_msg.id,
        READING_PURPOSE,
        Clarification(
            question="Which?",
            options=(
                ChoiceOption(id="opt1", copy_key="k", params={"summary": "RDL"}),
                ChoiceOption(id="opt2", copy_key="k", params={"summary": "Squat"}),
            ),
            pending=LOG_KIND,
            sport=GYM_SPORT_ID,
        ),
        created_at=FROZEN_NOW,
    )
    pick_msg = await chat.add(user_id, conversation_id, ChatRole.USER, "RDL", FROZEN_NOW)
    failed = await resolve_open_turn(user_id, pick_msg, timezone=_TZ, services=services)
    assert isinstance(failed, ReplyFailed)


async def test_review_fix_matching_and_fallthrough_guards() -> None:
    # AC1: two morning options narrowed by exercise token; exact-match priority; label & sport ID.
    morning_rdl = ChoiceOption(
        id=str(uuid4()), copy_key="copy_session_option", params={"time": "08:30", "summary": "RDL"}
    )
    morning_bench = ChoiceOption(
        id=str(uuid4()),
        copy_key="copy_session_option",
        params={"time": "10:15", "summary": "Bench press"},
    )
    morning_card = Clarification(
        question="Which session?",
        options=(morning_rdl, morning_bench),
        pending="log_session",
        sport=GYM_SPORT_ID,
    )
    assert match_single_choice("morning RDL", morning_card) == ChoiceMatched(morning_rdl.id)

    bench_card = Clarification(
        question="Which?",
        options=(
            ChoiceOption(id="b1", copy_key="k", params={"summary": "Bench press"}),
            ChoiceOption(id="b2", copy_key="k", params={"summary": "Incline bench press"}),
        ),
        pending="log_session",
    )
    assert match_single_choice("Bench press", bench_card) == ChoiceMatched("b1")

    machine_card = Clarification(
        question="Which machine?",
        options=(
            ChoiceOption(
                id=str(uuid4()), copy_key="gym_machine_candidate", params={"label": "Leg press"}
            ),
            ChoiceOption(
                id=str(uuid4()), copy_key="gym_machine_candidate", params={"label": "Hack squat"}
            ),
        ),
        pending="log_session",
    )
    assert match_single_choice("leg press", machine_card) == ChoiceMatched(
        machine_card.options[0].id
    )

    sport_card = Clarification(
        question="Which sport?",
        options=(
            ChoiceOption(id="gym", copy_key="sport_gym"),
            ChoiceOption(id="climbing", copy_key="sport_climbing"),
        ),
        pending="log_session",
    )
    assert match_single_choice("the gym one", sport_card) == ChoiceMatched("gym")

    # Word-boundary & stop-word hygiene: no substring hits like "row" in "narrow"
    # or "in" in "incline".
    names = (("Narrow grip bench",), ("Barbell row",), ("Incline curl",))
    row_cmd = parse_draft_filter("without row")
    assert row_cmd is not None
    assert match_draft_activities(row_cmd, names) == DraftFilterResolved(frozenset({1}))
    stop_cmd = parse_draft_filter("without in")
    assert stop_cmd is not None
    assert match_draft_activities(stop_cmd, names) == DraftFilterUnmatched("in")
    the_cmd = parse_draft_filter("without the barbell row please")
    assert the_cmd is not None
    assert match_draft_activities(the_cmd, names) == DraftFilterResolved(frozenset({1}))

    # Conversational lead-in and explicit exercise specs never hijack routing.
    assert parse_draft_filter("just wanted to ask how my bench is going") is None
    assert parse_draft_filter("just squats 5x5 100kg") is None
    assert parse_draft_filter("tylko 3 6A bouldery") is None
    assert parse_draft_filter("only bench press?") is None


async def test_resumed_copy_card_attaches_reply_and_draft_to_m2() -> None:
    user_id = uuid4()
    chat = InMemoryChatRepository()
    conversation_id = await chat.start(user_id)
    clarifications = InMemoryClarificationRepository()
    drafts = InMemoryDraftRepository()
    morning_id, evening_id = uuid4(), uuid4()
    reader = _InMemoryGymReader(
        sessions=[
            (
                user_id,
                _stored_session(
                    morning_id,
                    datetime(2026, 11, 6, 8, 30, tzinfo=UTC),
                    _six_exercise_payload(),
                ),
            ),
            (
                user_id,
                _stored_session(
                    evening_id,
                    datetime(2026, 11, 6, 18, 30, tzinfo=UTC),
                    _six_exercise_payload(),
                ),
            ),
        ]
    )
    services = reply_services(
        chat,
        drafts=drafts,
        clarifications=clarifications,
        copiers={GYM_SPORT_ID: GymPastSessionCopier(reader)},
    )
    await _seed_copy_card(
        user_id, conversation_id, chat, clarifications, morning_id=morning_id, evening_id=evening_id
    )
    m2 = await chat.add(
        user_id,
        conversation_id,
        ChatRole.USER,
        "the evening one",
        FROZEN_NOW + timedelta(seconds=5),
    )
    result = await resolve_open_turn(user_id, m2, timezone="Europe/Warsaw", services=services)
    assert isinstance(result, ReplyDone)
    assert await chat.list_replies(user_id, m2)
    assert result.drafts
    assert result.drafts[0].message_id == m2.id


@pytest.mark.parametrize("text", ["what do you mean?", "copy the 5 Nov session"])
async def test_a_question_or_a_new_copy_request_falls_through_an_open_card(text: str) -> None:
    user_id = uuid4()
    chat = InMemoryChatRepository()
    conversation_id = await chat.start(user_id)
    clarifications = InMemoryClarificationRepository()
    services = reply_services(chat, clarifications=clarifications)
    card = await _seed_copy_card(
        user_id, conversation_id, chat, clarifications, morning_id=uuid4(), evening_id=uuid4()
    )
    message = await chat.add(user_id, conversation_id, ChatRole.USER, text, FROZEN_NOW)

    assert await resolve_open_turn(user_id, message, timezone=_TZ, services=services) is None
    assert (await clarifications.get(user_id, card.id)).status == "open"


async def test_a_typed_reply_to_a_photo_that_is_no_machine_answers_with_the_fixed_reply() -> None:
    user_id = uuid4()
    chat = InMemoryChatRepository()
    conversation_id = await chat.start(user_id)
    clarifications = InMemoryClarificationRepository()
    services = reply_services(chat, clarifications=clarifications)
    message = await chat.add(user_id, conversation_id, ChatRole.USER, "type it", FROZEN_NOW)
    card = await clarifications.add(
        user_id,
        conversation_id,
        message.id,
        NOT_A_MACHINE_PURPOSE,
        Clarification(
            question="What is it?",
            options=(ChoiceOption(id="type it", copy_key="k"),),
            pending=LOG_KIND,
        ),
        created_at=FROZEN_NOW,
    )

    result = await resolve_open_turn(user_id, message, timezone=_TZ, services=services)

    assert isinstance(result, ReplyDone)
    assert [reply.template_id for reply in result.messages] == ["not_a_machine_question"]
    assert (await clarifications.get(user_id, card.id)).status == "answered"


class _TappedMeanwhile(InMemoryClarificationRepository):
    """The card's own tap closes the question just before the typed reply does."""

    async def get(self, user_id: UUID, clarification_id: UUID) -> StoredClarification:
        raise ClarificationResolvedError(clarification_id)


async def test_a_card_tapped_meanwhile_falls_through() -> None:
    user_id = uuid4()
    chat = InMemoryChatRepository()
    conversation_id = await chat.start(user_id)
    clarifications = _TappedMeanwhile()
    services = reply_services(chat, clarifications=clarifications)
    await _seed_copy_card(
        user_id, conversation_id, chat, clarifications, morning_id=uuid4(), evening_id=uuid4()
    )
    message = await chat.add(user_id, conversation_id, ChatRole.USER, "evening", FROZEN_NOW)

    assert await resolve_open_turn(user_id, message, timezone=_TZ, services=services) is None


class _ConfirmedMeanwhile(InMemoryDraftRepository):
    async def update(
        self, user_id: UUID, draft_id: UUID, draft: SessionDraft, *, payload_version: int
    ) -> StoredDraft:
        raise DraftConfirmedError(draft_id)


async def test_a_filter_on_a_draft_confirmed_meanwhile_falls_through() -> None:
    user_id = uuid4()
    chat = InMemoryChatRepository()
    conversation_id = await chat.start(user_id)
    drafts = _ConfirmedMeanwhile()
    services = reply_services(chat, drafts=drafts)
    await _seed_pending_gym_draft(user_id, conversation_id, chat, drafts)
    message = await chat.add(
        user_id, conversation_id, ChatRole.USER, "without face pull", FROZEN_NOW
    )

    assert await resolve_open_turn(user_id, message, timezone=_TZ, services=services) is None


async def test_a_filter_on_a_payload_that_no_longer_reads_falls_through() -> None:
    user_id = uuid4()
    chat = InMemoryChatRepository()
    conversation_id = await chat.start(user_id)
    drafts = InMemoryDraftRepository()
    services = reply_services(chat, drafts=drafts)
    stored = await _seed_pending_gym_draft(user_id, conversation_id, chat, drafts)
    broken = stored.draft.model_copy(update={"payload": {"activities": "unreadable"}})
    await drafts.update(user_id, stored.id, broken, payload_version=GYM_PAYLOAD_VERSION)
    message = await chat.add(
        user_id, conversation_id, ChatRole.USER, "without face pull", FROZEN_NOW
    )

    assert await resolve_open_turn(user_id, message, timezone=_TZ, services=services) is None


async def test_a_typed_filter_records_the_edit_as_feedback() -> None:
    user_id = uuid4()
    chat = InMemoryChatRepository()
    conversation_id = await chat.start(user_id)
    drafts = InMemoryDraftRepository()
    events = InMemoryFeedbackEvents()
    services = reply_services(
        chat, drafts=drafts, feedback=FeedbackRecorder(events, clock=FixedClock())
    )
    stored = await _seed_pending_gym_draft(user_id, conversation_id, chat, drafts)

    await _run_turn(user_id, conversation_id, "without face pull", services=services)

    [event] = events.events
    assert (event.kind, event.draft_id) == (FeedbackKind.DRAFT_EDITED, stored.id)
