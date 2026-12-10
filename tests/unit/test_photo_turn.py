"""Unit tests for machine photo chat turn helpers (PRD-0014 B47, ADR-0037, #686)."""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

import pytest

from ai_trainer.application.chat import (
    MAX_MESSAGE_LENGTH,
    PHOTO_MESSAGE_LABEL,
    ConversationNotFoundError,
    MessageTooLongError,
    format_photo_message,
    is_photo_message,
    send_photo_message,
)
from ai_trainer.application.machine_photos import (
    AcceptedPhoto,
    CachedMachineReading,
    PendingPhotoStore,
)
from ai_trainer.application.machine_resolution import (
    MachineChoice,
    MachineDrafted,
    MachineResolution,
)
from ai_trainer.application.ports.conversation import ReplyContext
from ai_trainer.application.ports.llm_gateway import ImageInput
from ai_trainer.application.reply import (
    PART_BREAK,
    ReplyChunk,
    ReplyDone,
    ReplyFailed,
    start_reply,
)
from ai_trainer.application.reply.extract import fill_empty_photo_draft
from ai_trainer.application.reply.photo_fill import try_fill_photo_draft
from ai_trainer.application.reply.photo_turn import format_machine_reading, run_photo_turn
from ai_trainer.application.reply.route import route_photo_message
from ai_trainer.domain.chat import ChatRole
from ai_trainer.domain.clarification import (
    MACHINE_CANDIDATE_COPY_KEY,
    MACHINE_PURPOSE,
    NOT_A_MACHINE_PURPOSE,
    SAME_SESSION_PURPOSE,
    TYPE_EXERCISE_COPY_KEY,
    ChoiceOption,
    Clarification,
)
from ai_trainer.domain.conversation import LOG_KIND, Intent
from ai_trainer.domain.llm_calls import LlmCallOutcome
from ai_trainer.domain.sports.gym.extraction import (
    ExtractedExercise,
    ExtractedLoad,
    GymExtraction,
)
from ai_trainer.domain.sports.gym.machines import MachineReadFailed, MachineReading
from ai_trainer.domain.sports.gym.names import GYM_SPORT_ID
from ai_trainer.domain.sports.gym.payload import (
    Exercise,
    GymPayload,
    GymSet,
    Load,
    MachineNew,
)
from ai_trainer.domain.training import SessionDraft, SessionSpan
from tests.chat_support import (
    FROZEN_NOW,
    InMemoryChatRepository,
    InMemoryClarificationRepository,
    InMemoryDraftRepository,
    InMemoryTrainingSessions,
    ScriptedConversation,
    ScriptedFastRouter,
    ScriptedSafetyScreen,
    reply_services,
)


@dataclass
class _SteppingClock:
    current: datetime = FROZEN_NOW

    def now(self) -> datetime:
        return self.current


def test_format_photo_message_without_text_returns_label_only() -> None:
    assert format_photo_message(None) == PHOTO_MESSAGE_LABEL
    assert format_photo_message("") == PHOTO_MESSAGE_LABEL
    assert format_photo_message("   \n\t  ") == PHOTO_MESSAGE_LABEL
    assert format_photo_message("\u200b") == PHOTO_MESSAGE_LABEL


def test_format_photo_message_with_text_puts_trimmed_text_above_label() -> None:
    assert format_photo_message("  3x10 60\r\n ") == f"3x10 60\n{PHOTO_MESSAGE_LABEL}"
    assert format_photo_message("How do I use this?") == (
        f"How do I use this?\n{PHOTO_MESSAGE_LABEL}"
    )


def test_is_photo_message_detects_label_and_text_with_label() -> None:
    assert is_photo_message(PHOTO_MESSAGE_LABEL)
    assert is_photo_message(f"3x10 60\n{PHOTO_MESSAGE_LABEL}")
    assert not is_photo_message("3x10 60")
    assert not is_photo_message("Photo of a machine broken")
    assert not is_photo_message(f"{PHOTO_MESSAGE_LABEL} plus extra")


async def test_send_photo_message_stores_text_only_and_touches_conversation() -> None:
    chat = InMemoryChatRepository()
    user_id = uuid4()
    conv = await chat.conversations.create(user_id, "Leg day", FROZEN_NOW)
    later = FROZEN_NOW + timedelta(minutes=5)
    clock = _SteppingClock(later)

    msg = await send_photo_message(
        user_id,
        conv.id,
        "  3x10 60  ",
        clock=clock,
        chat=chat,
        conversations=chat.conversations,
    )

    assert msg.role is ChatRole.USER
    assert msg.text == f"3x10 60\n{PHOTO_MESSAGE_LABEL}"
    assert msg.created_at == later
    updated = await chat.conversations.get(user_id, conv.id)
    assert updated is not None
    assert updated.last_message_at == later


async def test_send_photo_message_refuses_other_user_and_too_long_text() -> None:
    chat = InMemoryChatRepository()
    owner = uuid4()
    other = uuid4()
    conv = await chat.conversations.create(owner, "Leg day", FROZEN_NOW)

    with pytest.raises(ConversationNotFoundError):
        await send_photo_message(
            other,
            conv.id,
            None,
            clock=_SteppingClock(),
            chat=chat,
            conversations=chat.conversations,
        )

    with pytest.raises(MessageTooLongError):
        await send_photo_message(
            owner,
            conv.id,
            "a" * (MAX_MESSAGE_LENGTH + 1),
            clock=_SteppingClock(),
            chat=chat,
            conversations=chat.conversations,
        )


def test_pending_photo_store_pops_once_and_scopes_by_user() -> None:
    clock = _SteppingClock()
    store = PendingPhotoStore(clock=clock)
    user_id = uuid4()
    other_id = uuid4()
    msg_id = uuid4()
    accepted = AcceptedPhoto(
        image=ImageInput(data=b"jpeg-bytes", media_type="image/jpeg"), text="3x10 60"
    )

    store.put_photo(user_id, msg_id, accepted)

    assert store.pop_photo(other_id, msg_id) is None
    assert store.pop_photo(user_id, msg_id) == accepted
    assert store.pop_photo(user_id, msg_id) is None


def test_pending_photo_store_expires_photos_and_readings_on_ttl() -> None:
    clock = _SteppingClock(datetime(2026, 12, 10, 9, 0, tzinfo=UTC))
    store = PendingPhotoStore(clock=clock)
    user_id = uuid4()
    msg1 = uuid4()
    msg2 = uuid4()
    accepted = AcceptedPhoto(image=ImageInput(data=b"bytes", media_type="image/jpeg"), text=None)
    reading = MachineReading(is_machine=True, kind="leg press", likely_exercises=["Leg press"])

    store.put_photo(user_id, msg1, accepted)
    store.put_reading(user_id, msg2, reading, "3x10 60")

    clock.current += timedelta(seconds=59)
    assert store.pop_reading(user_id, msg2) == CachedMachineReading(
        reading=reading, user_text="3x10 60"
    )
    assert store.pop_reading(user_id, msg2) is None

    clock.current += timedelta(seconds=1)
    assert store.pop_photo(user_id, msg1) is None


async def test_route_photo_message_empty_text_skips_models_and_routes_to_gym() -> None:
    chat = InMemoryChatRepository()
    user_id = uuid4()
    conv_id = await chat.start(user_id)
    conversation = ScriptedConversation()
    fast_router = ScriptedFastRouter()
    safety_screen = ScriptedSafetyScreen()
    services = reply_services(
        chat, conversation=conversation, fast_router=fast_router, safety_screen=safety_screen
    )
    ctx = ReplyContext(
        user_id=user_id,
        conversation_id=conv_id,
        message=PHOTO_MESSAGE_LABEL,
        history=(),
        athlete_sports=("climbing", "gym"),
        goals=(),
        now=FROZEN_NOW,
        timezone="Europe/Warsaw",
    )

    routing = await route_photo_message("   ", ctx, services)

    assert routing.outcome is LlmCallOutcome.SUCCESS
    assert routing.intents == [Intent(kind="log_session", sport="gym")]
    assert routing.sport_choice == ()
    assert fast_router.routed == []
    assert safety_screen.screened == []
    assert conversation.routed == []


async def test_route_photo_message_coerces_sport_clears_choice_and_screens_pain() -> None:
    chat = InMemoryChatRepository()
    user_id = uuid4()
    conv_id = await chat.start(user_id)
    conversation = ScriptedConversation(
        intents=[[Intent(kind="log_session", sport="climbing")]],
    )
    fast_router = ScriptedFastRouter(
        intents=None,
        single_intent="log_session",
        plausible_sports=("climbing", "gym"),
    )
    safety_screen = ScriptedSafetyScreen(pain=True)
    services = reply_services(
        chat, conversation=conversation, fast_router=fast_router, safety_screen=safety_screen
    )
    ctx = ReplyContext(
        user_id=user_id,
        conversation_id=conv_id,
        message=f"my knee hurts, 3x10 60\n{PHOTO_MESSAGE_LABEL}",
        history=(),
        athlete_sports=("climbing", "gym"),
        goals=(),
        now=FROZEN_NOW,
        timezone="Europe/Warsaw",
    )

    routing = await route_photo_message("my knee hurts, 3x10 60", ctx, services)

    assert routing.outcome is LlmCallOutcome.SUCCESS
    assert routing.sport_choice == ()
    assert Intent(kind="wellbeing_or_injury") in routing.intents
    assert Intent(kind="log_session", sport="gym") in routing.intents
    assert fast_router.routed[0].athlete_sports == ("gym",)
    assert fast_router.routed[0].message == "my knee hurts, 3x10 60"
    assert safety_screen.screened == ["my knee hurts, 3x10 60"]


def test_format_machine_reading_formats_machine_and_non_machine() -> None:
    machine = MachineReading(
        is_machine=True,
        kind="leg press",
        brand="Technogym",
        model="Selection 900",
        description="Seated horizontal leg press",
        likely_exercises=["Leg press", "Calf press"],
    )
    not_machine = MachineReading(is_machine=False)

    summary = format_machine_reading(machine)
    assert "Technogym" in summary
    assert "Selection 900" in summary
    assert "leg press" in summary
    assert "Leg press" in summary
    assert "not a gym machine" in format_machine_reading(not_machine).lower()


def test_fill_empty_photo_draft_matches_omitted_and_same_exercise_rejects_different() -> None:
    machine_new = MachineNew(label="Technogym leg press", kind="leg press", brand="Technogym")
    empty_payload = GymPayload(
        activities=[
            Exercise(
                exercise_id=uuid4(),
                name_as_typed="Leg Press",
                measure="load_reps",
                sets=[GymSet()],
                machine_new=machine_new,
            )
        ]
    ).model_dump(mode="json")

    sets_3x10 = [GymSet(reps=10, load=Load(original="60", value=60, unit="kg", kg=60))] * 3

    omitted = GymPayload(
        activities=[Exercise(name_as_typed="exercise", measure="load_reps", sets=sets_3x10, rir=2)]
    ).model_dump(mode="json")
    filled = fill_empty_photo_draft(empty_payload, omitted, message_text="3x10 60, 2 RIR")
    assert filled is not None
    assert filled.activities[0].name_as_typed == "Leg Press"
    assert filled.activities[0].machine_new == machine_new
    assert filled.activities[0].sets == sets_3x10
    assert filled.activities[0].rir == 2

    same_name = GymPayload(
        activities=[Exercise(name_as_typed="leg press", measure="load_reps", sets=sets_3x10)]
    ).model_dump(mode="json")
    assert (
        fill_empty_photo_draft(empty_payload, same_name, message_text="leg press 3x10 60")
        is not None
    )

    different = GymPayload(
        activities=[Exercise(name_as_typed="bench", measure="load_reps", sets=sets_3x10)]
    ).model_dump(mode="json")
    assert fill_empty_photo_draft(empty_payload, different, message_text="3x10 60 bench") is None


@dataclass
class _FakeMachineReader:
    result: MachineReading | MachineReadFailed
    calls: int = 0

    async def read(self, *, user_id: UUID, image: ImageInput) -> MachineReading | MachineReadFailed:
        del user_id, image
        self.calls += 1
        return self.result


@dataclass
class _FakeMachineResolver:
    resolution: MachineResolution
    calls: int = 0

    async def resolve(
        self,
        user_id: UUID,
        reading: MachineReading,
        *,
        timezone: str,
        sets: Sequence[GymSet] | None = None,
    ) -> MachineResolution:
        del user_id, reading, timezone, sets
        self.calls += 1
        return self.resolution


async def test_route_photo_message_propagates_router_failure() -> None:
    chat = InMemoryChatRepository()
    user_id = uuid4()
    conv_id = await chat.start(user_id)
    services = reply_services(
        chat,
        conversation=ScriptedConversation(route_outcomes=[LlmCallOutcome.TIMEOUT]),
        fast_router=ScriptedFastRouter(),
        safety_screen=ScriptedSafetyScreen(),
    )
    ctx = ReplyContext(
        user_id=user_id,
        conversation_id=conv_id,
        message=f"3x10 60\n{PHOTO_MESSAGE_LABEL}",
        history=(),
        athlete_sports=("gym",),
        goals=(),
        now=FROZEN_NOW,
        timezone="Europe/Warsaw",
    )

    routing = await route_photo_message("3x10 60", ctx, services)

    assert routing.outcome is LlmCallOutcome.TIMEOUT
    assert routing.intents == ()


def test_format_machine_reading_without_optional_fields() -> None:
    minimal = MachineReading(is_machine=True, kind="cable machine")
    assert format_machine_reading(minimal) == "Machine photo: cable machine"


def test_fill_empty_photo_draft_edge_cases_and_subset_match() -> None:
    machine_new = MachineNew(label="Technogym", kind="sled", brand="Technogym")
    empty_payload = GymPayload(
        activities=[
            Exercise(
                exercise_id=uuid4(),
                name_as_typed="Sled 45 Leg Press",
                measure="load_reps",
                sets=[GymSet()],
                machine_new=machine_new,
            )
        ]
    ).model_dump(mode="json")
    sets_3x10 = [GymSet(reps=10, load=Load(original="60", value=60, unit="kg", kg=60))] * 3

    assert fill_empty_photo_draft({"activities": "bad"}, empty_payload) is None

    two_incoming = GymPayload(
        activities=[
            Exercise(name_as_typed="leg press", measure="load_reps", sets=sets_3x10),
            Exercise(name_as_typed="calf raise", measure="load_reps", sets=sets_3x10),
        ]
    ).model_dump(mode="json")
    assert fill_empty_photo_draft(empty_payload, two_incoming) is None

    no_sets_incoming = GymPayload(
        activities=[Exercise(name_as_typed="leg press", measure="load_reps", sets=[GymSet()])]
    ).model_dump(mode="json")
    assert fill_empty_photo_draft(empty_payload, no_sets_incoming) is None

    no_photo_candidate = GymPayload(
        activities=[Exercise(name_as_typed="Leg Press", measure="load_reps", sets=[GymSet()])]
    ).model_dump(mode="json")
    subset_incoming = GymPayload(
        activities=[Exercise(name_as_typed="Leg Press", measure="load_reps", sets=sets_3x10)]
    ).model_dump(mode="json")
    assert fill_empty_photo_draft(no_photo_candidate, subset_incoming) is None

    matched = fill_empty_photo_draft(
        empty_payload, subset_incoming, message_text="leg press 3x10 60"
    )
    assert matched is not None
    assert matched.activities[0].sets == sets_3x10


async def test_try_fill_photo_draft_checks_pending_open_question_window_and_day() -> None:
    chat = InMemoryChatRepository()
    clarifications = InMemoryClarificationRepository()
    drafts = InMemoryDraftRepository()
    drafts.questions = clarifications
    user_id = uuid4()
    conv = await chat.conversations.create(user_id, "Leg day", FROZEN_NOW)
    photo_msg = await chat.add(user_id, conv.id, ChatRole.USER, PHOTO_MESSAGE_LABEL, FROZEN_NOW)
    machine_new = MachineNew(label="Technogym leg press", kind="leg press")
    empty_payload = GymPayload(
        activities=[
            Exercise(
                exercise_id=uuid4(),
                name_as_typed="Leg Press",
                measure="load_reps",
                sets=[GymSet()],
                machine_new=machine_new,
            )
        ]
    ).model_dump(mode="json")
    follow_payload = GymPayload(
        activities=[
            Exercise(
                name_as_typed="exercise",
                measure="load_reps",
                sets=[GymSet(reps=10, load=Load(original="60", value=60, unit="kg", kg=60))],
            )
        ]
    ).model_dump(mode="json")
    follow_draft = SessionDraft(
        occurred_on=FROZEN_NOW.date(),
        date_source="assumed_today",
        timezone="Europe/Warsaw",
        payload=follow_payload,
    )
    services = reply_services(chat, drafts=drafts, clarifications=clarifications)

    within_msg = await chat.add(
        user_id, conv.id, ChatRole.USER, "3x10 60", FROZEN_NOW + timedelta(minutes=5)
    )
    # No pending gym drafts yet.
    assert (
        await try_fill_photo_draft(
            user_id, within_msg, follow_draft, payload_version=9, services=services
        )
        is None
    )

    # Candidate with an open clarification blocks filling.
    question = Clarification(
        question="Which exercise?",
        options=(ChoiceOption(id=str(uuid4()), copy_key=MACHINE_CANDIDATE_COPY_KEY),),
        pending=LOG_KIND,
    )
    await drafts.add(
        user_id,
        conv.id,
        photo_msg.id,
        GYM_SPORT_ID,
        SessionDraft(
            occurred_on=FROZEN_NOW.date(),
            date_source="assumed_today",
            timezone="Europe/Warsaw",
            payload=empty_payload,
        ),
        payload_version=9,
        created_at=FROZEN_NOW,
        asks=question,
    )
    assert (
        await try_fill_photo_draft(
            user_id, within_msg, follow_draft, payload_version=9, services=services
        )
        is None
    )

    # Clear open question: outside merge_window or explicit different local day returns None.
    clarifications.rows.clear()
    late_msg = await chat.add(
        user_id, conv.id, ChatRole.USER, "3x10 60", FROZEN_NOW + timedelta(minutes=31)
    )
    assert (
        await try_fill_photo_draft(
            user_id, late_msg, follow_draft, payload_version=9, services=services
        )
        is None
    )

    yesterday_draft = follow_draft.model_copy(
        update={
            "occurred_on": date(2026, 10, 1),
            "date_source": "explicit",
        }
    )
    assert (
        await try_fill_photo_draft(
            user_id, within_msg, yesterday_draft, payload_version=9, services=services
        )
        is None
    )


async def test_run_photo_turn_error_guards_and_reading_cache_retries() -> None:
    chat = InMemoryChatRepository()
    user_id = uuid4()
    conv = await chat.conversations.create(user_id, "Gym", FROZEN_NOW)
    msg = await send_photo_message(
        user_id,
        conv.id,
        "3x10 60",
        clock=_SteppingClock(),
        chat=chat,
        conversations=chat.conversations,
    )
    accepted = AcceptedPhoto(
        image=ImageInput(data=b"bytes", media_type="image/jpeg"), text="3x10 60"
    )
    reading = MachineReading(is_machine=True, kind="leg press", likely_exercises=["Leg Press"])
    store = PendingPhotoStore(clock=_SteppingClock())

    # Neither pending nor cached yields ERROR.
    no_inputs = reply_services(chat, pending_photos=store)
    events = [
        e
        async for e in run_photo_turn(
            user_id, msg, "Europe/Warsaw", no_inputs, pending=None, cached=None
        )
    ]
    assert events[-1] == ReplyFailed(outcome=LlmCallOutcome.ERROR)

    # Missing machine_reader yields ERROR.
    events = [
        e async for e in run_photo_turn(user_id, msg, "Europe/Warsaw", no_inputs, pending=accepted)
    ]
    assert events[-1] == ReplyFailed(outcome=LlmCallOutcome.ERROR)

    # Router failure caches reading so cached retry does not re-read.
    reader = _FakeMachineReader(result=reading)
    draft_payload = GymExtraction(
        occurred_on=FROZEN_NOW.date(),
        date_source="assumed_today",
        activities=[
            ExtractedExercise(
                name="Leg press",
                sets=3,
                reps=10,
                load=ExtractedLoad(original="60", value=60),
            )
        ],
    )
    sets_list = [GymSet(reps=10, load=Load(original="60", value=60, unit="kg", kg=60))]
    resolver = _FakeMachineResolver(
        resolution=MachineDrafted(
            payload=GymPayload(
                activities=[
                    Exercise(
                        exercise_id=uuid4(),
                        name_as_typed="Leg Press",
                        measure="load_reps",
                        sets=sets_list,
                        machine_new=MachineNew(label="Leg press", kind="leg press"),
                    )
                ]
            )
        )
    )
    fail_route_services = reply_services(
        chat,
        pending_photos=store,
        machine_reader=reader,
        machine_resolver=resolver,
        conversation=ScriptedConversation(
            route_outcomes=[LlmCallOutcome.TIMEOUT, LlmCallOutcome.SUCCESS],
            intents=[[Intent(kind="log_session", sport=GYM_SPORT_ID)]],
            sport_extractions={GYM_SPORT_ID: draft_payload},
        ),
    )
    events = [
        e
        async for e in run_photo_turn(
            user_id, msg, "Europe/Warsaw", fail_route_services, pending=accepted
        )
    ]
    assert events[-1] == ReplyFailed(outcome=LlmCallOutcome.TIMEOUT)
    assert reader.calls == 1
    cached = store.pop_reading(user_id, msg.id)
    assert cached == CachedMachineReading(reading=reading, user_text="3x10 60")

    # Cached retry completes without calling machine_reader again.
    retry_events = [
        e
        async for e in run_photo_turn(
            user_id, msg, "Europe/Warsaw", fail_route_services, cached=cached
        )
    ]
    assert isinstance(retry_events[-1], ReplyDone)
    assert reader.calls == 1

    # Missing machine_resolver yields ERROR on log_session.
    no_resolver = reply_services(
        chat,
        pending_photos=store,
        machine_reader=reader,
        machine_resolver=None,
        conversation=ScriptedConversation(
            intents=[[Intent(kind="log_session", sport=GYM_SPORT_ID)]],
        ),
    )
    events = [
        e
        async for e in run_photo_turn(user_id, msg, "Europe/Warsaw", no_resolver, pending=accepted)
    ]
    assert events[-1] == ReplyFailed(outcome=LlmCallOutcome.ERROR)


async def test_run_photo_turn_machine_choices_not_yet_and_multipart() -> None:
    chat = InMemoryChatRepository()
    clarifications = InMemoryClarificationRepository()
    drafts = InMemoryDraftRepository()
    drafts.questions = clarifications
    sessions = InMemoryTrainingSessions()
    user_id = uuid4()
    conv = await chat.conversations.create(user_id, "Gym", FROZEN_NOW)
    reading = MachineReading(is_machine=True, kind="leg press", likely_exercises=["Leg Press"])
    reader = _FakeMachineReader(result=reading)

    for purpose, expected_text in (
        (MACHINE_PURPOSE, "Which machine"),
        (NOT_A_MACHINE_PURPOSE, "Doesn't look like"),
    ):
        msg = await send_photo_message(
            user_id,
            conv.id,
            None,
            clock=_SteppingClock(),
            chat=chat,
            conversations=chat.conversations,
        )
        resolver = _FakeMachineResolver(
            resolution=MachineChoice(
                purpose=purpose,
                clarification=Clarification(
                    question=expected_text,
                    options=(ChoiceOption(id="opt1", copy_key=MACHINE_CANDIDATE_COPY_KEY),),
                    pending=LOG_KIND,
                    sport=GYM_SPORT_ID,
                ),
            )
        )
        services = reply_services(
            chat,
            clarifications=clarifications,
            machine_reader=reader,
            machine_resolver=resolver,
            conversation=ScriptedConversation(
                intents=[[Intent(kind="log_session", sport=GYM_SPORT_ID)]],
            ),
        )
        pending = AcceptedPhoto(image=ImageInput(data=b"x", media_type="image/jpeg"), text=None)
        events = [
            e
            async for e in run_photo_turn(user_id, msg, "Europe/Warsaw", services, pending=pending)
        ]
        done = events[-1]
        assert isinstance(done, ReplyDone)
        assert done.clarifications[0].purpose == purpose
        assert "Machine photo: leg press" in done.messages[0].text

    # `not_yet` intent appends reading summary cleanly (e.g. request_plan with photo).
    plan_msg = await send_photo_message(
        user_id,
        conv.id,
        "make me a leg plan",
        clock=_SteppingClock(),
        chat=chat,
        conversations=chat.conversations,
    )
    not_yet_services = reply_services(
        chat,
        machine_reader=reader,
        conversation=ScriptedConversation(
            intents=[[Intent(kind="request_plan")]],
        ),
    )
    events = [
        e
        async for e in run_photo_turn(
            user_id,
            plan_msg,
            "Europe/Warsaw",
            not_yet_services,
            pending=AcceptedPhoto(
                image=ImageInput(data=b"x", media_type="image/jpeg"), text="make me a leg plan"
            ),
        )
    ]
    done = events[-1]
    assert isinstance(done, ReplyDone)
    assert "Machine photo: leg press" in done.messages[0].text

    # Streamed chitchat failure caches reading in PendingPhotoStore.
    store = PendingPhotoStore(clock=_SteppingClock())
    fail_stream_msg = await send_photo_message(
        user_id,
        conv.id,
        "hi there",
        clock=_SteppingClock(),
        chat=chat,
        conversations=chat.conversations,
    )
    fail_stream_services = reply_services(
        chat,
        pending_photos=store,
        machine_reader=reader,
        conversation=ScriptedConversation(
            intents=[[Intent(kind="chitchat")]],
            chitchat_outcomes=[LlmCallOutcome.ERROR],
        ),
    )
    events = [
        e
        async for e in run_photo_turn(
            user_id,
            fail_stream_msg,
            "Europe/Warsaw",
            fail_stream_services,
            pending=AcceptedPhoto(
                image=ImageInput(data=b"x", media_type="image/jpeg"), text="hi there"
            ),
        )
    ]
    assert events[-1] == ReplyFailed(outcome=LlmCallOutcome.ERROR)
    assert store.pop_reading(user_id, fail_stream_msg.id) is not None

    # Multi-part (chitchat + log_session) emits PART_BREAK; later on same day triggers ask.
    earlier_at = FROZEN_NOW - timedelta(hours=2)
    sessions.latest[(user_id, GYM_SPORT_ID)] = SessionSpan(
        id=uuid4(),
        occurred_on=FROZEN_NOW.date(),
        first_logged_at=earlier_at,
        last_logged_at=earlier_at,
    )
    multi_msg = await send_photo_message(
        user_id,
        conv.id,
        "hi, 3x10 60",
        clock=_SteppingClock(),
        chat=chat,
        conversations=chat.conversations,
    )
    sets_list = [GymSet(reps=10, load=Load(original="60", value=60, unit="kg", kg=60))]
    multi_resolver = _FakeMachineResolver(
        resolution=MachineDrafted(
            payload=GymPayload(
                activities=[
                    Exercise(
                        exercise_id=uuid4(),
                        name_as_typed="Leg Press",
                        measure="load_reps",
                        sets=sets_list,
                        machine_new=MachineNew(label="Leg press", kind="leg press"),
                    )
                ]
            )
        )
    )
    multi_services = reply_services(
        chat,
        drafts=drafts,
        clarifications=clarifications,
        sessions=sessions,
        machine_reader=reader,
        machine_resolver=multi_resolver,
        conversation=ScriptedConversation(
            intents=[[Intent(kind="chitchat"), Intent(kind="log_session", sport=GYM_SPORT_ID)]],
            sport_extractions={
                GYM_SPORT_ID: GymExtraction(
                    occurred_on=FROZEN_NOW.date(),
                    date_source="assumed_today",
                    activities=[
                        ExtractedExercise(
                            name="Leg press",
                            sets=3,
                            reps=10,
                            load=ExtractedLoad(original="60", value=60),
                        )
                    ],
                )
            },
        ),
    )
    multi_events = [
        e
        async for e in run_photo_turn(
            user_id,
            multi_msg,
            "Europe/Warsaw",
            multi_services,
            pending=AcceptedPhoto(
                image=ImageInput(data=b"x", media_type="image/jpeg"), text="hi, 3x10 60"
            ),
        )
    ]
    assert ReplyChunk(PART_BREAK) in multi_events
    multi_done = multi_events[-1]
    assert isinstance(multi_done, ReplyDone)
    assert len(multi_done.messages) == 2
    assert multi_done.clarifications[0].purpose == SAME_SESSION_PURPOSE
    assert multi_done.clarifications[0].clarification.options[0].params == {"time": "09:30"}


async def test_start_reply_routes_photo_turn_and_fails_safely_when_missing() -> None:
    chat = InMemoryChatRepository()
    user_id = uuid4()
    conv = await chat.conversations.create(user_id, "Gym", FROZEN_NOW)
    store = PendingPhotoStore(clock=_SteppingClock())
    reading = MachineReading(is_machine=False)
    msg = await send_photo_message(
        user_id,
        conv.id,
        None,
        clock=_SteppingClock(),
        chat=chat,
        conversations=chat.conversations,
    )
    # Without pending photo or cached reading (or with pending_photos=None), ERROR immediately.
    no_photo_services = replace(reply_services(chat, pending_photos=store), pending_photos=None)
    stream = await start_reply(
        user_id, msg.id, timezone="Europe/Warsaw", services=no_photo_services
    )
    events = [event async for event in stream]
    assert events[-1] == ReplyFailed(outcome=LlmCallOutcome.ERROR)

    # With cached reading in PendingPhotoStore, start_reply delegates cleanly.
    store.put_reading(user_id, msg.id, reading, None)
    resolver = _FakeMachineResolver(
        resolution=MachineChoice(
            purpose=NOT_A_MACHINE_PURPOSE,
            clarification=Clarification(
                question="Doesn't look like a gym machine.",
                options=(ChoiceOption(id="type", copy_key=TYPE_EXERCISE_COPY_KEY),),
                pending=LOG_KIND,
                sport=GYM_SPORT_ID,
            ),
        )
    )
    cached_stream = await start_reply(
        user_id,
        msg.id,
        timezone="Europe/Warsaw",
        services=reply_services(
            chat,
            pending_photos=store,
            machine_reader=_FakeMachineReader(result=reading),
            machine_resolver=resolver,
        ),
    )
    cached_events = [event async for event in cached_stream]
    assert isinstance(cached_events[-1], ReplyDone)


async def test_run_photo_turn_keeps_partial_chitchat_when_extract_fails() -> None:
    chat = InMemoryChatRepository()
    user_id = uuid4()
    conv = await chat.conversations.create(user_id, "Gym", FROZEN_NOW)
    reading = MachineReading(is_machine=True, kind="leg press", likely_exercises=["Leg Press"])
    msg = await send_photo_message(
        user_id,
        conv.id,
        "hi, 3x10 60",
        clock=_SteppingClock(),
        chat=chat,
        conversations=chat.conversations,
    )
    resolver = _FakeMachineResolver(
        resolution=MachineDrafted(
            payload=GymPayload(
                activities=[
                    Exercise(
                        exercise_id=uuid4(),
                        name_as_typed="Leg Press",
                        measure="load_reps",
                        sets=[GymSet()],
                        machine_new=MachineNew(label="Leg press", kind="leg press"),
                    )
                ]
            )
        )
    )
    services = reply_services(
        chat,
        machine_reader=_FakeMachineReader(result=reading),
        machine_resolver=resolver,
        conversation=ScriptedConversation(
            intents=[[Intent(kind="chitchat"), Intent(kind="log_session", sport=GYM_SPORT_ID)]],
            extract_outcomes=[LlmCallOutcome.ERROR],
        ),
    )
    pending = AcceptedPhoto(
        image=ImageInput(data=b"x", media_type="image/jpeg"), text="hi, 3x10 60"
    )
    events = [
        e async for e in run_photo_turn(user_id, msg, "Europe/Warsaw", services, pending=pending)
    ]
    done = events[-1]
    assert isinstance(done, ReplyDone)
    assert len(done.messages) == 2
    assert done.messages[1].template_id == "draft_failed"
    assert "Machine photo: leg press" in done.messages[1].text
