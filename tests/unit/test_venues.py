"""A gym's grading as the athlete describes it (ADR-0027, #967)."""

import pytest
from pydantic import TypeAdapter, ValidationError

from ai_trainer.domain.venues import (
    ColoursGrading,
    Discipline,
    InvalidVenueNameError,
    NumbersGrading,
    StandardGrading,
    StepEquivalent,
    Venue,
    VenueDetails,
    VenueGrading,
    carry_equivalents,
    parse_step_equivalent,
    validate_venue_name,
)

_GRADING: TypeAdapter[VenueGrading] = TypeAdapter(VenueGrading)
_6B = StepEquivalent(original="6B", scale="font")
_7A = StepEquivalent(original="7A", scale="font")


@pytest.mark.parametrize(
    "grading",
    [
        NumbersGrading(min=1, max=9),
        NumbersGrading(min=1, max=9, equivalents={"6": _6B}),
        ColoursGrading(colours=("Yellow", "Zielony"), equivalents={"Zielony": _7A}),
        StandardGrading(scale="kurtyka"),
    ],
    ids=["numbers", "mapped-numbers", "mapped-colours", "standard"],
)
def test_a_grading_survives_its_json(grading: VenueGrading) -> None:
    assert _GRADING.validate_json(_GRADING.dump_json(grading)) == grading


@pytest.mark.parametrize(
    "raw",
    [
        {"type": "numbers", "min": 9, "max": 1},
        {"type": "numbers", "min": 5, "max": 5},
        {"type": "numbers", "min": -1, "max": 5},
        {"type": "numbers", "min": 1, "max": 101},
        {"type": "numbers", "min": 1, "max": 5, "equivalents": {"6": _6B}},
        {"type": "colours", "colours": ["Red"]},
        {"type": "colours", "colours": ["Red", " RED "]},
        {"type": "colours", "colours": ["Red", " "]},
        {"type": "colours", "colours": [str(n) for n in range(31)]},
        {"type": "colours", "colours": ["Red", "Blue"], "equivalents": {"Pink": _6B}},
        {"type": "standard", "scale": "gym"},
        {"type": "stars"},
    ],
    ids=[
        "reversed",
        "one-step",
        "negative",
        "over-100",
        "equivalent-off-the-range",
        "one-colour",
        "repeated-colour",
        "blank-colour",
        "31-colours",
        "equivalent-of-no-colour",
        "unknown-scale",
        "unknown-type",
    ],
)
def test_a_grading_that_makes_no_scale_is_refused(raw: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        _GRADING.validate_python(raw)


def test_details_are_tidied() -> None:
    details = VenueDetails.model_validate(
        {"name": " Skarpa\x00 \n Wola ", "disciplines": ["lead", "boulder", "lead"]}
    )

    assert details.name == "Skarpa Wola"
    assert details.disciplines == (Discipline.BOULDER, Discipline.LEAD)


NUMBERS = NumbersGrading(min=1, max=9, equivalents={"6": _6B, "9": _7A})
COLOURS = ColoursGrading(colours=("Red", "Blue"), equivalents={"Red": _6B})


@pytest.mark.parametrize(
    ("old", "new", "kept"),
    [
        (NUMBERS, NumbersGrading(min=1, max=8), {"6": _6B}),
        (NUMBERS, NumbersGrading(min=1, max=9, equivalents={"6": _7A}), {"6": _7A, "9": _7A}),
        (COLOURS, ColoursGrading(colours=("Pink", "red")), {"red": _6B}),
        (NUMBERS, ColoursGrading(colours=("6", "9")), {}),
        (None, NumbersGrading(min=1, max=9), {}),
        (StandardGrading(scale="font"), NumbersGrading(min=1, max=9), {}),
    ],
    ids=["shorter", "new-wins", "recased-colour", "other-type", "was-unset", "was-standard"],
)
def test_a_new_grading_keeps_the_equivalents_of_the_steps_it_shares(
    old: VenueGrading | None, new: VenueGrading, kept: dict[str, StepEquivalent]
) -> None:
    carried = carry_equivalents(old, new)

    assert isinstance(carried, NumbersGrading | ColoursGrading)
    assert carried.equivalents == kept


@pytest.mark.parametrize("new", [None, StandardGrading(scale="font")], ids=["unset", "standard"])
def test_a_grading_without_its_own_steps_carries_nothing(new: VenueGrading | None) -> None:
    assert carry_equivalents(NUMBERS, new) == new


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("Camp4", "Camp4"), ("  Skarpa\x00 \n Wola  ", "Skarpa Wola"), ("A" * 80, "A" * 80)],
    ids=["plain", "normalized", "max-length"],
)
def test_validate_venue_name_accepts_and_normalizes(raw: str, expected: str) -> None:
    assert validate_venue_name(raw) == expected


@pytest.mark.parametrize(
    "raw",
    ["", "   ", "\x00", "A" * 81],
    ids=["empty", "whitespace", "nul-only", "too-long"],
)
def test_validate_venue_name_rejects_empty_and_too_long(raw: str) -> None:
    with pytest.raises(InvalidVenueNameError):
        validate_venue_name(raw)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("", None),
        ("   ", None),
        ("6B", StepEquivalent(original="6B", scale="font")),
        (" 7C+ ", StepEquivalent(original="7C+", scale="font")),
        ("6b", StepEquivalent(original="6b", scale="french")),
        ("7a+", StepEquivalent(original="7a+", scale="french")),
    ],
    ids=["empty", "blank", "font", "font-plus-padded", "french", "french-plus"],
)
def test_parse_step_equivalent_validates_font_and_french(
    raw: str, expected: StepEquivalent | None
) -> None:
    assert parse_step_equivalent(raw) == expected


@pytest.mark.parametrize(
    "raw",
    ["6", "V5", "VI.2", "5.10a", "2B", "6B++", "6D", "hard"],
    ids=[
        "bare-number",
        "v-scale",
        "kurtyka",
        "yds",
        "too-low",
        "double-plus",
        "invalid-letter",
        "word",
    ],
)
def test_parse_step_equivalent_rejects_non_font_or_french(raw: str) -> None:
    with pytest.raises(ValueError, match="Font or French"):
        parse_step_equivalent(raw)


def test_venue_equivalent_for_matches_discipline_and_case() -> None:
    from uuid import uuid4

    venue = Venue(
        id=uuid4(),
        name="Murall",
        disciplines=(Discipline.BOULDER, Discipline.LEAD),
        boulder_grading=NumbersGrading(min=1, max=9, equivalents={"6": _6B}),
        route_grading=ColoursGrading(
            colours=("Yellow", "Blue"),
            equivalents={"Yellow": StepEquivalent(original="6a", scale="french")},
        ),
    )

    assert venue.has_mapping is True
    assert venue.equivalent_for("boulder", "6") == _6B
    assert venue.equivalent_for("lead", "yellow") == StepEquivalent(original="6a", scale="french")
    assert venue.equivalent_for("top_rope", "YELLOW") == StepEquivalent(
        original="6a", scale="french"
    )
    assert venue.equivalent_for("boulder", "7") is None
    assert venue.equivalent_for(None, "6") is None
    assert venue.equivalent_for("lead", "6") is None

    unmapped = Venue(
        id=uuid4(),
        name="Skarpa",
        disciplines=(Discipline.BOULDER,),
        boulder_grading=StandardGrading(scale="font"),
    )
    assert unmapped.has_mapping is False
    assert unmapped.equivalent_for("boulder", "6B") is None
