"""Inline edits and exclusions for a copied gym session draft (ticket #955).

Pure domain validation and payload transformation wired via `ExtractionSpec.apply_copied_edit`
on the gym plugin only (ADR-0006).
"""

import math
from collections.abc import Mapping

from pydantic import JsonValue

from ai_trainer.domain.sports.base import CopiedDraftEditError
from ai_trainer.domain.sports.gym.normalize import normalize_load
from ai_trainer.domain.sports.gym.payload import Exercise, GymPayload, GymSet, Load

_MIN_SETS = 1
_MAX_SETS = 50
_MIN_REPS = 1
_MAX_REPS = 200


def apply_copied_gym_edit(
    payload: Mapping[str, JsonValue],
    values: Mapping[str, str],
    excluded: frozenset[int],
) -> GymPayload:
    """Validate and apply inline `copied.<i>.{sets,reps,load,band}` edits and exclusions to a
    stored gym payload.

    Invalid values inside excluded exercises are ignored so excluding a broken row never blocks
    confirming the rest of the draft. Raises `CopiedDraftEditError` if all exercises are excluded
    or any kept exercise has an invalid field value.
    """
    current = GymPayload.model_validate(payload)
    kept_indices = [i for i in range(len(current.activities)) if i not in excluded]
    if not kept_indices:
        raise CopiedDraftEditError({}, all_excluded=True)

    errors: dict[str, str] = {}
    activities: list[Exercise] = []
    for index in kept_indices:
        exercise = current.activities[index]
        updated = _edit_exercise(index, exercise, values, errors)
        activities.append(updated)

    if errors:
        raise CopiedDraftEditError(errors)

    return GymPayload(activities=activities)


def _edit_exercise(
    index: int,
    exercise: Exercise,
    values: Mapping[str, str],
    errors: dict[str, str],
) -> Exercise:
    prefix = f"copied.{index}."
    set_count = _parse_int_field(
        prefix + "sets",
        values,
        errors,
        default=len(exercise.sets),
        minimum=_MIN_SETS,
        maximum=_MAX_SETS,
        message="Enter sets, 1 to 50.",
    )
    resolved_set_count = set_count if set_count is not None else len(exercise.sets)
    reps = _parse_int_field(
        prefix + "reps",
        values,
        errors,
        default=None,
        minimum=_MIN_REPS,
        maximum=_MAX_REPS,
        message="Enter reps, 1 or more.",
    )

    load_key = prefix + "load"
    band_key = prefix + "band"
    update_load = exercise.measure != "band_reps" and load_key in values
    update_band = exercise.measure == "band_reps" and band_key in values

    parsed_load: Load | None = None
    has_load_error = False
    if update_load:
        parsed_load, has_load_error = _parse_load(
            load_key, values[load_key], exercise.sets[0].load, errors
        )

    parsed_band: str | None = None
    if update_band:
        raw_band = values[band_key].strip()
        if not raw_band:
            errors[band_key] = "Enter the band's name."
        else:
            parsed_band = raw_band

    target_sets = list(exercise.sets[:resolved_set_count])
    if len(target_sets) < resolved_set_count:
        target_sets.extend([target_sets[-1]] * (resolved_set_count - len(target_sets)))

    updated_sets = [
        GymSet(
            reps=reps if reps is not None else gym_set.reps,
            load=parsed_load if (update_load and not has_load_error) else gym_set.load,
            duration_s=gym_set.duration_s,
            distance_m=gym_set.distance_m,
            band_label=(
                parsed_band if (update_band and parsed_band is not None) else gym_set.band_label
            ),
            incline_pct=gym_set.incline_pct,
            machine_level=gym_set.machine_level,
            watts=gym_set.watts,
        )
        for gym_set in target_sets
    ]
    return exercise.model_copy(update={"sets": updated_sets})


def _parse_int_field(
    key: str,
    values: Mapping[str, str],
    errors: dict[str, str],
    *,
    default: int | None,
    minimum: int,
    maximum: int,
    message: str,
) -> int | None:
    if key not in values:
        return default
    raw = values[key].strip()
    if not raw:
        errors[key] = message
        return default
    try:
        parsed = int(raw)
    except ValueError:
        errors[key] = message
        return default
    if not minimum <= parsed <= maximum:
        errors[key] = message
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
        return None, False
    try:
        parsed = float(raw)
    except ValueError:
        errors[key] = "Enter a load in kg above 0."
        return None, True
    if not math.isfinite(parsed) or parsed <= 0:
        errors[key] = "Enter a load in kg above 0."
        return None, True
    if stored_load is not None and stored_load.kg == parsed:
        return stored_load, False
    return normalize_load(f"{raw} kg", parsed, "kg"), False
