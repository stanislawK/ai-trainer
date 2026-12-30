"""The climbing plugin's draft edit (PRD-0004 F2, tickets #158 and #982): the athlete's count,
grade, style, board and angle replace each activity's own, the grade's scale comes from
code, and the result is validated by `ClimbingPayload`."""

from uuid import uuid4

import pytest
from pydantic import JsonValue, ValidationError

from ai_trainer.domain.sports.climbing.edit import apply_climbing_edit
from ai_trainer.domain.sports.climbing.payload import ClimbingPayload, Grade
from ai_trainer.domain.sports.registry import default_sport_registry
from ai_trainer.domain.venues import Discipline, NumbersGrading, Venue
from tests.chat_support import THREE_6A_TWO_6B

_PAYLOAD = THREE_6A_TWO_6B.to_payload().model_dump(mode="json")


def _activities(*rows: tuple[str, str, str]) -> dict[str, JsonValue]:
    return {
        "activities": [
            {"count": count, "grade": grade, "style": style} for count, grade, style in rows
        ]
    }


def test_editing_a_grade_from_6b_to_6c_keeps_scale_font() -> None:
    edited = apply_climbing_edit(_PAYLOAD, _activities(("3", "6A", ""), ("2", "6C", "")))

    assert isinstance(edited, ClimbingPayload)
    assert edited.climbs[1].grade == Grade(original="6C", scale="font")


def test_an_edited_grade_gets_its_scale_from_what_was_typed_and_the_kind() -> None:
    """A boulder's grade typed in lowercase is still Font (ticket #164)."""
    edited = apply_climbing_edit(_PAYLOAD, _activities(("3", " 6a+ ", ""), ("2", "7-", "")))

    assert edited.climbs[0].grade == Grade(original="6a+", scale="font")
    assert edited.climbs[1].grade == Grade(original="7-", scale=None)


def test_an_edited_route_grade_typed_in_capitals_is_french() -> None:
    payload: dict[str, JsonValue] = {
        "sport": "climbing",
        "activities": [{"kind": "lead", "count": 1, "grade": None}],
    }

    edited = apply_climbing_edit(payload, _activities(("1", "7A", "")))

    assert edited.climbs[0].grade == Grade(original="7A", scale="french")


def test_an_unchanged_grade_is_kept_as_it_was_stored() -> None:
    payload: dict[str, JsonValue] = {
        "sport": "climbing",
        "activities": [
            {
                "kind": "lead",
                "count": 1,
                "grade": {"original": "8a", "scale": "french", "french": "8a", "ordinal": 30},
            }
        ],
    }

    edited = apply_climbing_edit(payload, _activities(("2", "8a", "redpoint")))

    assert edited.climbs[0].grade == Grade(original="8a", scale="french", french="8a", ordinal=30)
    assert edited.climbs[0].count == 2
    assert edited.climbs[0].style == "redpoint"


def test_a_blank_grade_or_style_means_none() -> None:
    edited = apply_climbing_edit(_PAYLOAD, _activities(("3", "  ", ""), ("2", "6B", "flash")))

    assert edited.climbs[0].grade is None
    assert edited.climbs[0].style is None
    assert edited.climbs[1].style == "flash"


def test_what_the_edit_leaves_out_stays_as_it_was() -> None:
    payload: dict[str, JsonValue] = {
        "sport": "climbing",
        "activities": [
            {"kind": "lead", "count": 1, "attempts": 3, "route": {"name": "Hades"}},
            {"kind": "boulder", "count": 4},
        ],
    }

    edited = apply_climbing_edit(payload, {"activities": [{"count": "2"}]})

    assert edited.climbs[0].kind == "lead"
    assert (edited.climbs[0].count, edited.climbs[0].attempts) == (2, 3)
    assert edited.climbs[0].route is not None
    assert edited.climbs[0].route.name == "Hades"
    assert (edited.climbs[1].kind, edited.climbs[1].count) == ("boulder", 4)


def test_no_activities_in_the_edit_changes_nothing() -> None:
    assert apply_climbing_edit(_PAYLOAD, {"rpe": "7"}) == ClimbingPayload.model_validate(_PAYLOAD)


@pytest.mark.parametrize(
    ("row", "field"),
    [
        (("0", "6A", ""), "count"),
        (("two", "6A", ""), "count"),
        (("", "6A", ""), "count"),
        (("1", "6A", "dyno"), "style"),
    ],
)
def test_the_payload_model_rejects_a_bad_value_at_its_field(
    row: tuple[str, str, str], field: str
) -> None:
    with pytest.raises(ValidationError) as caught:
        apply_climbing_edit(_PAYLOAD, _activities(row, ("2", "6B", "")))

    assert [error["loc"] for error in caught.value.errors()] == [("activities", 0, field)]


def test_the_climbing_plugin_names_its_edit() -> None:
    spec = default_sport_registry().get("climbing").extraction

    assert spec is not None
    assert spec.apply_edit is apply_climbing_edit


def test_a_grade_that_isnt_text_is_rejected_at_the_grade() -> None:
    with pytest.raises(ValidationError) as caught:
        apply_climbing_edit(_PAYLOAD, {"activities": [{"grade": 6}]})

    assert [error["loc"] for error in caught.value.errors()] == [("activities", 0, "grade")]


def _on_board(board: str | None, scale: str | None) -> dict[str, JsonValue]:
    grade: JsonValue = {"original": "6", "scale": scale}
    climb: JsonValue = {
        "kind": "boulder",
        "count": 1,
        "grade": grade,
        "board": board,
        "angle": 40,
    }
    return {"sport": "climbing", "activities": [climb]}


# PRD 0015 B55 (#982)
@pytest.mark.parametrize(
    ("before", "stored_scale", "after", "scale"),
    [
        (None, "gym", "MoonBoard", None),
        ("MoonBoard", None, " ", "gym"),
        ("MoonBoard", "font", "Kilter", "font"),
        (None, "font", "", "font"),
    ],
    ids=["added", "removed", "renamed", "never-one"],
)
def test_adding_or_removing_a_board_rereads_the_grade(
    before: str | None, stored_scale: str | None, after: str, scale: str | None
) -> None:
    """A stored scale no reading would give, "font" for a "6", shows the grade was left alone."""
    murall = Venue(
        id=uuid4(),
        name="Murall",
        disciplines=(Discipline.BOULDER,),
        boulder_grading=NumbersGrading(min=1, max=9),
    )

    edited = apply_climbing_edit(
        _on_board(before, stored_scale),
        {"activities": [{"grade": "6", "board": after}]},
        venue=murall,
    )

    [climb] = edited.climbs
    assert climb.board == (after.strip() or None)
    assert climb.grade is not None
    assert climb.grade.scale == scale
    assert climb.angle == 40


def test_a_changed_grade_on_a_board_is_not_the_gyms() -> None:
    murall = Venue(
        id=uuid4(),
        name="Murall",
        disciplines=(Discipline.BOULDER,),
        boulder_grading=NumbersGrading(min=1, max=9),
    )

    edited = apply_climbing_edit(
        _on_board("MoonBoard", None), {"activities": [{"grade": "7"}]}, venue=murall
    )

    assert edited.climbs[0].grade == Grade(original="7", scale=None)


def test_an_edited_angle_is_read_and_a_blank_one_is_none() -> None:
    edited = [
        apply_climbing_edit(_on_board("Kilter", None), {"activities": [{"angle": typed}]})
        for typed in (" 25 ", " ")
    ]

    assert [payload.climbs[0].angle for payload in edited] == [25, None]


_DRILL_PAYLOAD: dict[str, JsonValue] = {
    "sport": "climbing",
    "activities": [
        {
            "type": "drill",
            "name": "Hangboard",
            "sets": 5,
            "reps": 2,
            "work_s": 10,
            "rest_s": 180,
            "edge_mm": 20.0,
            "added_load_kg": 10.5,
        }
    ],
}


# AC 1 (#985)
def test_editing_a_drill_updates_its_measures() -> None:
    edited = apply_climbing_edit(
        _DRILL_PAYLOAD,
        {
            "activities": [
                {
                    "name": " Campus board ",
                    "sets": " 6 ",
                    "reps": "3",
                    "work_s": "12",
                    "rest_s": "120",
                    "edge_mm": "18.5",
                    "added_load_kg": "12.5",
                }
            ]
        },
    )

    [drill] = edited.activities
    assert drill.model_dump(mode="json") == {
        "type": "drill",
        "name": "Campus board",
        "sets": 6,
        "reps": 3,
        "work_s": 12,
        "rest_s": 120,
        "edge_mm": 18.5,
        "added_load_kg": 12.5,
    }


# AC 2 (#985)
def test_clearing_optional_drill_measures_sets_them_to_none() -> None:
    edited = apply_climbing_edit(
        _DRILL_PAYLOAD,
        {
            "activities": [
                {
                    "sets": " ",
                    "reps": "",
                    "work_s": "",
                    "rest_s": "  ",
                    "edge_mm": "",
                    "added_load_kg": "",
                }
            ]
        },
    )

    [drill] = edited.activities
    assert drill.model_dump(mode="json") == {
        "type": "drill",
        "name": "Hangboard",
        "sets": None,
        "reps": None,
        "work_s": None,
        "rest_s": None,
        "edge_mm": None,
        "added_load_kg": None,
    }


# AC 3 (#985)
@pytest.mark.parametrize(
    ("edit", "field"),
    [
        ({"name": "  "}, "name"),
        ({"sets": "-1"}, "sets"),
        ({"sets": "five"}, "sets"),
        ({"reps": "0"}, "reps"),
        ({"work_s": "0"}, "work_s"),
        ({"rest_s": "-10"}, "rest_s"),
        ({"edge_mm": "wide"}, "edge_mm"),
        ({"edge_mm": "-5"}, "edge_mm"),
        ({"added_load_kg": "heavy"}, "added_load_kg"),
        ({"added_load_kg": "-2.5"}, "added_load_kg"),
    ],
    ids=[
        "blank-name",
        "negative-sets",
        "word-sets",
        "zero-reps",
        "zero-work",
        "negative-rest",
        "word-edge",
        "negative-edge",
        "word-load",
        "negative-load",
    ],
)
def test_negative_or_non_numeric_drill_field_is_rejected_at_its_field(
    edit: dict[str, JsonValue], field: str
) -> None:
    with pytest.raises(ValidationError) as caught:
        apply_climbing_edit(_DRILL_PAYLOAD, {"activities": [edit]})

    assert [error["loc"] for error in caught.value.errors()] == [("activities", 0, field)]
