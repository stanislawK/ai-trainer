"""The `chats`, `draft` and `draft-question` seed scenarios on PostgreSQL (ADR-0013, ADR-0015,
#883): seeded through `make seed`'s own `main`, then used through the real app's routes. In the
`seed_users` group, as every test creates the same seed users."""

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
from ai_trainer.application.reply.settle import same_session_question
from ai_trainer.domain.sports.registry import default_sport_registry
from ai_trainer.domain.training import SessionDraft, continuity
from ai_trainer.llm.conversation import LlmConversation, build_prompt_registry
from ai_trainer.settings import Settings
from tests.activity_support import STORES
from tests.chat_support import FROZEN_NOW
from tests.integration.test_seed_sports import App, Factory, command, rows_of, seeded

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
        "fitness",
        "fitness-draft",
        "stats",
        "circuit-draft",
        "two-names",
    )

    assert not await rows_of(db_session_factory, LlmCallOrm, user.id)
