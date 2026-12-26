"""`SessionExtraction.from_draft`, the inverse of `to_payload` (#808): a confirmed draft read back
in the shape its sport's template returns."""

from datetime import date
from typing import Any

import pytest

from ai_trainer.domain.sports.base import SessionEnvelope, SessionExtraction
from ai_trainer.domain.sports.climbing.extraction import ClimbingExtraction
from ai_trainer.domain.sports.cycling.extraction import CyclingExtraction
from ai_trainer.domain.sports.gym.extraction import GymExtraction

DAY = date(2026, 12, 20)


def _read_back(extraction: SessionExtraction) -> SessionExtraction:
    return type(extraction).from_draft(
        extraction.to_payload().model_dump(mode="json"),
        occurred_on=extraction.occurred_on,
        date_source=extraction.date_source,
        envelope=extraction.envelope(),
    )


def _extraction[T: SessionExtraction](kind: type[T], *activities: dict[str, Any], **rest: Any) -> T:
    return kind.model_validate(
        {"occurred_on": DAY, "date_source": "relative", "activities": list(activities), **rest}
    )


@pytest.mark.parametrize(
    "extraction",
    [
        _extraction(
            ClimbingExtraction,
            {"kind": "boulder", "count": 3, "grade": "6a+"},
            {"kind": "lead", "count": 1, "grade": "VI.3", "style": "redpoint", "attempts": 4},
            {"kind": "top_rope", "count": 2, "route": {"name": "Kant", "crag": "Birów"}},
            session_duration={"value": 90, "unit": "min"},
            rpe=6,
        ),
        _extraction(
            CyclingExtraction,
            {
                "distance": {"original": "25 mil", "value": 25, "unit": "mi"},
                "elevation": {"original": "900 ft", "value": 900, "unit": "ft"},
                "moving_time_min": 95,
                "zones": [{"zone": 2, "minutes": 60}],
            },
            {"distance": {"original": "40", "value": 40, "unit": None}},
            # A picked unit the text doesn't show: empty would read as km.
            {"distance": {"original": "40", "value": 40, "unit": "mi"}},
        ),
        _extraction(
            GymExtraction,
            {
                "name": "Bench",
                "sets": 3,
                "reps": 10,
                "load": {"original": "60", "value": 60, "unit": None},
                "rir": 2,
            },
            {
                "name": "Bench",
                "reps": 8,
                "load": {"original": "70 kg", "value": 70, "unit": "kg"},
                "rir": 2,
            },
            {
                "name": "Curl",
                "sets": 2,
                "reps": 12,
                "load": {"original": "25", "value": 25, "unit": "lb"},
                "implements": 2,
                "per_side": True,
            },
            {"name": "Row", "reps": 15, "band": "czerwona"},
            {
                "name": "Bike",
                "duration": {"value": 600, "unit": "s"},
                "distance": {"value": 4000, "unit": "m"},
                "incline": 2.5,
                "level": 7,
                "watts": 150,
            },
            {"name": "Burpee", "reps": 10, "circuit": 1, "rounds": 4},
            {"name": "Plank", "duration": {"value": 40, "unit": "s"}, "circuit": 1, "rounds": 4},
            session_duration={"value": 65, "unit": "min"},
            rpe=7,
        ),
    ],
    ids=["climbing", "cycling", "gym"],
)
def test_a_draft_reads_back_as_the_extraction_it_came_from(extraction: SessionExtraction) -> None:
    assert _read_back(extraction) == extraction


def test_a_gym_session_without_length_or_effort_leaves_both_empty() -> None:
    read = _read_back(_extraction(GymExtraction, {"name": "Squat", "reps": 5}))

    assert isinstance(read, GymExtraction)
    assert (read.session_duration, read.rpe, read.effort) == (None, None, None)


def test_a_pyramid_reads_back_as_one_entry_per_run_of_equal_sets() -> None:
    sets = [{"reps": 5}, {"reps": 5}, {"reps": 3}, {"reps": 5}]
    payload: dict[str, Any] = {
        "sport": "gym",
        "activities": [{"name_as_typed": "Dip", "measure": "reps", "sets": sets}],
    }

    read = GymExtraction.from_draft(
        payload,
        occurred_on=DAY,
        date_source="stated",
        envelope=SessionEnvelope(),
    )

    assert [(e.sets, e.reps) for e in read.activities] == [(2, 5), (None, 3), (None, 5)]


def test_a_circuit_whose_rounds_differ_is_refused() -> None:
    activity = {
        "name_as_typed": "Burpee",
        "measure": "reps",
        "circuit": 1,
        "rounds": 2,
        "sets": [{"reps": 10}, {"reps": 8}],
    }

    with pytest.raises(ValueError, match="a circuit's rounds differ"):
        GymExtraction.from_draft(
            {"sport": "gym", "activities": [activity]},  # type: ignore[list-item]  # plain JSON
            occurred_on=DAY,
            date_source="stated",
            envelope=SessionEnvelope(),
        )


def test_a_time_that_rounded_to_nothing_is_refused() -> None:
    """What was typed can't be read back from 0 s."""
    activity = {"name_as_typed": "Hang", "measure": "time", "sets": [{"duration_s": 0}]}

    with pytest.raises(ValueError, match="greater than 0"):
        GymExtraction.from_draft(
            {"sport": "gym", "activities": [activity]},  # type: ignore[list-item]  # plain JSON
            occurred_on=DAY,
            date_source="stated",
            envelope=SessionEnvelope(),
        )


def test_a_ride_measured_by_a_device_is_refused() -> None:
    ride = {"moving_time_min": 60, "avg_watts": 180}

    with pytest.raises(ValueError, match="a ride holds a measure no message gives"):
        CyclingExtraction.from_draft(
            {"sport": "cycling", "activities": [ride]},  # type: ignore[list-item]  # plain JSON
            occurred_on=DAY,
            date_source="stated",
            envelope=SessionEnvelope(),
        )


def test_a_sport_that_maps_nothing_back_says_so() -> None:
    with pytest.raises(NotImplementedError):
        SessionExtraction.from_draft(
            {},
            occurred_on=DAY,
            date_source="stated",
            envelope=SessionEnvelope(),
        )
