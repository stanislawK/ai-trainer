"""Climbing drills beside climbs (PRD 0015 B56, ADR-0022, ADR-0032, ticket #983): a hangboard,
campus board or 4x4 set keeps only the measures the athlete stated, and nothing that reads or
edits climbs reads or changes it."""

import re
from datetime import UTC, date, datetime
from typing import Any, cast
from uuid import uuid4

import pytest
from pydantic import JsonValue, ValidationError

from ai_trainer.application.session_history import ClimbingSessionEdit
from ai_trainer.application.venue_settling import ClimbingVenueSettler
from ai_trainer.application.venues import MyGyms
from ai_trainer.domain.history import SessionNotEditableError, StoredClimbingSession
from ai_trainer.domain.sports.base import extend_payload, withdraw_payload
from ai_trainer.domain.sports.climbing.edit import apply_climbing_edit
from ai_trainer.domain.sports.climbing.extraction import (
    ClimbingExtraction,
    ClimbingQuestion,
    recent_kinds,
)
from ai_trainer.domain.sports.climbing.normalize import reread_climbing_grades
from ai_trainer.domain.sports.climbing.payload import ClimbingPayload
from ai_trainer.domain.training import SessionDraft, SessionSpan
from ai_trainer.domain.venues import Discipline, NumbersGrading, Venue
from tests.chat_support import ScriptedConversation
from tests.unit.test_chat_draft_card import _CLIMB_INTENTS, _cards, _client, _final, _logged
from tests.unit.test_climbing_history import _FakeClimbing
from tests.unit.test_session_history import FakeEditor

_MURALL = Venue(
    id=uuid4(),
    name="Murall",
    disciplines=(Discipline.BOULDER,),
    boulder_grading=NumbersGrading(min=1, max=9),
)
# "Hangboard 5 x 10 s on 20 mm", as the model returns it.
_HANGBOARD: dict[str, Any] = {
    "type": "drill",
    "name": "Hangboard",
    "sets": 5,
    "work": {"value": 10, "unit": "s"},
    "edge_mm": 20,
}
_SIX: dict[str, Any] = {"kind": "boulder", "count": 2, "grade": "6"}
_STORED_HANGBOARD: dict[str, Any] = {
    "type": "drill",
    "name": "Hangboard",
    "sets": 5,
    "reps": None,
    "work_s": 10,
    "rest_s": None,
    "edge_mm": 20,
    "added_load_kg": None,
}
_STORED_SIX: dict[str, Any] = {
    "kind": "boulder",
    "count": 2,
    "grade": {"original": "6", "scale": "gym", "french": None, "ordinal": None},
}


def _extraction(*activities: dict[str, Any]) -> ClimbingExtraction:
    return ClimbingExtraction.model_validate(
        {
            "occurred_on": "2026-10-02",
            "date_source": "assumed_today",
            "activities": list(activities),
        }
    )


def _payload(*activities: dict[str, Any]) -> dict[str, JsonValue]:
    return {"sport": "climbing", "activities": list(activities)}


def _saved(*activities: dict[str, Any]) -> list[dict[str, Any]]:
    """The activities as the payload stores them."""
    dumped = ClimbingPayload.model_validate(_payload(*activities)).model_dump(mode="json")
    return cast(list[dict[str, Any]], dumped["activities"])


def _drill(**measures: Any) -> dict[str, Any]:
    """An extracted drill's stored measures, those it has."""
    log = _extraction({"type": "drill", "name": "Hangboard", **measures})
    [stored] = log.to_payload().model_dump(mode="json")["activities"]
    return {
        name: value
        for name, value in stored.items()
        if value is not None and name not in ("type", "name")
    }


async def _draft_rows(*activities: dict[str, Any]) -> list[str]:
    client, user_id, chat, _ = _client(
        ScriptedConversation(intents=_CLIMB_INTENTS, extractions=[_extraction(*activities)])
    )
    asked = await _logged(chat, user_id)
    [card] = _cards(_final(client.get(f"/messages/{asked.id}/reply").text))
    return [
        " ".join(re.sub(r"<[^>]+>", " ", row).split())
        for row in re.findall(r"<li.*?</li>", card, re.S)
    ]


# AC 1
async def test_a_hangboard_log_drafts_only_its_stated_measures() -> None:
    [stored] = _extraction(_HANGBOARD).to_payload().model_dump(mode="json")["activities"]

    assert stored == _STORED_HANGBOARD
    assert await _draft_rows(_HANGBOARD) == ["Hangboard 5 sets · 10 s on · 20 mm edge"]


async def test_the_draft_card_shows_every_stated_measure_after_the_climbs() -> None:
    full = {
        **_HANGBOARD,
        "sets": 1,
        "reps": 8,
        "work": {"value": 90, "unit": "s"},
        "rest": {"value": 3, "unit": "min"},
        "edge_mm": 7.5,
        "added_load": {"value": 10},
    }

    assert await _draft_rows(full, _SIX) == [
        "2 \N{MULTIPLICATION SIGN} 6 Boulder",
        "Hangboard 1 set · 8 reps · 90 s on · 3 min rest · 7.5 mm edge · +10 kg",
    ]


@pytest.mark.parametrize(
    ("measures", "stored"),
    [
        ({"rest": {"value": 1.5, "unit": "min"}}, {"rest_s": 90}),
        ({"added_load": {"value": 7.5, "unit": "kg"}}, {"added_load_kg": 7.5}),
        ({"added_load": {"value": 20, "unit": "lb"}}, {"added_load_kg": 9.07}),
        ({"added_load": {"value": 5, "unit": None}}, {"added_load_kg": 5}),
    ],
    ids=["minutes", "kg", "lb", "no-unit"],
)
def test_code_converts_a_drills_units(measures: dict[str, Any], stored: dict[str, Any]) -> None:
    assert _drill(**measures) == stored


@pytest.mark.parametrize(
    "measures",
    [
        {"sets": 0},
        {"reps": "many"},
        {"work": {"value": 0, "unit": "s"}},
        {"work": {"value": 0.2, "unit": "s"}},
        {"rest": {"value": 30, "unit": "h"}},
        {"edge_mm": -20},
        {"edge_mm": float("inf")},
        {"added_load": {"value": -5, "unit": "kg"}},
        {"added_load": {"value": 0.001, "unit": "kg"}},
    ],
)
def test_an_unusable_measure_is_dropped_and_the_drill_still_drafts(
    measures: dict[str, Any],
) -> None:
    assert _drill(**measures) == {}


def test_a_drills_name_is_trimmed_and_never_blank() -> None:
    [drill] = _saved({"type": "drill", "name": " Campus board "})

    assert drill["name"] == "Campus board"
    with pytest.raises(ValidationError):
        ClimbingPayload.model_validate(_payload({"type": "drill", "name": "  "}))
    # Refused while the model can still retry, not when the draft is built.
    with pytest.raises(ValidationError):
        _extraction({"type": "drill", "name": "  "})


# AC 2a
def test_a_log_with_climbs_and_a_drill_keeps_both() -> None:
    rested = {
        **_HANGBOARD,
        "rest": {"value": 180, "unit": "s"},
        "added_load": {"value": 5, "unit": "kg"},
    }
    log = _extraction(_SIX, rested, {"kind": "lead", "count": 1, "grade": "6a"})

    payload = log.to_payload().model_dump(mode="json")
    read = ClimbingExtraction.from_draft(
        payload,
        occurred_on=date(2026, 10, 2),
        date_source="assumed_today",
        envelope=log.envelope(),
    )

    assert [entry["type"] for entry in payload["activities"]] == ["climb", "drill", "climb"]
    assert payload["activities"][1] == {**_STORED_HANGBOARD, "rest_s": 180, "added_load_kg": 5}
    assert read == log


# AC 2b
def test_undoing_an_added_drill_log_restores_the_session() -> None:
    before = _payload(_STORED_SIX)
    added = _payload(_STORED_HANGBOARD)

    both = extend_payload(ClimbingPayload, before, added).model_dump(mode="json")
    left = withdraw_payload(ClimbingPayload, both, added).model_dump(mode="json")

    assert both["activities"] == _saved(_STORED_SIX, _STORED_HANGBOARD)
    assert left["activities"] == _saved(_STORED_SIX)


# AC 3
@pytest.mark.parametrize("drill_first", [True, False], ids=["drill-first", "climb-first"])
def test_editing_a_climb_leaves_the_drill_unchanged(drill_first: bool) -> None:
    edit: JsonValue = {"count": "3", "grade": "7"}
    posted: JsonValue = {"count": "9"}
    entries, edits = [_STORED_HANGBOARD, _STORED_SIX], [posted, edit]
    if not drill_first:
        entries, edits = entries[::-1], edits[::-1]

    edited = apply_climbing_edit(_payload(*entries), {"activities": edits}, venue=_MURALL)

    after = {entry.type: entry.model_dump(mode="json") for entry in edited.activities}
    assert [entry.type for entry in edited.activities] == [
        entry.get("type", "climb") for entry in entries
    ]
    assert after["drill"] == _STORED_HANGBOARD
    assert (after["climb"]["count"], after["climb"]["grade"]["original"]) == (3, "7")


# AC 1 (#985)
def test_editing_a_drill_on_a_draft_updates_sets_and_keeps_climbs() -> None:
    edited = apply_climbing_edit(
        _payload(_STORED_SIX, _STORED_HANGBOARD),
        {"activities": [{}, {"sets": "6"}]},
        venue=_MURALL,
    )

    [climb, drill] = [entry.model_dump(mode="json") for entry in edited.activities]
    assert (climb["type"], climb["kind"], climb["count"], climb["grade"]) == (
        "climb",
        _STORED_SIX["kind"],
        _STORED_SIX["count"],
        _STORED_SIX["grade"],
    )
    assert drill == {**_STORED_HANGBOARD, "sets": 6}


def test_a_rejected_climb_field_keeps_its_form_name() -> None:
    with pytest.raises(ValidationError) as caught:
        apply_climbing_edit(
            _payload(_STORED_HANGBOARD, _STORED_SIX),
            {"activities": [{}, {"count": "0", "style": "dyno"}]},
        )

    assert [error["loc"] for error in caught.value.errors()] == [
        ("activities", 1, "count"),
        ("activities", 1, "style"),
    ]


async def test_a_drill_only_session_can_be_edited() -> None:
    logged_at = datetime(2026, 12, 25, 17, 10, tzinfo=UTC)
    stored = StoredClimbingSession.model_validate(
        {
            "span": SessionSpan(
                id=uuid4(),
                occurred_on=date(2026, 12, 25),
                first_logged_at=logged_at,
                last_logged_at=logged_at,
            ),
            "updated_at": logged_at,
            "activities": [_STORED_HANGBOARD],
        }
    )
    editor = FakeEditor()

    await ClimbingSessionEdit(_FakeClimbing(stored), editor).save(
        uuid4(),
        stored.span.id,
        {"activities": [{"sets": "6"}]},
        version=logged_at.isoformat(),
    )

    assert len(editor.saved) == 1
    assert editor.saved[0][2]["activities"] == [{**_STORED_HANGBOARD, "sets": 6}]


async def test_an_unreadable_climbing_session_is_refused_an_edit() -> None:
    logged_at = datetime(2026, 12, 25, 17, 10, tzinfo=UTC)
    stored = StoredClimbingSession(
        span=SessionSpan(
            id=uuid4(),
            occurred_on=date(2026, 12, 25),
            first_logged_at=logged_at,
            last_logged_at=logged_at,
        ),
        updated_at=logged_at,
        activities=(),
        unreadable=True,
    )
    editor = FakeEditor()

    with pytest.raises(SessionNotEditableError):
        await ClimbingSessionEdit(_FakeClimbing(stored), editor).save(
            uuid4(), stored.span.id, {}, version=logged_at.isoformat()
        )

    assert editor.saved == []


# AC 4
def test_a_drill_only_session_adds_no_recent_kind() -> None:
    drills = _payload(_STORED_HANGBOARD)
    lead = _payload({"kind": "lead", "count": 1}, _STORED_HANGBOARD)

    assert recent_kinds([drills]) == ()
    assert recent_kinds([drills, lead]) == ("lead",)


def test_answering_the_kind_question_leaves_the_drill() -> None:
    log = _extraction(_HANGBOARD, {"kind": "boulder", "count": 2, "grade": "7a"})
    question = ClimbingQuestion.model_validate(
        {"readings": [{"kind": "boulder", "grade": "7a"}, {"kind": "lead", "grade": "7a"}]}
    )
    [routes] = [option for option in question.options() if option.id == "lead"]

    [drill, climb] = log.answered(routes).to_payload().model_dump(mode="json")["activities"]

    assert drill == _STORED_HANGBOARD
    assert climb["kind"] == "lead"


# AC 5
@pytest.mark.parametrize(
    "older",
    [
        {"kind": "boulder", "count": 1, "grade": {"original": "6A", "scale": "font"}},
        {"kind": "boulder", "count": 1, "grade": {"original": "6", "scale": "gym"}, "style": None},
        {"kind": "boulder", "count": 1, "grade": None, "board": "MoonBoard", "angle": 40},
    ],
    ids=["v1", "v2", "v3"],
)
def test_an_entry_with_no_type_reads_as_a_climb(older: dict[str, Any]) -> None:
    [climb] = _saved(older)

    assert climb["type"] == "climb"
    assert {name: climb[name] for name in older if name != "grade"} == {
        name: value for name, value in older.items() if name != "grade"
    }


@pytest.mark.parametrize("entry", [{"type": "ride"}, {"type": None}, "Hangboard"])
def test_an_entry_of_another_type_does_not_read(entry: Any) -> None:
    with pytest.raises(ValidationError):
        ClimbingPayload.model_validate(_payload(entry))


# A drill has no discipline and no gym grade, so it never picks or asks about a gym.
def test_a_drill_plays_no_part_in_the_gym() -> None:
    settler = ClimbingVenueSettler(cast(MyGyms, None))  # the pure checks read no list

    def draft(*activities: dict[str, Any]) -> SessionDraft:
        return SessionDraft(
            occurred_on=date(2026, 10, 2),
            date_source="stated",
            timezone="Europe/Warsaw",
            payload=_payload(*activities),
        )

    reread = reread_climbing_grades(_payload(_STORED_SIX, _STORED_HANGBOARD), None)

    assert settler.pick_only_gym(draft(_STORED_HANGBOARD), [_MURALL]) is None
    assert settler.pick_only_gym(draft(_STORED_HANGBOARD, _STORED_SIX), [_MURALL]) == _MURALL
    [climb, drill] = reread.model_dump(mode="json")["activities"]
    assert climb["grade"]["scale"] is None
    assert drill == _STORED_HANGBOARD
