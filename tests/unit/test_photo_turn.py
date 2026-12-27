"""Unit tests for machine photo chat turn helpers (PRD-0014 B47, ADR-0037, #686)."""

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from typing import Any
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
from ai_trainer.application.exercise_resolution import ResolutionLimits, ResolveExercises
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
from ai_trainer.application.ports.conversation import FixedReply, ReplyContext, TemplateRef
from ai_trainer.application.ports.llm_gateway import ImageInput
from ai_trainer.application.reply import (
    PART_BREAK,
    ReplyChunk,
    ReplyDone,
    ReplyFailed,
    RetriedChoice,
    RetriedDraft,
    RetryFailed,
    retry_draft,
    start_reply,
)
from ai_trainer.application.reply.clarification import answer_clarification
from ai_trainer.application.reply.extract import fill_empty_photo_draft, save
from ai_trainer.application.reply.machine_question import answer_photo_choice, resume_machine_choice
from ai_trainer.application.reply.photo_fill import try_fill_photo_draft
from ai_trainer.application.reply.photo_turn import (
    _merge_exercise_modifiers,
    format_machine_reading,
    run_photo_turn,
)
from ai_trainer.application.reply.route import route_photo_message
from ai_trainer.application.reply.shared import Answer
from ai_trainer.application.routing_decisions import TurnDecisions
from ai_trainer.domain.chat import ChatRole
from ai_trainer.domain.clarification import (
    MACHINE_CANDIDATE_COPY_KEY,
    MACHINE_NEW_COPY_KEY,
    MACHINE_PURPOSE,
    NEW_MACHINE_OPTION,
    NOT_A_MACHINE_PURPOSE,
    SAME_SESSION_PURPOSE,
    TYPE_EXERCISE_COPY_KEY,
    ChoiceOption,
    Clarification,
    ClarificationNotFoundError,
    UnknownOptionError,
)
from ai_trainer.domain.conversation import LOG_KIND, Intent
from ai_trainer.domain.exercises import (
    ExerciseCandidate,
    ExerciseLabel,
    ExerciseMeasure,
    ExercisePick,
)
from ai_trainer.domain.llm_calls import LlmCallOutcome
from ai_trainer.domain.routing_decisions import RoutingDecision
from ai_trainer.domain.sports.gym.extraction import (
    ExtractedExercise,
    ExtractedLoad,
    GymExtraction,
)
from ai_trainer.domain.sports.gym.machines import (
    MachineCandidate,
    MachineExercise,
    MachineReadFailed,
    MachineReading,
    UnknownMachineError,
    equipment_for_machine,
)
from ai_trainer.domain.sports.gym.names import GYM_SPORT_ID
from ai_trainer.domain.sports.gym.payload import (
    Exercise,
    GymPayload,
    GymSet,
    Load,
    MachineNew,
)
from ai_trainer.domain.sports.registry import default_sport_registry
from ai_trainer.domain.training import DraftStatus, SessionDraft, SessionSpan, StoredDraft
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

    async def resolve_with_machine(
        self,
        user_id: UUID,
        reading: MachineReading,
        *,
        machine_id: UUID,
        sets: Sequence[GymSet] | None = None,
    ) -> MachineDrafted:
        raise NotImplementedError

    async def resolve_as_new(
        self,
        user_id: UUID,
        reading: MachineReading,
        *,
        sets: Sequence[GymSet] | None = None,
    ) -> MachineDrafted:
        raise NotImplementedError


async def test_route_photo_message_notes_the_routers_own_sport_not_the_coerced_one() -> None:
    """ADR-0039 (#812): the decision is the router's, and so is the screen's."""
    chat = InMemoryChatRepository()
    user_id = uuid4()
    services = reply_services(
        chat,
        conversation=ScriptedConversation(
            intents=[[Intent(kind="log_session", sport="climbing")]],
        ),
        safety_screen=ScriptedSafetyScreen(pain=True),
    )
    ctx = ReplyContext(
        user_id=user_id,
        conversation_id=await chat.start(user_id),
        message="my knee hurts, 3x10 60",
        history=(),
        athlete_sports=("climbing", "gym"),
        goals=(),
        now=FROZEN_NOW,
        timezone="Europe/Warsaw",
    )
    decisions = TurnDecisions(sports=default_sport_registry())

    routing = await route_photo_message("my knee hurts, 3x10 60", ctx, services, decisions)

    assert Intent(kind="log_session", sport="gym") in routing.intents
    assert decisions.rows() == (
        RoutingDecision(
            stage="router", stage_outcome="completed", intent_kind="log_session", sport="climbing"
        ),
        RoutingDecision(stage="safety", stage_outcome="completed", safety_result="pain"),
        RoutingDecision(stage="tool", stage_outcome="skipped"),
    )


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
    assert events[-1] == ReplyFailed(outcome=LlmCallOutcome.ERROR, photo_lost=True)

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


async def test_a_photo_reply_that_cannot_be_saved_fails_and_keeps_the_reading_for_a_retry() -> None:
    class _RefusesReplies(InMemoryChatRepository):
        async def add(self, *args: Any, **kwargs: Any) -> Any:
            if ChatRole.ASSISTANT in args:
                raise RuntimeError("database is down")
            return await super().add(*args, **kwargs)

    chat = _RefusesReplies()
    user_id = uuid4()
    conv = await chat.conversations.create(user_id, "Gym", FROZEN_NOW)
    msg = await send_photo_message(
        user_id, conv.id, "hi", clock=_SteppingClock(), chat=chat, conversations=chat.conversations
    )
    services = reply_services(
        chat,
        machine_reader=_FakeMachineReader(
            result=MachineReading(is_machine=True, kind="leg press", likely_exercises=["Leg Press"])
        ),
        conversation=ScriptedConversation(intents=[[Intent(kind="chitchat")]]),
    )
    pending = AcceptedPhoto(image=ImageInput(data=b"x", media_type="image/jpeg"), text="hi")

    events = [
        e async for e in run_photo_turn(user_id, msg, "Europe/Warsaw", services, pending=pending)
    ]

    assert events[-1] == ReplyFailed(outcome=LlmCallOutcome.ERROR)
    assert services.pending_photos is not None
    assert services.pending_photos.pop_reading(user_id, msg.id) is not None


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


async def test_resolve_exercises_next_question_uses_machine_step1_and_kind_fallback() -> None:
    user_id = uuid4()
    machine_id = uuid4()
    ex_logged = uuid4()
    ex_catalogue = uuid4()

    class _FakeNames:
        def __init__(self) -> None:
            self.shortlist_calls: list[Collection[str] | None] = []

        async def match_user_aliases(
            self, user_id: UUID, *, sport_id: str, names: Sequence[str], near: float
        ) -> Mapping[str, UUID]:
            del user_id, sport_id, names, near
            return {}

        async def shortlist(
            self,
            user_id: UUID,
            *,
            sport_id: str,
            name: str,
            measure: str,
            floor: float,
            limit: int,
            equipment: Collection[str] | None = None,
        ) -> Sequence[ExerciseCandidate]:
            del user_id, sport_id, name, measure, floor, limit
            self.shortlist_calls.append(equipment)
            return [ExerciseCandidate(id=ex_catalogue, name="Leg Press (catalogue)")]

        async def labels(
            self, user_id: UUID, *, named: Mapping[str, UUID], near: float
        ) -> Mapping[str, ExerciseLabel]:
            del user_id, named, near
            return {}

    class _FakePicker:
        decision_id = "exercise_pick"
        decision_version = 1

        async def pick(
            self, user_id: UUID, name: str, candidates: Sequence[ExerciseCandidate]
        ) -> ExercisePick:
            del user_id, name, candidates
            return ExercisePick()

    class _FakeMachines:
        def __init__(
            self,
            *,
            logged: Sequence[MachineExercise],
            machine: MachineCandidate | None,
        ) -> None:
            self._logged = logged
            self._machine = machine

        async def shortlist(
            self, user_id: UUID, query: str, *, threshold: float, limit: int
        ) -> Sequence[MachineCandidate]:
            del user_id, query, threshold, limit
            return ()

        async def get(self, user_id: UUID, machine_id: UUID) -> MachineCandidate | None:
            del user_id, machine_id
            return self._machine

        async def label_set(self, user_id: UUID) -> frozenset[str]:
            del user_id
            return frozenset()

        async def exercises_on_machine(
            self, user_id: UUID, machine_id: UUID
        ) -> Sequence[MachineExercise]:
            del user_id, machine_id
            return self._logged

        async def rename(
            self, user_id: UUID, machine_id: UUID, label: str, *, updated_at: datetime
        ) -> MachineCandidate:
            raise NotImplementedError

    draft = SessionDraft(
        occurred_on=FROZEN_NOW.date(),
        date_source="assumed_today",
        timezone="Europe/Warsaw",
        payload=GymPayload(
            activities=[
                Exercise(
                    name_as_typed="Leg Press",
                    measure="load_reps",
                    sets=[GymSet()],
                    machine_id=machine_id,
                )
            ]
        ).model_dump(mode="json"),
    )
    fixed = FixedReply(text="Which exercise?", template=TemplateRef(id="ex_q", version=1))

    names_with_logged = _FakeNames()
    resolver_logged = ResolveExercises(
        names_with_logged,
        _FakePicker(),
        question=lambda: fixed,
        limits=ResolutionLimits(near_match=0.75, candidate_floor=0.25, shortlist_size=4),
        machines=_FakeMachines(
            logged=[
                MachineExercise(
                    id=ex_logged,
                    name="My Machine Press",
                    default_measure=ExerciseMeasure.LOAD_REPS,
                )
            ],
            machine=None,
        ),
    )
    q_logged = await resolver_logged.next_question(user_id, draft)
    assert q_logged is not None
    assert q_logged.options[0].id == str(ex_logged)
    assert names_with_logged.shortlist_calls == []

    names_fallback = _FakeNames()
    resolver_kind = ResolveExercises(
        names_fallback,
        _FakePicker(),
        question=lambda: fixed,
        limits=ResolutionLimits(near_match=0.75, candidate_floor=0.25, shortlist_size=4),
        machines=_FakeMachines(
            logged=(),
            machine=MachineCandidate(
                id=machine_id,
                label="Technogym",
                kind="leg press",
                brand="Technogym",
                model=None,
            ),
        ),
    )
    q_kind = await resolver_kind.next_question(user_id, draft)
    assert q_kind is not None
    assert q_kind.options[0].id == str(ex_catalogue)
    assert names_fallback.shortlist_calls == [equipment_for_machine("leg press")]

    names_missing_machine = _FakeNames()
    resolver_missing = ResolveExercises(
        names_missing_machine,
        _FakePicker(),
        question=lambda: fixed,
        limits=ResolutionLimits(near_match=0.75, candidate_floor=0.25, shortlist_size=4),
        machines=_FakeMachines(logged=(), machine=None),
    )
    await resolver_missing.next_question(user_id, draft)
    assert names_missing_machine.shortlist_calls == [None]


def test_merge_exercise_modifiers_preserves_rir_implements_per_side_without_sets() -> None:
    resolved = GymPayload(
        activities=[
            Exercise(
                exercise_id=uuid4(),
                name_as_typed="Leg Press",
                measure="load_reps",
                sets=[GymSet(), GymSet(), GymSet()],
                machine_new=MachineNew(label="Leg press", kind="leg press"),
            )
        ]
    )
    extracted = Exercise(
        name_as_typed="exercise",
        measure="load_reps",
        sets=[GymSet(), GymSet(), GymSet()],
        rir=2,
        implements=2,
        per_side=True,
    )

    merged = _merge_exercise_modifiers(resolved, extracted)

    assert merged.activities[0].rir == 2
    assert merged.activities[0].implements == 2
    assert merged.activities[0].per_side is True
    assert _merge_exercise_modifiers(resolved, None) == resolved


async def test_failing_fixed_part_before_answer_omits_leading_part_break_and_retries() -> None:
    chat = InMemoryChatRepository()
    drafts = InMemoryDraftRepository()
    clarifications = InMemoryClarificationRepository()
    drafts.questions = clarifications
    store = PendingPhotoStore(clock=_SteppingClock())
    user_id = uuid4()
    conv = await chat.conversations.create(user_id, "Gym", FROZEN_NOW)
    reading = MachineReading(is_machine=True, kind="leg press", likely_exercises=["Leg Press"])
    msg = await send_photo_message(
        user_id,
        conv.id,
        "3x10 60. How do I use this?",
        clock=_SteppingClock(),
        chat=chat,
        conversations=chat.conversations,
    )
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
    resolver = _FakeMachineResolver(
        resolution=MachineDrafted(
            payload=GymPayload(
                activities=[
                    Exercise(
                        exercise_id=uuid4(),
                        name_as_typed="Leg Press",
                        measure="load_reps",
                        sets=[
                            GymSet(reps=10, load=Load(original="60", value=60, unit="kg", kg=60))
                        ],
                        machine_new=MachineNew(label="Leg press", kind="leg press"),
                    )
                ]
            )
        )
    )
    services = reply_services(
        chat,
        drafts=drafts,
        clarifications=clarifications,
        pending_photos=store,
        machine_reader=_FakeMachineReader(result=reading),
        machine_resolver=resolver,
        conversation=ScriptedConversation(
            intents=[
                [
                    Intent(kind="log_session", sport=GYM_SPORT_ID),
                    Intent(kind="ask_training_question"),
                ]
            ],
            answer_chunks=["Adjust the seat pin."],
            extract_outcomes=[LlmCallOutcome.ERROR, LlmCallOutcome.ERROR, LlmCallOutcome.SUCCESS],
            sport_extractions={GYM_SPORT_ID: draft_payload},
        ),
    )
    pending = AcceptedPhoto(
        image=ImageInput(data=b"x", media_type="image/jpeg"),
        text="3x10 60. How do I use this?",
    )
    events = [
        e async for e in run_photo_turn(user_id, msg, "Europe/Warsaw", services, pending=pending)
    ]

    chunks = [e.text for e in events if isinstance(e, ReplyChunk)]
    assert chunks == ["Adjust the seat pin."]
    assert ReplyChunk(PART_BREAK) not in events
    done = events[-1]
    assert isinstance(done, ReplyDone)
    failed_part = done.messages[0]
    assert failed_part.template_id == "draft_failed"

    # First retry fails -> re-caches reading so second retry succeeds.
    first_retry = await retry_draft(
        user_id, failed_part.id, timezone="Europe/Warsaw", services=services
    )
    assert isinstance(first_retry, RetryFailed)
    second_retry = await retry_draft(
        user_id, failed_part.id, timezone="Europe/Warsaw", services=services
    )
    assert isinstance(second_retry, RetriedDraft)
    assert "Machine photo: leg press" in second_retry.part.text
    assert second_retry.draft.message_id == msg.id


async def test_retry_draft_photo_missing_reading_and_machine_choice() -> None:
    chat = InMemoryChatRepository()
    clarifications = InMemoryClarificationRepository()
    store = PendingPhotoStore(clock=_SteppingClock())
    user_id = uuid4()
    conv = await chat.conversations.create(user_id, "Gym", FROZEN_NOW)
    reading = MachineReading(is_machine=True, kind="leg press", likely_exercises=["Leg Press"])
    msg = await send_photo_message(
        user_id,
        conv.id,
        "3x10 60",
        clock=_SteppingClock(),
        chat=chat,
        conversations=chat.conversations,
    )
    done = await save(
        user_id,
        msg,
        [Answer("Draft failed.", TemplateRef(id="draft_failed", version=1), (GYM_SPORT_ID,))],
        reply_services(chat),
    )
    part = done.messages[0]

    # Missing/expired cached reading returns RetryFailed without touching plain extract.
    no_reading_conv = ScriptedConversation()
    missing = await retry_draft(
        user_id,
        part.id,
        timezone="Europe/Warsaw",
        services=reply_services(chat, pending_photos=store, conversation=no_reading_conv),
    )
    assert isinstance(missing, RetryFailed)
    assert missing.outcome is LlmCallOutcome.ERROR
    assert no_reading_conv.extracted == []

    # Cached reading resolving to MachineChoice returns RetriedChoice cleanly.
    store.put_reading(user_id, msg.id, reading, "3x10 60")
    choice_resolver = _FakeMachineResolver(
        resolution=MachineChoice(
            purpose=MACHINE_PURPOSE,
            clarification=Clarification(
                question="Which machine?",
                options=(ChoiceOption(id="opt1", copy_key=MACHINE_CANDIDATE_COPY_KEY),),
                pending=LOG_KIND,
                sport=GYM_SPORT_ID,
            ),
        )
    )
    choice_services = reply_services(
        chat,
        clarifications=clarifications,
        pending_photos=store,
        machine_resolver=choice_resolver,
        conversation=ScriptedConversation(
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
            }
        ),
    )
    retried_choice = await retry_draft(
        user_id, part.id, timezone="Europe/Warsaw", services=choice_services
    )
    assert isinstance(retried_choice, RetriedChoice)
    assert retried_choice.clarification.purpose == MACHINE_PURPOSE


async def test_try_fill_photo_draft_ignores_concurrent_confirm_or_discard() -> None:
    class _RacingDraftRepository(InMemoryDraftRepository):
        def __init__(self) -> None:
            super().__init__()
            self.race_status: DraftStatus = "confirmed"

        async def update(
            self, user_id: UUID, draft_id: UUID, draft: SessionDraft, *, payload_version: int
        ) -> StoredDraft:
            self.rows = [
                (
                    owner,
                    row.model_copy(update={"status": self.race_status})
                    if row.id == draft_id
                    else row,
                )
                for owner, row in self.rows
            ]
            return await super().update(user_id, draft_id, draft, payload_version=payload_version)

    chat = InMemoryChatRepository()
    drafts = _RacingDraftRepository()
    user_id = uuid4()
    conv = await chat.conversations.create(user_id, "Leg day", FROZEN_NOW)
    photo_msg = await chat.add(user_id, conv.id, ChatRole.USER, PHOTO_MESSAGE_LABEL, FROZEN_NOW)
    empty_payload = GymPayload(
        activities=[
            Exercise(
                exercise_id=uuid4(),
                name_as_typed="Leg Press",
                measure="load_reps",
                sets=[GymSet()],
                machine_new=MachineNew(label="Leg press", kind="leg press"),
            )
        ]
    ).model_dump(mode="json")
    stored = await drafts.add(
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
    )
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
    services = reply_services(chat, drafts=drafts)
    follow_msg = await chat.add(
        user_id, conv.id, ChatRole.USER, "3x10 60", FROZEN_NOW + timedelta(minutes=2)
    )

    drafts.race_status = "confirmed"
    assert (
        await try_fill_photo_draft(
            user_id, follow_msg, follow_draft, payload_version=9, services=services
        )
        is None
    )

    drafts.rows = [
        (owner, row.model_copy(update={"status": "pending"}) if row.id == stored.id else row)
        for owner, row in drafts.rows
    ]
    drafts.race_status = "discarded"
    assert (
        await try_fill_photo_draft(
            user_id, follow_msg, follow_draft, payload_version=9, services=services
        )
        is None
    )


async def test_fixed_not_yet_before_chitchat_emits_part_break_and_retry_db_rollback() -> None:
    chat = InMemoryChatRepository()
    store = PendingPhotoStore(clock=_SteppingClock())
    user_id = uuid4()
    conv = await chat.conversations.create(user_id, "Gym", FROZEN_NOW)
    reading = MachineReading(is_machine=True, kind="leg press", likely_exercises=["Leg Press"])
    msg = await send_photo_message(
        user_id,
        conv.id,
        "give me a plan, also hi!",
        clock=_SteppingClock(),
        chat=chat,
        conversations=chat.conversations,
    )
    plan_then_chat = reply_services(
        chat,
        pending_photos=store,
        machine_reader=_FakeMachineReader(result=reading),
        conversation=ScriptedConversation(
            intents=[[Intent(kind="request_plan"), Intent(kind="chitchat")]],
        ),
    )
    pending = AcceptedPhoto(
        image=ImageInput(data=b"x", media_type="image/jpeg"), text="give me a plan, also hi!"
    )
    events = [
        e
        async for e in run_photo_turn(
            user_id, msg, "Europe/Warsaw", plan_then_chat, pending=pending
        )
    ]
    assert ReplyChunk(PART_BREAK) in events

    # DB failure during retry_draft restores draft_failed and puts cached reading back.
    class _FailingDrafts(InMemoryDraftRepository):
        async def add(self, *args: Any, **kwargs: Any) -> StoredDraft:
            raise RuntimeError("db write failed")

    store.put_reading(user_id, msg.id, reading, "3x10 60")
    failed_part = (
        await save(
            user_id,
            msg,
            [Answer("Draft failed.", TemplateRef(id="draft_failed", version=1), (GYM_SPORT_ID,))],
            reply_services(chat),
        )
    ).messages[0]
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
    rollback_services = reply_services(
        chat,
        drafts=_FailingDrafts(),
        pending_photos=store,
        machine_resolver=resolver,
        conversation=ScriptedConversation(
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
            }
        ),
    )
    with pytest.raises(RuntimeError, match="db write failed"):
        await retry_draft(
            user_id, failed_part.id, timezone="Europe/Warsaw", services=rollback_services
        )
    assert store.pop_reading(user_id, msg.id) is not None


async def test_machine_choice_question_error_and_new_machine_branches() -> None:
    chat = InMemoryChatRepository()
    clarifications = InMemoryClarificationRepository()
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
    reading = MachineReading(is_machine=True, kind="leg press", likely_exercises=["Leg Press"])
    machine_id = uuid4()
    q_missing_reading = await clarifications.add(
        user_id,
        conv.id,
        msg.id,
        MACHINE_PURPOSE,
        Clarification(
            question="Which machine?",
            options=(
                ChoiceOption(
                    id=str(machine_id),
                    copy_key=MACHINE_CANDIDATE_COPY_KEY,
                    params={"label": "Technogym leg press"},
                ),
                ChoiceOption(
                    id=NEW_MACHINE_OPTION,
                    copy_key=MACHINE_NEW_COPY_KEY,
                ),
            ),
            pending="Waiting on machine",
        ),
        created_at=FROZEN_NOW,
    )
    with pytest.raises(ClarificationNotFoundError):
        await answer_photo_choice(
            user_id,
            q_missing_reading,
            str(machine_id),
            timezone="Europe/Warsaw",
            services=reply_services(chat, clarifications=clarifications),
        )

    @dataclass
    class _ResumeResolver:
        drafted: MachineDrafted
        raise_unknown: bool = False
        resolved_new: int = 0

        async def resolve(
            self,
            user_id: UUID,
            reading: MachineReading,
            *,
            timezone: str,
            sets: Sequence[GymSet] | None = None,
        ) -> MachineResolution:
            return self.drafted

        async def resolve_with_machine(
            self,
            user_id: UUID,
            reading: MachineReading,
            *,
            machine_id: UUID,
            sets: Sequence[GymSet] | None = None,
        ) -> MachineDrafted:
            if self.raise_unknown:
                raise UnknownMachineError(machine_id)
            return self.drafted

        async def resolve_as_new(
            self,
            user_id: UUID,
            reading: MachineReading,
            *,
            sets: Sequence[GymSet] | None = None,
        ) -> MachineDrafted:
            self.resolved_new += 1
            return self.drafted

    drafted = MachineDrafted(
        payload=GymPayload(
            activities=[
                Exercise(
                    exercise_id=uuid4(),
                    name_as_typed="Leg Press",
                    measure="load_reps",
                    sets=[GymSet()],
                    machine_new=MachineNew(label="Leg press 2", kind="leg press"),
                )
            ]
        )
    )
    assert isinstance(
        await resume_machine_choice(
            user_id,
            msg,
            reading,
            NEW_MACHINE_OPTION,
            timezone="Europe/Warsaw",
            services=reply_services(chat, machine_resolver=None),
        ),
        ReplyFailed,
    )

    extraction = GymExtraction(
        occurred_on=FROZEN_NOW.date(),
        date_source="assumed_today",
        activities=[
            ExtractedExercise(
                name="Leg press", sets=3, reps=10, load=ExtractedLoad(original="60", value=60)
            )
        ],
    )
    resolver = _ResumeResolver(drafted=drafted)
    new_ans = await resume_machine_choice(
        user_id,
        msg,
        reading,
        NEW_MACHINE_OPTION,
        timezone="Europe/Warsaw",
        services=reply_services(
            chat,
            machine_resolver=resolver,
            conversation=ScriptedConversation(sport_extractions={GYM_SPORT_ID: extraction}),
        ),
    )
    assert isinstance(new_ans, Answer)
    assert resolver.resolved_new == 1

    with pytest.raises(UnknownOptionError):
        await resume_machine_choice(
            user_id,
            msg,
            reading,
            "not-a-uuid",
            timezone="Europe/Warsaw",
            services=reply_services(
                chat,
                machine_resolver=resolver,
                conversation=ScriptedConversation(sport_extractions={GYM_SPORT_ID: extraction}),
            ),
        )

    bad_ctx_q = await clarifications.add(
        user_id,
        conv.id,
        msg.id,
        MACHINE_PURPOSE,
        Clarification(
            question="Which machine?",
            options=(
                ChoiceOption(
                    id=str(machine_id),
                    copy_key=MACHINE_CANDIDATE_COPY_KEY,
                    params={"label": "Technogym leg press"},
                ),
            ),
            pending="Waiting on machine",
            context={"reading": reading.model_dump(mode="json")},
        ),
        created_at=FROZEN_NOW,
    )
    # 1) extract failure propagates through answer() -> clarification.py ReplyFailed branch
    failed_outcome = await answer_clarification(
        user_id,
        bad_ctx_q.id,
        [str(machine_id)],
        timezone="Europe/Warsaw",
        services=reply_services(
            chat,
            clarifications=clarifications,
            machine_resolver=resolver,
            conversation=ScriptedConversation(extract_outcomes=[LlmCallOutcome.ERROR]),
        ),
    )
    assert isinstance(failed_outcome, ReplyFailed)

    # 2) UnknownMachineError from resolve_with_machine -> ClarificationNotFoundError
    unknown_resolver = _ResumeResolver(drafted=drafted, raise_unknown=True)
    with pytest.raises(ClarificationNotFoundError):
        await answer_photo_choice(
            user_id,
            bad_ctx_q,
            str(machine_id),
            timezone="Europe/Warsaw",
            services=reply_services(
                chat,
                clarifications=clarifications,
                machine_resolver=unknown_resolver,
                conversation=ScriptedConversation(sport_extractions={GYM_SPORT_ID: extraction}),
            ),
        )
