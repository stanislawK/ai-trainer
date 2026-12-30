"""The training board and wall angle of a climb (PRD 0015 B55, ADR-0022, ADR-0027, ticket #982):
kept only as the athlete stated them, and a climb on a board is never read against a gym's
grading, so its bare number gets no scale."""

import re
from datetime import date
from typing import Any
from uuid import uuid4

import pytest
from pydantic import JsonValue, ValidationError

from ai_trainer.domain.sports.base import withdraw_payload
from ai_trainer.domain.sports.climbing.extraction import (
    ClimbingExtraction,
    ClimbingQuestion,
)
from ai_trainer.domain.sports.climbing.normalize import reread_climbing_grades
from ai_trainer.domain.sports.climbing.payload import (
    CLIMBING_PAYLOAD_VERSION,
    ClimbingActivity,
    ClimbingPayload,
    Grade,
)
from ai_trainer.domain.venues import Discipline, NumbersGrading, StandardGrading, Venue
from tests.chat_support import ScriptedConversation
from tests.unit.test_chat_draft_card import _CLIMB_INTENTS, _cards, _client, _final, _logged

_MURALL = Venue(
    id=uuid4(),
    name="Murall",
    disciplines=(Discipline.BOULDER, Discipline.LEAD),
    boulder_grading=NumbersGrading(min=1, max=9),
    route_grading=StandardGrading(scale="uiaa"),
)
_MOONBOARD: dict[str, Any] = {"kind": "boulder", "count": 3, "grade": "6B+", "board": "MoonBoard"}


def _extraction(*climbs: dict[str, Any]) -> ClimbingExtraction:
    return ClimbingExtraction.model_validate(
        {"occurred_on": "2026-10-02", "date_source": "assumed_today", "activities": list(climbs)}
    )


# AC 1
def test_a_board_log_drafts_its_board_and_angle() -> None:
    extraction = _extraction({**_MOONBOARD, "angle": 40})

    [climb] = extraction.to_payload().activities

    assert (climb.kind, climb.count, climb.board, climb.angle) == ("boulder", 3, "MoonBoard", 40)
    assert climb.grade == Grade(original="6B+", scale="font")


@pytest.mark.parametrize(
    ("climb", "meta"),
    [
        ({**_MOONBOARD, "angle": 40}, "MoonBoard · 40° · Boulder"),
        (_MOONBOARD, "MoonBoard · Boulder"),
        ({**_MOONBOARD, "board": None, "angle": 0}, "0° · Boulder"),
    ],
    ids=["both", "no-angle", "no-board"],
)
async def test_the_draft_card_shows_the_board_and_angle(climb: dict[str, Any], meta: str) -> None:
    client, user_id, chat, _ = _client(
        ScriptedConversation(intents=_CLIMB_INTENTS, extractions=[_extraction(climb)])
    )
    asked = await _logged(chat, user_id)

    [card] = _cards(_final(client.get(f"/messages/{asked.id}/reply").text))

    [row] = re.findall(r"<li.*?</li>", card, re.S)
    assert f">{meta}</span>" in row


# AC 2
def test_a_board_without_an_angle_has_none() -> None:
    [climb] = _extraction(_MOONBOARD).to_payload().activities

    assert (climb.board, climb.angle) == ("MoonBoard", None)


@pytest.mark.parametrize("angle", [-5, 110, 42.5, "steep"])
def test_an_unusable_extracted_angle_is_dropped(angle: object) -> None:
    [climb] = _extraction({**_MOONBOARD, "angle": angle}).to_payload().activities

    assert (climb.board, climb.angle) == ("MoonBoard", None)


@pytest.mark.parametrize("angle", [-1, 91, 42.5])
def test_the_payload_rejects_an_angle_outside_0_to_90(angle: float) -> None:
    for edge in (0, 90):
        assert ClimbingActivity(kind="boulder", count=1, angle=edge).angle == edge
    with pytest.raises(ValidationError):
        ClimbingActivity.model_validate({"kind": "boulder", "count": 1, "angle": angle})


def test_a_board_is_kept_as_typed_and_a_blank_one_is_none() -> None:
    boards = [
        ClimbingActivity(kind="boulder", count=1, board=typed).board
        for typed in (" Kilter ", "  ", None)
    ]

    assert boards == ["Kilter", None, None]


def test_a_board_draft_reads_back_as_its_extraction() -> None:
    extraction = _extraction({**_MOONBOARD, "angle": 40}, {"kind": "lead", "count": 1, "angle": 15})

    read = ClimbingExtraction.from_draft(
        extraction.to_payload().model_dump(mode="json"),
        occurred_on=date(2026, 10, 2),
        date_source="assumed_today",
        envelope=extraction.envelope(),
    )

    assert read == extraction
    assert read.activities[0].board == "MoonBoard"


# AC 3
def test_a_bare_number_on_a_board_gets_no_scale_at_a_numbers_gym() -> None:
    payload = _extraction(
        {**_MOONBOARD, "grade": "6"},
        _MOONBOARD,
        {"kind": "boulder", "count": 1, "grade": "6"},
        {"kind": "lead", "count": 1, "grade": "VI+", "board": "Kilter"},
    ).to_payload()

    reread = reread_climbing_grades(payload.model_dump(mode="json"), _MURALL)

    scales = [climb.grade.scale for climb in reread.activities if climb.grade is not None]
    assert scales == [None, "font", "gym", None]


# AC 5
def test_an_older_log_is_still_withdrawn_from_a_session() -> None:
    """A log confirmed as version 1 or 2 has neither field; its session may since be version 3."""
    older: dict[str, JsonValue] = {
        "kind": "boulder",
        "count": 1,
        "grade": {"original": "6A", "scale": "font"},
    }
    session = ClimbingPayload.model_validate(
        {"activities": [older, {**older, "board": "MoonBoard", "angle": 40}]}
    )

    left = withdraw_payload(
        ClimbingPayload, session.model_dump(mode="json"), {"activities": [older]}
    )

    assert isinstance(left, ClimbingPayload)
    assert CLIMBING_PAYLOAD_VERSION == 3
    assert [climb.board for climb in left.activities] == ["MoonBoard"]


# /code-review on #982: the answered grade is matched in any case, which could reach a board climb.
def test_answering_routes_leaves_a_board_climb_a_boulder() -> None:
    log = _extraction({**_MOONBOARD, "grade": "7A"}, {"kind": "boulder", "count": 2, "grade": "7a"})
    question = ClimbingQuestion.model_validate(
        {"readings": [{"kind": "boulder", "grade": "7a"}, {"kind": "lead", "grade": "7a"}]}
    )
    [routes] = [option for option in question.options() if option.id == "lead"]

    climbs = log.answered(routes).activities

    assert [(climb.kind, climb.board) for climb in climbs] == [
        ("boulder", "MoonBoard"),
        ("lead", None),
    ]
