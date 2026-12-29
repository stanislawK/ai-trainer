"""Inline edits and exclusions for a copied gym session draft (ticket #955).

Pure domain validation and payload transformation wired via `ExtractionSpec.apply_copied_edit`
on the gym plugin only (ADR-0006).
"""

import math
from collections.abc import Mapping

from pydantic import JsonValue

from ai_trainer.domain.sports.base import CopiedDraftEditError
from ai_trainer.domain.sports.gym.normalize import normalize_load
from ai_trainer.domain.sports.gym.payload import (
    Exercise,
    GymPayload,
    GymSet,
    Load,
    Measure,
    first_given,
    measure_of,
)

_MIN_SETS = 1
_MAX_SETS = 50
_MIN_REPS = 1
_MAX_REPS = 200
_REP_MEASURES: frozenset[Measure] = frozenset({"load_reps", "reps", "band_reps"})


def gym_activity_names(payload: Mapping[str, JsonValue]) -> tuple[tuple[str, ...], ...]:
    """Candidate display names for each exercise in a stored gym payload (ADR-0022, #956)."""
    current = GymPayload.model_validate(payload)
    return tuple((exercise.name_as_typed,) for exercise in current.activities)


def apply_copied_gym_edit(
    payload: Mapping[str, JsonValue],
    values: Mapping[str, str],
    excluded: frozenset[int],
) -> GymPayload:
    """Validate and apply inline `copied.<i>.{sets,reps,load,band}` edits and exclusions to a
    stored gym payload.

    Invalid values inside excluded exercises are ignored so excluding a broken row never blocks
    confirming the rest of the draft. Raises `CopiedDraftEditError` with issue codes (mapped to
    user-facing copy in templates, G5) if all exercises are excluded or any kept exercise has an
    invalid field value. Untouched fields preserve each set's original values (including varying
    pyramid sets).
    """
    current = GymPayload.model_validate(payload)
    kept_indices = [i for i in range(len(current.activities)) if i not in excluded]
    if not kept_indices:
        raise CopiedDraftEditError({}, all_excluded=True)

    errors: dict[str, str] = {}
    activities: list[Exercise] = []
    circuit_rounds: dict[int, int] = {}
    for index in kept_indices:
        exercise = current.activities[index]
        updated = _edit_exercise(index, exercise, values, errors)
        if exercise.circuit is not None and len(updated.sets) != len(exercise.sets):
            circuit_rounds.setdefault(exercise.circuit, len(updated.sets))
        activities.append(updated)

    if errors:
        raise CopiedDraftEditError(errors)

    if circuit_rounds:
        activities = [_sync_circuit_rounds(ex, circuit_rounds) for ex in activities]

    return GymPayload.model_validate(
        {"activities": [ex.model_dump(mode="json") for ex in activities]}
    )


def _sync_circuit_rounds(exercise: Exercise, circuit_rounds: Mapping[int, int]) -> Exercise:
    if exercise.circuit is None or exercise.circuit not in circuit_rounds:
        return exercise
    count = circuit_rounds[exercise.circuit]
    sets = list(exercise.sets[:count])
    if len(sets) < count:
        sets.extend([sets[-1]] * (count - len(sets)))
    return exercise.model_copy(update={"rounds": count, "sets": sets})


def _edit_exercise(
    index: int,
    exercise: Exercise,
    values: Mapping[str, str],
    errors: dict[str, str],
) -> Exercise:
    prefix = f"copied.{index}."
    first_set = exercise.sets[0]

    set_count = _parse_int_field(
        prefix + "sets",
        values,
        errors,
        default=len(exercise.sets),
        minimum=_MIN_SETS,
        maximum=_MAX_SETS,
        code="sets_range",
    )
    resolved_set_count = set_count if set_count is not None else len(exercise.sets)

    reps_key = prefix + "reps"
    require_reps = exercise.measure in _REP_MEASURES and first_set.reps is not None
    reps, update_reps = _parse_reps_field(
        reps_key,
        values,
        first_set.reps,
        require_reps=require_reps,
        errors=errors,
    )

    load_key = prefix + "load"
    band_key = prefix + "band"
    check_load = exercise.measure != "band_reps" and load_key in values
    check_band = exercise.measure == "band_reps" and band_key in values

    parsed_load: Load | None = None
    update_load = False
    if check_load:
        parsed_load, update_load = _parse_load(load_key, values[load_key], first_set.load, errors)

    parsed_band: str | None = None
    update_band = False
    if check_band:
        raw_band = values[band_key].strip()
        if not raw_band:
            errors[band_key] = "band_blank"
        elif raw_band != (first_set.band_label or ""):
            parsed_band = raw_band
            update_band = True

    target_sets = list(exercise.sets[:resolved_set_count])
    if len(target_sets) < resolved_set_count:
        target_sets.extend([target_sets[-1]] * (resolved_set_count - len(target_sets)))

    updated_sets = [
        GymSet(
            reps=reps if update_reps else gym_set.reps,
            load=parsed_load if update_load else gym_set.load,
            duration_s=gym_set.duration_s,
            distance_m=gym_set.distance_m,
            band_label=parsed_band if update_band else gym_set.band_label,
            incline_pct=gym_set.incline_pct,
            machine_level=gym_set.machine_level,
            watts=gym_set.watts,
        )
        for gym_set in target_sets
    ]
    new_measure = _measure_for(exercise.measure, updated_sets, changed=update_reps or update_load)
    return exercise.model_copy(update={"sets": updated_sets, "measure": new_measure})


def _measure_for(stored: Measure, sets: list[GymSet], *, changed: bool) -> Measure:
    if not changed:
        return stored
    given = first_given(sets)
    return stored if given is None else measure_of(given)


def _parse_reps_field(
    key: str,
    values: Mapping[str, str],
    stored_reps: int | None,
    *,
    require_reps: bool,
    errors: dict[str, str],
) -> tuple[int | None, bool]:
    if key not in values:
        return stored_reps, False
    raw = values[key].strip()
    if not raw:
        if require_reps:
            errors[key] = "reps_range"
            return stored_reps, False
        return None, stored_reps is not None
    try:
        parsed = int(raw)
    except ValueError:
        errors[key] = "reps_range"
        return stored_reps, False
    if not _MIN_REPS <= parsed <= _MAX_REPS:
        errors[key] = "reps_range"
        return stored_reps, False
    if parsed == stored_reps:
        return stored_reps, False
    return parsed, True


def _parse_int_field(
    key: str,
    values: Mapping[str, str],
    errors: dict[str, str],
    *,
    default: int | None,
    minimum: int,
    maximum: int,
    code: str,
) -> int | None:
    if key not in values:
        return default
    raw = values[key].strip()
    if not raw:
        errors[key] = code
        return default
    try:
        parsed = int(raw)
    except ValueError:
        errors[key] = code
        return default
    if not minimum <= parsed <= maximum:
        errors[key] = code
        return default
    return parsed


def _parse_load(
    key: str,
    raw_value: str,
    stored_load: Load | None,
    errors: dict[str, str],
) -> tuple[Load | None, bool]:
    raw = raw_value.strip()
    if not raw:
        return None, stored_load is not None
    try:
        parsed = float(raw)
    except ValueError:
        errors[key] = "load_positive"
        return None, False
    if not math.isfinite(parsed) or parsed <= 0:
        errors[key] = "load_positive"
        return None, False
    if stored_load is not None and stored_load.kg == parsed:
        return stored_load, False
    return normalize_load(f"{raw} kg", parsed, "kg"), True
