"""Reading "I am at a gym for lead climbing" in code (#1026), and "it is not an
exercise, I want to log climbing" (#1027)."""

import pytest

from ai_trainer.domain.sports.climbing.arrival import (
    corrects_to_climbing,
    inherits_discipline,
    inherits_gym,
    read_arrival,
)
from ai_trainer.domain.venues import Discipline, VenueArrival


@pytest.mark.parametrize(
    ("message", "name"),
    [
        ("I am on eiger Wroclaw climbing gym for lead climbing", "eiger Wroclaw"),
        ("I'm at Murall gym for lead climbing.", "Murall"),
        ("im in  Camp4   Praga climbing gym for lead", "Camp4 Praga"),
        ("I\u2019m now at the Arena gym for some lead climbing!", "Arena"),
        ("I am at my Murall climbing gym for lead climbing", "Murall"),
        ("I am at The Arch climbing gym for lead climbing", "The Arch"),
    ],
)
def test_an_arrival_is_the_gym_as_typed_and_lead(message: str, name: str) -> None:
    assert read_arrival(message) == VenueArrival(name=name, discipline=Discipline.LEAD)


@pytest.mark.parametrize(
    "message",
    [
        "I am on eiger Wroclaw climbing gym for lead climbing, did a 6a",
        "I am at eiger 6a climbing gym for lead climbing",
        "I am at eiger vi+ climbing gym for lead climbing",
        "I am at eiger VI.1 climbing gym for lead climbing",
        "I am at eiger 3 climbing gym for lead climbing",
        "I am at eiger 3x climbing gym for lead climbing",
        "I am at eiger, sent one, climbing gym for lead climbing",
        "I climbed at eiger climbing gym for lead climbing",
        "I am at eiger after I climbed at a gym for lead climbing",
        "Am I at eiger climbing gym for lead climbing?",
        "I am at eiger climbing gym for lead climbing?",
        "I am at eiger climbing gym for bouldering",
        "I am at eiger boulder climbing gym for lead climbing",
        "I am at eiger top rope climbing gym for lead climbing",
        "I am at the crag outdoors climbing gym for lead climbing",
        "I am at the climbing gym for lead climbing",
        "I am in need of a climbing gym for lead climbing",
        "I am at eiger climbing gym",
        f"I am at {'x' * 81} climbing gym for lead climbing",
        "",
    ],
)
def test_a_message_that_says_more_or_less_is_no_arrival(message: str) -> None:
    assert read_arrival(message) is None


@pytest.mark.parametrize(
    ("message", "gym", "discipline"),
    [
        ("Climbed vi, vi+ and vi.1 all os", True, True),
        ("Led 6a and 6b, tried 6c", True, True),
        ("3 boulders 6A", True, False),
        ("vi on top-rope", True, False),
        ("vi na wędkę", True, False),
        ("two problems", True, False),
        ("3x V4", True, False),
        ("sent V4, then VB", True, False),
        ("buldery 3x 6A", True, False),
        ("3 bulderów", True, False),
        ("2 problemy", True, False),
        ("vi outdoors", False, False),
        ("vi w skałach", False, False),
        ("Led vi at the crag", False, False),
    ],
)
def test_a_log_takes_only_what_its_message_leaves_open(
    message: str, gym: bool, discipline: bool
) -> None:
    assert (inherits_gym(message), inherits_discipline(message)) == (gym, discipline)


@pytest.mark.parametrize(
    "message",
    [
        "It is not excercise. I want to log in clombing",
        "It is not an exercise. I want to log climbing.",
        "it's not an exercise, I want to log climbing",
        "It\u2019s not an excersise!  I'd like to log my lead climbing session",
        "No, this isn't an exercise, log climbing",
        "That is not exersise and i need to log some climing",
        "This is not an exercise\nI wanted to log climbing",
    ],
)
def test_a_correction_rejects_the_exercise_and_names_climbing(message: str) -> None:
    assert corrects_to_climbing(message)


@pytest.mark.parametrize(
    "message",
    [
        "lead clombing",
        "It is lead climing",
        "It is not an exercise",
        "I want to log climbing",
        "It is an exercise. I want to log climbing",
        "It is not an exercise. I want to log cycling",
        "It is not an exercise. I want to log clubbing",
        "It is not an exercise. I want to log plumbing",
        "It is not an exercise. I don't want to log climbing",
        "It is not an exercise. I want to log climbing and squats",
        "It is not an exercise. I want to log climbing, 3x 6a",
        "It is not an exercise. I want to log climbing?",
        "It is not a session. I want to log climbing",
        "It is not excellent. I want to log climbing",
        "Squat is not an exercise. I want to log climbing",
        "My finger hurts. It is not an exercise. I want to log climbing",
        "",
    ],
)
def test_anything_less_explicit_is_no_correction(message: str) -> None:
    assert not corrects_to_climbing(message)
