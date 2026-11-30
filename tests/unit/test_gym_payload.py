"""Gym payload v8: a circuit's exercises, each with one set per round (PRD 0013 B43, ADR-0032
#618 amendment, ticket #632). Payload v9: an exercise's machine, one already the athlete's or a
new one, never both (ADR-0037, ticket #676)."""

from typing import Any
from uuid import uuid4

import pytest
from pydantic import ValidationError

from ai_trainer.domain.sports.gym.payload import GymPayload


def _exercise(name: str, *, sets: int, **fields: Any) -> dict[str, Any]:
    return {
        "name_as_typed": name,
        "measure": "reps",
        "sets": [{"reps": 10}] * sets,
        **fields,
    }


def test_circuit_exercises_share_rounds_and_set_count() -> None:
    """ "3 rounds of 10 burpees and 15 squats" is two exercises in circuit 1 of 3 rounds, each
    round a set."""
    payload = GymPayload.model_validate(
        {
            "activities": [
                _exercise("burpees", sets=3, circuit=1, rounds=3),
                _exercise("squats", sets=3, circuit=1, rounds=3),
                _exercise("plank", sets=1),
            ]
        }
    )

    burpees, squats, plank = payload.activities
    assert (burpees.circuit, burpees.rounds, len(burpees.sets)) == (1, 3, 3)
    assert (squats.circuit, squats.rounds, len(squats.sets)) == (1, 3, 3)
    assert (plank.circuit, plank.rounds) == (None, None)


def test_a_circuit_of_one_exercise_is_kept() -> None:
    payload = GymPayload.model_validate(
        {"activities": [_exercise("burpees", sets=2, circuit=1, rounds=2)]}
    )

    assert payload.activities[0].rounds == 2


_V6_SQUAT: dict[str, Any] = {
    "sport": "gym",
    "activities": [
        {
            "exercise_id": None,
            "keep_name": False,
            "jev_pick": False,
            "candidate_scores": {},
            "name_as_typed": "squat",
            "measure": "reps",
            "per_side": False,
            "implements": None,
            "rir": None,
            "sets": [
                {
                    "reps": 10,
                    "load": None,
                    "duration_s": None,
                    "distance_m": None,
                    "band_label": None,
                }
            ],
        }
    ],
}
_V7_SQUAT: dict[str, Any] = {
    **_V6_SQUAT,
    "activities": [
        {
            **_V6_SQUAT["activities"][0],
            "sets": [{**_V6_SQUAT["activities"][0]["sets"][0], "watts": None}],
        }
    ],
}


@pytest.mark.parametrize("stored", [_V6_SQUAT, _V7_SQUAT], ids=["v6", "v7"])
def test_v6_and_v7_documents_read_with_no_circuit(stored: dict[str, Any]) -> None:
    """A draft written before circuits reads as it was, with no circuit, and the same again once
    written back (ADR-0022 invariant 4)."""
    payload = GymPayload.model_validate(stored)

    (squat,) = payload.activities
    assert (squat.circuit, squat.rounds) == (None, None)
    assert squat.sets[0].reps == 10
    assert GymPayload.model_validate(payload.model_dump(mode="json")) == payload


@pytest.mark.parametrize(
    "activities",
    [
        [_exercise("burpees", sets=3, circuit=1)],
        [_exercise("burpees", sets=3, rounds=3)],
        [_exercise("burpees", sets=2, circuit=1, rounds=3)],
        [_exercise("burpees", sets=4, circuit=1, rounds=3)],
        [_exercise("burpees", sets=1, circuit=0, rounds=1)],
        [_exercise("burpees", sets=1, circuit=101, rounds=1)],
        [_exercise("burpees", sets=1, circuit=1, rounds=0)],
        [
            _exercise("burpees", sets=3, circuit=1, rounds=3),
            _exercise("squats", sets=4, circuit=1, rounds=4),
        ],
        [
            _exercise("burpees", sets=3, circuit=1, rounds=3),
            _exercise("plank", sets=1),
            _exercise("squats", sets=3, circuit=1, rounds=3),
        ],
        [
            _exercise("burpees", sets=3, circuit=1, rounds=3),
            _exercise("row", sets=2, circuit=2, rounds=2),
            _exercise("squats", sets=3, circuit=1, rounds=3),
        ],
    ],
    ids=[
        "circuit-without-rounds",
        "rounds-without-circuit",
        "fewer-sets-than-rounds",
        "more-sets-than-rounds",
        "circuit-below-1",
        "circuit-above-100",
        "rounds-below-1",
        "rounds-differ",
        "split-by-plain-entry",
        "split-by-another-circuit",
    ],
)
def test_a_circuit_that_doesnt_hold_together_is_refused(activities: list[dict[str, Any]]) -> None:
    with pytest.raises(ValidationError):
        GymPayload.model_validate({"activities": activities})


def test_two_circuits_side_by_side_are_kept_apart() -> None:
    payload = GymPayload.model_validate(
        {
            "activities": [
                _exercise("burpees", sets=3, circuit=1, rounds=3),
                _exercise("row", sets=2, circuit=2, rounds=2),
            ]
        }
    )

    assert [exercise.circuit for exercise in payload.activities] == [1, 2]


# --- Payload v9: the athlete's machine (ADR-0037, ticket #676) -----------------------------

_V8_LEG_PRESS: dict[str, Any] = {
    "sport": "gym",
    "activities": [{**_V7_SQUAT["activities"][0], "circuit": None, "rounds": None}],
}
_MACHINE_NEW = {
    "label": " Leg press ",
    "kind": "leg press",
    "brand": "Technogym",
    "model": None,
    "description": "A seated leg press with a weight stack.",
}


def test_v8_payload_reads_unchanged_with_no_machine() -> None:
    payload = GymPayload.model_validate(_V8_LEG_PRESS)

    (exercise,) = payload.activities
    assert (exercise.machine_id, exercise.machine_new) == (None, None)
    assert GymPayload.model_validate(payload.model_dump(mode="json")) == payload


def test_exercise_with_machine_new_reads_it_stripped() -> None:
    payload = GymPayload.model_validate(
        {"activities": [_exercise("leg press", sets=1, machine_new=_MACHINE_NEW)]}
    )

    machine = payload.activities[0].machine_new
    assert machine is not None
    assert (machine.label, machine.kind, machine.brand, machine.model) == (
        "Leg press",
        "leg press",
        "Technogym",
        None,
    )


def test_exercise_with_machine_id_reads_it() -> None:
    machine_id = uuid4()

    payload = GymPayload.model_validate(
        {"activities": [_exercise("leg press", sets=1, machine_id=str(machine_id))]}
    )

    assert payload.activities[0].machine_id == machine_id


def test_exercise_with_machine_id_and_machine_new_fails() -> None:
    with pytest.raises(ValidationError, match="machine_id or machine_new"):
        GymPayload.model_validate(
            {
                "activities": [
                    _exercise(
                        "leg press", sets=1, machine_id=str(uuid4()), machine_new=_MACHINE_NEW
                    )
                ]
            }
        )


@pytest.mark.parametrize(
    "machine",
    [
        {**_MACHINE_NEW, "label": "   "},
        {**_MACHINE_NEW, "kind": ""},
        {**_MACHINE_NEW, "description": "x" * 301},
    ],
    ids=["blank-label", "blank-kind", "description-over-300"],
)
def test_machine_new_rejects_blank_label(machine: dict[str, Any]) -> None:
    """A blank label or kind, and a description past ADR-0037's ~300 characters, are refused."""
    with pytest.raises(ValidationError):
        GymPayload.model_validate(
            {"activities": [_exercise("leg press", sets=1, machine_new=machine)]}
        )
