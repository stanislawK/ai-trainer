"""A gym entry's line in a session digest (ticket #665): its name as typed and its last set,
labelled in the line, built in code from what the set holds and never estimated (ADR-0032
invariant 4)."""

import pytest

from ai_trainer.domain.exercises import LoggedSet
from ai_trainer.domain.sports.gym.digest import last_set_line, restates_kg


def _set(**values: object) -> LoggedSet:
    return LoggedSet.model_validate({"set_no": 1, **values})


@pytest.mark.parametrize(
    ("name", "last", "line"),
    [
        (
            "Bench press",
            _set(reps=5, load_kg=80.0, load_original="80kg"),
            "Bench press: last set 80 kg \N{MULTIPLICATION SIGN} 5",
        ),
        (
            "Squat",
            _set(reps=5, load_kg=62.5, load_original="62,5 kg"),
            "Squat: last set 62.5 kg \N{MULTIPLICATION SIGN} 5",
        ),
        (
            "Deadlift",
            _set(reps=3, load_kg=45.36, load_original="100 lb"),
            "Deadlift: last set 100 lb \N{MULTIPLICATION SIGN} 3",
        ),
        ("Row", _set(reps=8), "Row: last set 8 reps"),
        ("Muscle-up", _set(reps=1), "Muscle-up: last set 1 rep"),
        ("Bench press", _set(load_kg=80.0), "Bench press: last set 80 kg"),
        ("Plank", _set(duration_s=90), "Plank: last set 1:30"),
        ("Farmer carry", _set(distance_m=400.0), "Farmer carry: last set 400 m"),
        ("Run", _set(distance_m=5000.0), "Run: last set 5 km"),
        ("Run", _set(distance_m=5000.0, duration_s=1680), "Run: last set 5 km in 28:00"),
        (
            "Pull-apart",
            _set(band_label="red", reps=12),
            "Pull-apart: last set red band \N{MULTIPLICATION SIGN} 12",
        ),
        ("Pull-apart", _set(band_label="red"), "Pull-apart: last set red band"),
        ("Bike", _set(machine_level=8, watts=150), "Bike: last set level 8, 150 W"),
        (
            "Treadmill",
            _set(duration_s=1200, incline_pct=5.0),
            "Treadmill: last set 20:00, incline 5%",
        ),
        ("Bench press", _set(), "Bench press: last set: no numbers logged"),
        ("Bench press", None, "Bench press: last set: no numbers logged"),
    ],
    ids=[
        "load-reps",
        "decimal-comma",
        "pounds-as-typed",
        "reps",
        "one-rep",
        "load-only",
        "time",
        "metres",
        "kilometres",
        "distance-time",
        "band-reps",
        "band-only",
        "machine-settings-only",
        "time-and-incline",
        "empty-set",
        "no-set",
    ],
)
def test_last_set_line_by_measure(name: str, last: LoggedSet | None, line: str) -> None:
    assert last_set_line(name, per_side=False, implements=None, last=last) == line


def test_each_side_and_two_implements_are_in_the_line() -> None:
    lunge = last_set_line("DB lunge", per_side=True, implements=2, last=_set(reps=10, load_kg=6.0))

    assert (
        lunge
        == "DB lunge: last set 2 \N{MULTIPLICATION SIGN} 6 kg \N{MULTIPLICATION SIGN} 10 each side"
    )


def test_one_implement_and_an_empty_set_say_nothing_more() -> None:
    assert last_set_line("Curl", per_side=True, implements=1, last=_set()) == (
        "Curl: last set: no numbers logged"
    )
    assert last_set_line("Curl", per_side=False, implements=1, last=_set(load_kg=12.0)) == (
        "Curl: last set 12 kg"
    )


@pytest.mark.parametrize(
    ("original", "kg", "restates"),
    [
        ("45kg", 45.0, True),
        ("62,5 kg", 62.5, True),
        ("100 lb", 45.36, False),
        (None, 45.0, False),
        ("45", None, False),
    ],
    ids=["kg", "comma", "lb", "no-original", "no-kg"],
)
def test_restates_kg(original: str | None, kg: float | None, restates: bool) -> None:
    assert restates_kg(original, kg) is restates
