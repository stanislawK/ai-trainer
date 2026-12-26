"""Domain tests for inline copied gym draft edits and exclusions (ticket #955)."""

import pytest
from pydantic import JsonValue

from ai_trainer.domain.sports.base import CopiedDraftEditError
from ai_trainer.domain.sports.gym.copied_edit import apply_copied_gym_edit
from ai_trainer.domain.sports.gym.payload import Exercise, GymPayload, GymSet, Load


def _sample_payload() -> dict[str, JsonValue]:
    return GymPayload(
        activities=[
            Exercise(
                name_as_typed="bench",
                measure="load_reps",
                sets=[
                    GymSet(
                        reps=8,
                        load=Load(original="70 kg", value=70, unit="kg", kg=70.0),
                    )
                ]
                * 3,
            ),
            Exercise(
                name_as_typed="Lat Pulldown",
                measure="load_reps",
                sets=[
                    GymSet(
                        reps=10,
                        load=Load(original="55 kg", value=55, unit="kg", kg=55.0),
                    )
                ]
                * 3,
            ),
            Exercise(
                name_as_typed="Assisted Pull-up",
                measure="band_reps",
                sets=[GymSet(reps=8, band_label="red")] * 3,
            ),
            Exercise(
                name_as_typed="Dumbbell Row",
                measure="load_reps",
                implements=2,
                sets=[
                    GymSet(
                        reps=10,
                        load=Load(original="50 lb", value=50, unit="lb", kg=22.5),
                    )
                ]
                * 3,
            ),
        ]
    ).model_dump(mode="json")


def test_apply_copied_edit_skips_excluded_exercise() -> None:
    payload = _sample_payload()

    updated = apply_copied_gym_edit(payload, values={}, excluded=frozenset({1}))

    assert [ex.name_as_typed for ex in updated.activities] == [
        "bench",
        "Assisted Pull-up",
        "Dumbbell Row",
    ]


def test_apply_copied_edit_ignores_invalid_values_in_excluded_exercise() -> None:
    payload = _sample_payload()

    updated = apply_copied_gym_edit(
        payload,
        values={"copied.1.load": "-5", "copied.1.reps": "abc"},
        excluded=frozenset({1}),
    )

    assert [ex.name_as_typed for ex in updated.activities] == [
        "bench",
        "Assisted Pull-up",
        "Dumbbell Row",
    ]


def test_apply_copied_edit_updates_sets_reps_load_and_band() -> None:
    payload = _sample_payload()

    updated = apply_copied_gym_edit(
        payload,
        values={
            "copied.0.sets": "4",
            "copied.0.reps": "6",
            "copied.0.load": "72.5",
            "copied.2.sets": "2",
            "copied.2.band": "green",
            # Unchanged lb load stays stored with original text/unit.
            "copied.3.load": "22.5",
        },
        excluded=frozenset(),
    )

    bench = updated.activities[0]
    assert len(bench.sets) == 4
    assert all(s.reps == 6 for s in bench.sets)
    assert all(s.load is not None and s.load.kg == 72.5 and s.load.unit == "kg" for s in bench.sets)

    pullup = updated.activities[2]
    assert len(pullup.sets) == 2
    assert all(s.band_label == "green" for s in pullup.sets)

    row = updated.activities[3]
    assert row.sets[0].load is not None
    assert row.sets[0].load.original == "50 lb"
    assert row.sets[0].load.unit == "lb"


def test_apply_copied_edit_allows_blank_load_when_stored_load_is_none() -> None:
    payload = GymPayload(
        activities=[
            Exercise(
                name_as_typed="Pull-up",
                measure="reps",
                sets=[GymSet(reps=8), GymSet(reps=8)],
            )
        ]
    ).model_dump(mode="json")

    updated = apply_copied_gym_edit(
        payload,
        values={"copied.0.sets": "3", "copied.0.reps": "10", "copied.0.load": ""},
        excluded=frozenset(),
    )

    assert len(updated.activities[0].sets) == 3
    assert all(s.reps == 10 and s.load is None for s in updated.activities[0].sets)


def test_apply_copied_edit_clears_load_to_none_when_blank_with_stored_load() -> None:
    payload = _sample_payload()

    updated = apply_copied_gym_edit(
        payload,
        values={"copied.0.load": ""},
        excluded=frozenset(),
    )

    assert all(s.load is None for s in updated.activities[0].sets)


@pytest.mark.parametrize(
    ("values", "excluded", "expected_keys", "all_excluded"),
    [
        ({}, frozenset({0, 1, 2, 3}), set(), True),
        ({"copied.0.sets": ""}, frozenset(), {"copied.0.sets"}, False),
        ({"copied.0.sets": "0"}, frozenset(), {"copied.0.sets"}, False),
        ({"copied.0.sets": "51"}, frozenset(), {"copied.0.sets"}, False),
        ({"copied.0.sets": "x"}, frozenset(), {"copied.0.sets"}, False),
        ({"copied.0.reps": ""}, frozenset(), {"copied.0.reps"}, False),
        ({"copied.0.reps": "0"}, frozenset(), {"copied.0.reps"}, False),
        ({"copied.0.reps": "201"}, frozenset(), {"copied.0.reps"}, False),
        ({"copied.0.reps": "bad"}, frozenset(), {"copied.0.reps"}, False),
        ({"copied.0.load": "-10"}, frozenset(), {"copied.0.load"}, False),
        ({"copied.0.load": "0"}, frozenset(), {"copied.0.load"}, False),
        ({"copied.0.load": "nan"}, frozenset(), {"copied.0.load"}, False),
        ({"copied.0.load": "inf"}, frozenset(), {"copied.0.load"}, False),
        ({"copied.0.load": "abc"}, frozenset(), {"copied.0.load"}, False),
        ({"copied.2.band": "   "}, frozenset(), {"copied.2.band"}, False),
        (
            {"copied.0.load": "0", "copied.2.reps": "0"},
            frozenset(),
            {"copied.0.load", "copied.2.reps"},
            False,
        ),
    ],
    ids=[
        "all_excluded",
        "sets_blank",
        "sets_zero",
        "sets_too_high",
        "sets_non_int",
        "reps_blank",
        "reps_zero",
        "reps_too_high",
        "reps_non_int",
        "load_negative",
        "load_zero",
        "load_nan",
        "load_inf",
        "load_non_float",
        "band_blank",
        "multiple_errors",
    ],
)
def test_apply_copied_edit_rejects_invalid_and_all_excluded(
    values: dict[str, str],
    excluded: frozenset[int],
    expected_keys: set[str],
    all_excluded: bool,
) -> None:
    payload = _sample_payload()

    with pytest.raises(CopiedDraftEditError) as exc_info:
        apply_copied_gym_edit(payload, values=values, excluded=excluded)

    assert set(exc_info.value.errors.keys()) == expected_keys
    assert exc_info.value.all_excluded is all_excluded
