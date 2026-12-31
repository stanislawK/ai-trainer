"""The `chats`, `draft`, `draft-question`, `climbing-gym-question`, `climbing-arrival`,
`climbing-arrival-directory` and `climbing-correction` seed scenarios on PostgreSQL
(ADR-0013, ADR-0015, #883, #981, #1026, #1027, #1028): seeded through `make seed`'s
own `main`, then used through the real app's routes. In the `seed_users` group, as every test
creates the same seed users."""

import re
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import httpx2
import pytest
from sqlalchemy import select

from ai_trainer import main as app_main
from ai_trainer.adapters.orm import (
    ChatMessageOrm,
    ClarificationOrm,
    ConversationOrm,
    CyclingRideOrm,
    LlmCallOrm,
    SessionDraftOrm,
    TrainingSessionOrm,
)
from ai_trainer.adapters.training_session_repository import SqlAlchemyTrainingSessionRepository
from ai_trainer.adapters.venue_repository import SqlAlchemyVenueRepository
from ai_trainer.application.exercise_resolution import ResolutionLimits, ResolveExercises
from ai_trainer.application.ports.exercises import ExerciseNamesPort
from ai_trainer.application.reply.settle import same_session_question, venue_question
from ai_trainer.application.reply.venue_proposal import proposal_question
from ai_trainer.application.venue_settling import ClimbingVenueSettler
from ai_trainer.application.venues import MyGyms
from ai_trainer.domain.sports.climbing.arrival import read_arrival
from ai_trainer.domain.sports.gym.names import unsettled
from ai_trainer.domain.sports.gym.payload import GymPayload
from ai_trainer.domain.sports.registry import default_sport_registry
from ai_trainer.domain.training import SessionDraft, continuity
from ai_trainer.llm.conversation import LlmConversation, build_prompt_registry
from ai_trainer.settings import Settings
from tests.activity_support import STORES
from tests.chat_support import FROZEN_NOW
from tests.integration.test_seed_sports import App, Factory, command, rows_of, seeded
from tests.picker_support import ScriptedPicker

__all__ = ["command"]

_PROMPTS = Path(app_main.__file__).parent / "llm" / "prompts"


async def test_chats_lists_recent_conversations_all_answered(
    db_session_factory: Factory, tmp_path: Path
) -> None:
    user, app = await seeded(db_session_factory, tmp_path, "chats")

    conversations = await rows_of(db_session_factory, ConversationOrm, user.id)
    assert len(conversations) >= 3
    listed = app.page()
    for conversation in conversations:
        age = FROZEN_NOW - conversation.last_message_at
        assert timedelta(days=1) <= age <= timedelta(days=12)
        assert conversation.title
        assert f'data-conversation-row="{conversation.id}"' in listed
        assert "/reply" not in app.page(f"/c/{conversation.id}")
        messages = await rows_of(
            db_session_factory, ChatMessageOrm, user.id, ChatMessageOrm.created_at
        )
        roles = [m.role for m in messages if m.conversation_id == conversation.id]
        assert roles
        assert roles == ["user", "assistant"] * (len(roles) // 2)


async def _pending_ride(factory: Factory, tmp_path: Path) -> tuple[App, SessionDraftOrm, str]:
    """A fresh `draft` run: its app, its draft and the page `/` opens."""
    user, app = await seeded(factory, tmp_path, "draft")
    (draft,) = await rows_of(factory, SessionDraftOrm, user.id)
    return app, draft, app.page()


async def _rides(factory: Factory, draft: SessionDraftOrm) -> list[CyclingRideOrm]:
    return await rows_of(factory, CyclingRideOrm, draft.user_id)


async def test_draft_is_a_pending_ride_that_confirms_edits_and_discards(
    db_session_factory: Factory, tmp_path: Path
) -> None:
    app, draft, page = await _pending_ride(db_session_factory, tmp_path)
    assert draft.status == "pending"
    assert f'data-draft-id="{draft.id}"' in page
    for shown in ("Avg power", " W<", "Avg HR", " bpm<", "Load"):
        assert shown in page
    assert not await _rides(db_session_factory, draft)

    assert "data-confirmed-draft" in app.post(f"/drafts/{draft.id}/confirm")
    (ride,) = await _rides(db_session_factory, draft)
    assert ride.avg_watts
    assert ride.avg_hr
    assert ride.training_load

    app, draft, _ = await _pending_ride(db_session_factory, tmp_path)
    app.post(f"/drafts/{draft.id}/edit", {"activities.0.moving_time_min": "95"})
    app.post(f"/drafts/{draft.id}/confirm")
    (edited,) = await _rides(db_session_factory, draft)
    assert (edited.moving_time_min, edited.avg_watts) == (95, ride.avg_watts)

    app, draft, _ = await _pending_ride(db_session_factory, tmp_path)
    assert "Draft discarded" in app.post(f"/drafts/{draft.id}/discard")
    assert not await _rides(db_session_factory, draft)


@pytest.mark.parametrize(("choice", "sessions"), [("add", 1), ("new", 2)])
async def test_draft_question_card_can_be_answered(
    db_session_factory: Factory, tmp_path: Path, choice: str, sessions: int
) -> None:
    user, app = await seeded(db_session_factory, tmp_path, "draft-question")
    (pending,) = [
        d
        for d in await rows_of(db_session_factory, SessionDraftOrm, user.id)
        if d.status == "pending"
    ]
    (question,) = await rows_of(db_session_factory, ClarificationOrm, user.id)
    (earlier,) = await rows_of(db_session_factory, TrainingSessionOrm, user.id)

    # The question the app itself would have asked of this log, after this session.
    sessions_read = SqlAlchemyTrainingSessionRepository(db_session_factory, stores=STORES)
    latest = await sessions_read.latest_in_sport(user.id, "cycling")
    assert latest is not None
    stored = SessionDraft.model_validate(pending.draft)
    async with db_session_factory() as db:
        log = await db.scalar(select(ChatMessageOrm).where(ChatMessageOrm.id == pending.message_id))
    assert log is not None
    window = timedelta(minutes=Settings().session_merge_window_min)
    assert continuity(stored, log.created_at, latest, window) == "ask"
    # The app's own service picks the reply's version, so a bump there fails this test.
    registry = build_prompt_registry(_PROMPTS, default_sport_registry())
    service = cast(LlmConversation, SimpleNamespace(_registry=registry))
    reply = LlmConversation.same_session_question(service)
    text = reply.text
    conversation = SimpleNamespace(same_session_question=lambda: reply)
    expected = same_session_question(
        stored,
        latest,
        SimpleNamespace(conversation=conversation),  # type: ignore[arg-type]  # all it reads
    )
    assert question.clarification == expected.model_dump(mode="json")
    assert question.status == "open"

    page = app.page(f"/c/{pending.conversation_id}")
    assert text.strip() in page
    offered = re.findall(r'data-choice-option="([^"]+)"', page)
    assert offered == [option.id for option in expected.options] == [str(earlier.id), "new"]

    option = str(earlier.id) if choice == "add" else "new"
    app.post(f"/clarifications/{question.id}/answer", {"option_ids": option})
    app.post(f"/drafts/{pending.id}/confirm")

    saved = await rows_of(db_session_factory, TrainingSessionOrm, user.id)
    assert len(saved) == sessions
    assert len(await rows_of(db_session_factory, CyclingRideOrm, user.id)) == 2


async def test_climbing_gym_question_asks_what_the_app_would(
    db_session_factory: Factory, tmp_path: Path
) -> None:
    user, app = await seeded(db_session_factory, tmp_path, "climbing-gym-question")
    questions = {
        row.purpose: row for row in await rows_of(db_session_factory, ClarificationOrm, user.id)
    }
    assert set(questions) == {"same_session", "venue"}
    gyms = await SqlAlchemyVenueRepository(db_session_factory).list(user.id)
    drafts = await rows_of(db_session_factory, SessionDraftOrm, user.id)
    asking = next(draft for draft in drafts if draft.id == questions["venue"].draft_id)

    # The question the app itself would have asked of this log, with these gyms.
    settler = ClimbingVenueSettler(cast(MyGyms, None))  # the pure check reads no list
    fitting = settler.fitting_gyms(SessionDraft.model_validate(asking.draft), gyms)
    registry = build_prompt_registry(_PROMPTS, default_sport_registry())
    reply = LlmConversation.venue_question(
        cast(LlmConversation, SimpleNamespace(_registry=registry))
    )
    services = SimpleNamespace(
        conversation=SimpleNamespace(venue_question=lambda: reply),
        max_clarification_options=Settings().max_clarification_options,
    )
    expected = venue_question(fitting, services)  # type: ignore[arg-type]  # all it reads
    assert expected is not None
    assert questions["venue"].clarification == expected.model_dump(mode="json")

    # "New session" on the other draft asks the same of it.
    settled = app.post(
        f"/clarifications/{questions['same_session'].id}/answer", {"option_ids": "new"}
    )
    offered = re.findall(r'data-choice-option="([^"]+)"', settled)
    assert offered == [option.id for option in expected.options]


async def test_climbing_arrival_asks_what_the_app_would(
    db_session_factory: Factory, tmp_path: Path
) -> None:
    user, app = await seeded(db_session_factory, tmp_path, "climbing-arrival")
    gyms = await SqlAlchemyVenueRepository(db_session_factory).list(user.id)
    [murall] = [gym.id for gym in gyms if gym.name == "Murall"]
    messages = {row.id: row for row in await rows_of(db_session_factory, ChatMessageOrm, user.id)}
    questions = await rows_of(db_session_factory, ClarificationOrm, user.id)
    registry = build_prompt_registry(_PROMPTS, default_sport_registry())
    reply = LlmConversation.venue_proposal(
        cast(LlmConversation, SimpleNamespace(_registry=registry))
    )

    expected = {"murall": murall, "eiger Wroclaw": None}
    assert len(questions) == len(expected)
    for question in questions:
        # What the app itself reads in this message, and would have asked.
        arrival = read_arrival(messages[question.message_id].text)
        assert arrival is not None
        asked = proposal_question(reply.text, "climbing", arrival, expected.pop(arrival.name))
        assert question.clarification == asked.model_dump(mode="json")
        assert (question.purpose, question.status) == ("venue_proposal", "open")
        assert reply.text.strip() in app.page(f"/c/{question.conversation_id}")


async def test_climbing_arrival_directory_looks_the_gyms_up(
    db_session_factory: Factory, tmp_path: Path
) -> None:
    user, app = await seeded(db_session_factory, tmp_path, "climbing-arrival-directory")
    messages = {row.id: row for row in await rows_of(db_session_factory, ChatMessageOrm, user.id)}

    offered = {}
    for question in await rows_of(db_session_factory, ClarificationOrm, user.id):
        arrival = read_arrival(messages[question.message_id].text)
        assert arrival is not None
        asked = question.clarification
        named = [option["params"].get("name") for option in asked["options"]]
        offered[arrival.name] = (asked["context"]["name"], named)
        assert asked["question"].strip() in app.page(f"/c/{question.conversation_id}")

    assert offered == {
        "eiger Wroclaw": ("Eiger", [None]),
        "Murall": ("Murall", ["Murall Annopol", "Murall Górczewska", "Murall Krakowska", None]),
        "Makak": ("Makak", [None]),
    }


async def test_climbing_correction_asks_what_the_app_would(
    db_session_factory: Factory, tmp_path: Path
) -> None:
    user, app = await seeded(db_session_factory, tmp_path, "climbing-correction")
    (draft,) = await rows_of(db_session_factory, SessionDraftOrm, user.id)
    (question,) = await rows_of(db_session_factory, ClarificationOrm, user.id)
    opener, _ = await rows_of(
        db_session_factory, ChatMessageOrm, user.id, ChatMessageOrm.created_at
    )

    # An arrival, read as a gym log whose one exercise the app itself would ask about.
    assert read_arrival(opener.text) is not None
    assert (draft.sport_id, draft.status, draft.message_id) == ("gym", "pending", opener.id)
    registry = build_prompt_registry(_PROMPTS, default_sport_registry())
    service = cast(LlmConversation, SimpleNamespace(_registry=registry))
    [exercise] = unsettled(GymPayload.model_validate(draft.draft["payload"]))
    settler = ResolveExercises(
        cast(ExerciseNamesPort, None),  # the question alone reads no list
        ScriptedPicker(),
        question=lambda: LlmConversation.exercise_question(service),
        limits=ResolutionLimits(near_match=0.75, candidate_floor=0.25, shortlist_size=4),
    )
    asked = settler.question_for(exercise.name_as_typed, ())
    assert question.clarification == asked.model_dump(mode="json")
    assert (question.purpose, question.status, question.draft_id) == ("exercise", "open", draft.id)

    page = app.page()
    assert re.findall(r'data-choice-option="([^"]+)"', page) == ["keep"]
    assert "lead climbing" in page


async def test_seeding_every_scenario_makes_no_model_call(
    db_session_factory: Factory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def refuse(*_: object, **__: object) -> None:
        pytest.fail("seeding sent a request")

    monkeypatch.setattr(httpx2.AsyncClient, "send", refuse)

    user, _ = await seeded(
        db_session_factory,
        tmp_path,
        "gym",
        "climbing",
        "cycling",
        "chats",
        "draft",
        "draft-question",
        "climbing-arrival",
        "climbing-arrival-directory",
        "climbing-correction",
        "climbing-gym-question",
        "fitness",
        "fitness-draft",
        "stats",
        "circuit-draft",
        "two-names",
    )

    assert not await rows_of(db_session_factory, LlmCallOrm, user.id)
