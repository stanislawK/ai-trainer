"""Venue-aware climbing grade scale detection and older payload compatibility
(ADR-0027, ADR-0022, B20, B28, G15, ticket #974)."""

from uuid import uuid4

import pytest
from pydantic import JsonValue

from ai_trainer.domain.sports.climbing.edit import apply_climbing_edit
from ai_trainer.domain.sports.climbing.normalize import detect_scale, normalize_grade
from ai_trainer.domain.sports.climbing.payload import (
    CLIMBING_PAYLOAD_VERSION,
    ClimbingPayload,
    Grade,
    GradeScale,
)
from ai_trainer.domain.sports.registry import default_sport_registry
from ai_trainer.domain.venues import (
    ColoursGrading,
    Discipline,
    NumbersGrading,
    StandardGrading,
    Venue,
)


def _murall() -> Venue:
    return Venue(
        id=uuid4(),
        name="Murall",
        disciplines=(Discipline.BOULDER,),
        boulder_grading=NumbersGrading(min=1, max=8),
    )


def _colour_gym() -> Venue:
    return Venue(
        id=uuid4(),
        name="Obiekto",
        disciplines=(Discipline.BOULDER,),
        boulder_grading=ColoursGrading(colours=("yellow", "green", "blue", "red")),
    )


def _uiaa_crag_gym() -> Venue:
    return Venue(
        id=uuid4(),
        name="Frankenjura Wall",
        disciplines=(Discipline.LEAD, Discipline.TOP_ROPE),
        route_grading=StandardGrading(scale="uiaa"),
    )


def _french_route_gym() -> Venue:
    return Venue(
        id=uuid4(),
        name="French Wall",
        disciplines=(Discipline.LEAD,),
        route_grading=StandardGrading(scale="french"),
    )


def test_murall_bare_number_is_gym_grade_and_letter_stays_font() -> None:
    """AC1: At Murall, '6' is a gym grade with no French equivalent; '6A' stays Font."""
    murall = _murall()

    bare = normalize_grade("6", "boulder", venue=murall)
    letter = normalize_grade("6A", "boulder", venue=murall)
    lower = normalize_grade("6a", "boulder", venue=murall)

    assert CLIMBING_PAYLOAD_VERSION == 4
    assert bare == Grade(original="6", scale="gym", french=None, ordinal=None)
    assert bare.french is None
    assert bare.ordinal is None
    assert letter == Grade(original="6A", scale="font", french=None, ordinal=None)
    assert lower == Grade(original="6a", scale="font", french=None, ordinal=None)


def test_payload_v1_still_reads_under_v4() -> None:
    """AC1 / ADR-0022 invariant 4: v1 payloads stay readable under payload v3."""
    v1_payload: dict[str, JsonValue] = {
        "sport": "climbing",
        "activities": [
            {
                "kind": "boulder",
                "count": 3,
                "grade": {"original": "6A", "scale": "font", "french": None, "ordinal": None},
            },
            {
                "kind": "lead",
                "count": 1,
                "grade": {"original": "7a+", "scale": "french", "french": None, "ordinal": None},
            },
            {
                "kind": "boulder",
                "count": 2,
                "grade": {"original": "6", "scale": None, "french": None, "ordinal": None},
            },
            {
                "kind": "boulder",
                "count": 1,
                "grade": {"original": "V4", "scale": "v", "french": None, "ordinal": None},
            },
            {
                "kind": "lead",
                "count": 1,
                "grade": {"original": "5.11a", "scale": "yds", "french": None, "ordinal": None},
            },
        ],
    }

    parsed = ClimbingPayload.model_validate(v1_payload)

    assert CLIMBING_PAYLOAD_VERSION == 4
    assert [a.grade.scale if a.grade else None for a in parsed.climbs] == [
        "font",
        "french",
        None,
        "v",
        "yds",
    ]


@pytest.mark.parametrize(
    ("raw", "expected_scale"),
    [
        ("VI.3", "kurtyka"),
        ("VI.3+", "kurtyka"),
        ("VI.1-", "kurtyka"),
        ("VI.8", "kurtyka"),
        ("vi.1", "kurtyka"),
        ("Vi.1+", "kurtyka"),
        ("vi.2", "kurtyka"),
        ("vi.3", "kurtyka"),
    ],
)
def test_kurtyka_always_detected_and_uiaa_only_at_uiaa_venue(
    raw: str, expected_scale: GradeScale
) -> None:
    """AC2: 'VI.3' is always Kurtyka, in either letter case (#1023); 'VI+' is UIAA only at a gym
    whose routes use UIAA."""
    uiaa_gym = _uiaa_crag_gym()
    french_gym = _french_route_gym()
    murall = _murall()

    assert detect_scale(raw) == expected_scale
    assert normalize_grade(raw, "lead", venue=None) == Grade(original=raw, scale=expected_scale)
    assert normalize_grade(raw, "lead", venue=french_gym).scale == expected_scale
    assert normalize_grade(raw, "boulder", venue=murall).scale == expected_scale

    assert normalize_grade("VI+", "lead", venue=uiaa_gym) == Grade(
        original="VI+", scale="uiaa", french=None, ordinal=None
    )
    assert normalize_grade("VII-", "top_rope", venue=uiaa_gym).scale == "uiaa"
    assert normalize_grade("X", "lead", venue=uiaa_gym).scale == "uiaa"
    assert normalize_grade("VI+", "lead", venue=None).scale is None
    assert normalize_grade("VI+", "lead", venue=french_gym).scale is None
    assert normalize_grade("VI+", "boulder", venue=uiaa_gym).scale is None


def test_bare_number_or_colour_without_venue_grading_gets_no_scale() -> None:
    """AC3: Without a gym's grading, a bare number or colour gets no scale."""
    no_grading = Venue(id=uuid4(), name="Unknown Gym", disciplines=(Discipline.BOULDER,))
    murall = _murall()

    assert normalize_grade("6", "boulder", venue=None) == Grade(
        original="6", scale=None, french=None, ordinal=None
    )
    assert normalize_grade("blue", "boulder", venue=None) == Grade(
        original="blue", scale=None, french=None, ordinal=None
    )
    assert normalize_grade("6", "boulder", venue=no_grading).scale is None
    assert normalize_grade("blue", "boulder", venue=no_grading).scale is None
    # Murall only grades boulders, so a lead climb has no venue grading.
    assert normalize_grade("6", "lead", venue=murall).scale is None


def test_numbers_grading_out_of_range_and_colours_grading_match() -> None:
    murall = _murall()
    colour_gym = _colour_gym()

    assert normalize_grade("1", "boulder", venue=murall).scale == "gym"
    assert normalize_grade("8", "boulder", venue=murall).scale == "gym"
    assert normalize_grade("0", "boulder", venue=murall).scale is None
    assert normalize_grade("9", "boulder", venue=murall).scale is None

    assert normalize_grade("Blue", "boulder", venue=colour_gym) == Grade(
        original="Blue", scale="gym", french=None, ordinal=None
    )
    assert normalize_grade("YELLOW", "boulder", venue=colour_gym).scale == "gym"
    assert normalize_grade("purple", "boulder", venue=colour_gym).scale is None
    assert normalize_grade("blue", "lead", venue=colour_gym).scale is None


def test_venue_grading_for_maps_discipline() -> None:
    from ai_trainer.domain.sports.climbing.normalize import venue_grading_for

    murall = _murall()
    uiaa = _uiaa_crag_gym()

    assert venue_grading_for(None, "boulder") is None
    assert venue_grading_for(murall, "boulder") == NumbersGrading(min=1, max=8)
    assert venue_grading_for(murall, "lead") is None
    assert venue_grading_for(uiaa, "lead") == StandardGrading(scale="uiaa")
    assert venue_grading_for(uiaa, "top_rope") == StandardGrading(scale="uiaa")
    assert venue_grading_for(uiaa, "boulder") is None


def test_reread_climbing_grades_recomputes_every_non_null_grade() -> None:
    from ai_trainer.domain.sports.climbing.normalize import reread_climbing_grades

    murall = _murall()
    payload: dict[str, JsonValue] = {
        "sport": "climbing",
        "activities": [
            {
                "kind": "boulder",
                "count": 2,
                "grade": {"original": "6", "scale": None, "french": None, "ordinal": None},
            },
            {
                "kind": "boulder",
                "count": 1,
                "grade": {"original": "6A", "scale": "font", "french": None, "ordinal": None},
            },
            {
                "kind": "boulder",
                "count": 1,
                "grade": None,
            },
        ],
    }

    reread = reread_climbing_grades(payload, murall)

    assert [a.grade for a in reread.climbs] == [
        Grade(original="6", scale="gym", french=None, ordinal=None),
        Grade(original="6A", scale="font", french=None, ordinal=None),
        None,
    ]

    cleared = reread_climbing_grades(reread.model_dump(mode="json"), None)
    assert [a.grade for a in cleared.climbs] == [
        Grade(original="6", scale=None, french=None, ordinal=None),
        Grade(original="6A", scale="font", french=None, ordinal=None),
        None,
    ]


def test_apply_climbing_edit_uses_venue_for_changed_grade() -> None:
    murall = _murall()
    payload: dict[str, JsonValue] = {
        "sport": "climbing",
        "activities": [
            {
                "kind": "boulder",
                "count": 1,
                "grade": {"original": "5", "scale": None, "french": None, "ordinal": None},
            }
        ],
    }

    edited = apply_climbing_edit(
        payload, {"activities": [{"count": "1", "grade": "6", "style": ""}]}, venue=murall
    )
    assert edited.climbs[0].grade == Grade(original="6", scale="gym")

    no_venue = apply_climbing_edit(
        payload, {"activities": [{"count": "1", "grade": "6", "style": ""}]}
    )
    assert no_venue.climbs[0].grade == Grade(original="6", scale=None)


def test_climbing_spec_wires_reread_for_venue() -> None:
    from ai_trainer.domain.sports.climbing.normalize import reread_climbing_grades

    spec = default_sport_registry().get("climbing").extraction
    assert spec is not None
    assert spec.reread_for_venue is reread_climbing_grades
