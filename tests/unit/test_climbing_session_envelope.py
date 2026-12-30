"""A climbing log's length and effort reach the session draft's envelope (PRD 0015 B1, B41,
ADR-0022, ticket #964), read by the table and the duration reading gym uses."""

from datetime import date
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ai_trainer.domain.chat import ChatRole
from ai_trainer.domain.clarification import ChoiceOption
from ai_trainer.domain.conversation import Intent
from ai_trainer.domain.sports.base import SessionEnvelope
from ai_trainer.domain.sports.climbing.extraction import ClimbingExtraction, ExtractedClimb
from ai_trainer.web.templating import build_templates
from tests.chat_support import (
    FROZEN_NOW,
    InMemoryChatRepository,
    InMemoryDraftRepository,
    ScriptedConversation,
    include_chat,
    sign_in_as,
)

_LOG = "5 boulders, 2 h, felt hard"
_BOULDERS: dict[str, Any] = {"kind": "boulder", "count": 5}
_TWO_HOURS = {"value": 2, "unit": "h"}


def _climbing(*climbs: dict[str, Any], **session: Any) -> ClimbingExtraction:
    return ClimbingExtraction.model_validate(
        {
            "occurred_on": date(2026, 10, 2),
            "date_source": "assumed_today",
            "activities": list(climbs) or [_BOULDERS],
            **session,
        }
    )


async def _drafted(extraction: ClimbingExtraction) -> tuple[int | None, int | None]:
    """The length and RPE of the draft stored after `extraction` answered the log."""
    app = FastAPI()
    drafts = InMemoryDraftRepository()
    conversation = ScriptedConversation(
        intents=[[Intent(kind="log_session", sport="climbing")]], extractions=[extraction]
    )
    chat: InMemoryChatRepository = include_chat(
        app, build_templates(), conversation=conversation, drafts=drafts
    )
    user = sign_in_as(app)
    asked = await chat.add(
        user.id, await chat.conversation_of(user.id), ChatRole.USER, _LOG, FROZEN_NOW
    )

    TestClient(app).get(f"/messages/{asked.id}/reply")

    (stored,) = drafts.all_of(user.id)
    return stored.draft.duration_min, stored.draft.rpe


async def test_a_climbing_draft_carries_the_session_duration_and_rpe() -> None:
    assert await _drafted(_climbing(session_duration=_TWO_HOURS, effort="hard")) == (120, 7)


async def test_a_stated_rpe_wins_over_an_effort_word() -> None:
    assert await _drafted(_climbing(effort="hard", rpe=9)) == (None, 9)


async def test_a_climbing_log_with_neither_leaves_both_empty() -> None:
    assert await _drafted(_climbing()) == (None, None)


def test_a_climb_has_no_effort_field() -> None:
    """Effort is the session's alone, so one hard climb has nowhere to put its own."""
    one_hard = _climbing(_BOULDERS, {"kind": "boulder", "count": 1, "effort": "max"}, effort="easy")

    assert not {"effort", "rpe"} & set(ExtractedClimb.model_fields)
    assert one_hard.envelope() == SessionEnvelope(rpe=3)


def test_an_answered_reading_keeps_length_and_effort() -> None:
    asked_about = _climbing(
        {"kind": "boulder", "count": 5, "grade": "6a"}, session_duration=_TWO_HOURS, effort="hard"
    )

    answered = asked_about.answered(
        ChoiceOption(id="lead", copy_key="climbing_reading_lead", params={"grade": "6a"})
    )

    assert [climb.kind for climb in answered.to_payload().climbs] == ["lead"]
    assert answered.envelope() == SessionEnvelope(duration_min=120, rpe=7)


@pytest.mark.parametrize(
    "session",
    [{"session_duration": {"value": 25, "unit": "h"}}, {"rpe": 11}, {"rpe": 0}, {"effort": "ok"}],
    ids=["over_a_day", "rpe_11", "rpe_0", "unknown_word"],
)
def test_a_value_the_session_cannot_hold_is_refused(session: dict[str, Any]) -> None:
    """Refused on the model's own output, so it is sent back rather than failing at the draft."""
    with pytest.raises(ValueError, match=next(iter(session))):
        _climbing(**session)
