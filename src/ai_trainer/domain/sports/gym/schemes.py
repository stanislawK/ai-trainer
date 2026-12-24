"""How the schemes a gym log gives become a payload's exercises, and back (ADR-0032): neighbouring
schemes of one lift merge into one entry, and a draft's sets split into runs of equal ones."""

from collections.abc import Sequence
from itertools import groupby

from ai_trainer.domain.sports.gym.payload import MAX_SETS, Exercise, GymSet


def name_key(name: str) -> str:
    return name.strip().casefold()


def numbered_from_one(exercises: Sequence[Exercise]) -> list[Exercise]:
    """Each log numbers its circuits 1, 2, … in order (ADR-0032 #632 amendment), whatever
    numbers the model gave them."""
    numbers: dict[int, int] = {}
    return [
        exercise
        if exercise.circuit is None
        else exercise.model_copy(
            update={"circuit": numbers.setdefault(exercise.circuit, len(numbers) + 1)}
        )
        for exercise in exercises
    ]


def merge_neighbours(exercises: Sequence[Exercise]) -> list[Exercise]:
    """The model lists one activity per scheme, so a pyramid ("10 @ 60, 8 @ 70, 6 @ 80") comes
    as three one-set entries; payload v2 holds it as one entry of three sets, and the athlete
    names it once (ADR-0032, ticket #410). Neighbours merge when they match in name (case
    folded), side, implements, RIR and measure, and the merge stays within `MAX_SETS`. An
    exercise in a circuit never merges: its sets are its rounds (ticket #633)."""
    merged: list[Exercise] = []
    for exercise in exercises:
        previous = merged[-1] if merged else None
        if previous is not None and _merges(previous, exercise):
            merged[-1] = previous.model_copy(update={"sets": [*previous.sets, *exercise.sets]})
        else:
            merged.append(exercise)
    return merged


def _phrase_key(phrase: str | None) -> str | None:
    return None if phrase is None else name_key(phrase)


def _merges(first: Exercise, second: Exercise) -> bool:
    return (
        first.circuit is None
        and second.circuit is None
        and name_key(first.name_as_typed) == name_key(second.name_as_typed)
        and first.per_side == second.per_side
        and first.implements == second.implements
        and first.rir == second.rir
        and first.measure == second.measure
        and _phrase_key(first.machine_phrase) == _phrase_key(second.machine_phrase)
        and len(first.sets) + len(second.sets) <= MAX_SETS
    )


def runs(exercise: Exercise) -> list[tuple[GymSet, int]]:
    """The exercise's schemes, the inverse of a merge: each run of equal sets with its count. A
    circuit's sets are its rounds, so they are one run or they don't read as a scheme."""
    found = [(gym_set, len(list(run))) for gym_set, run in groupby(exercise.sets)]
    if exercise.circuit is not None and len(found) > 1:
        raise ValueError("a circuit's rounds differ")
    return found
