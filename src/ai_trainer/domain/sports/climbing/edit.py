"""The athlete's edit of a climbing draft (PRD-0004 F2, ticket #158) or of a saved climbing session
in History (PRD 0015 B4, ticket #978): each climb's count, grade, style, board and angle, and each
drill's name and measures (B56, ticket #985), by position. What the edit leaves out stays as it
was, and `ClimbingPayload` validates the result. A changed grade's scale comes from code, the
activity's kind and the session's gym, as in an extraction; an unchanged one keeps the scale it was
saved with, unless the climb moved on or off a training board, whose grades are never the gym's
(B55, ticket #982)."""

from collections.abc import Mapping

from pydantic import JsonValue, ValidationError
from pydantic_core import InitErrorDetails

from ai_trainer.domain.sports.climbing.normalize import normalize_grade
from ai_trainer.domain.sports.climbing.payload import (
    ClimbingActivity,
    ClimbingKind,
    ClimbingPayload,
)
from ai_trainer.domain.venues import Venue

_EDITABLE = ("count", "style", "board", "angle")
_DRILL_EDITABLE = ("name", "sets", "reps", "work_s", "rest_s", "edge_mm", "added_load_kg")


def apply_climbing_edit(
    payload: Mapping[str, JsonValue],
    changes: Mapping[str, JsonValue],
    *,
    venue: Venue | None = None,
) -> ClimbingPayload:
    """`payload` is the stored climbing payload and `changes` the athlete's form, with its
    `activities` as a list of `{count, grade, style, board, angle}` strings for climbs or
    `{name, sets, reps, work_s, rest_s, edge_mm, added_load_kg}` strings for drills. Raises
    `ValidationError`, located at the payload's own fields, when the result isn't valid."""
    current = ClimbingPayload.model_validate(payload)
    activities = [activity.model_dump(mode="json") for activity in current.activities]
    edits = changes.get("activities")
    if isinstance(edits, list):
        for activity, edit, entry in zip(activities, edits, current.activities, strict=False):
            if isinstance(edit, dict):
                if isinstance(entry, ClimbingActivity):
                    _apply(activity, edit, entry.kind, venue=venue)
                else:
                    _apply_drill(activity, edit)
    try:
        return ClimbingPayload.model_validate(
            {**current.model_dump(mode="json"), "activities": activities}
        )
    except ValidationError as error:
        raise _at_form_fields(error) from None


def _at_form_fields(error: ValidationError) -> ValidationError:
    """The same errors without the activity's type in their location, which Pydantic adds after
    its position, so each names its form field: `activities.1.count`."""
    return ValidationError.from_exception_data(
        error.title,
        [
            InitErrorDetails(
                type=detail["type"],
                loc=(*detail["loc"][:2], *detail["loc"][3:]),
                input=detail["input"],
                ctx=detail.get("ctx", {}),
            )
            for detail in error.errors()
        ],
    )


def _apply_drill(activity: dict[str, JsonValue], edit: Mapping[str, JsonValue]) -> None:
    for field in _DRILL_EDITABLE:
        if field in edit:
            text = _stripped(edit[field])
            # A blank name is rejected; the measures are optional.
            activity[field] = None if text == "" and field != "name" else text


def _apply(
    activity: dict[str, JsonValue],
    edit: Mapping[str, JsonValue],
    kind: ClimbingKind,
    *,
    venue: Venue | None = None,
) -> None:
    stored = activity["grade"]
    was_on_board = activity["board"] is not None
    for field in _EDITABLE:
        if field in edit:
            text = _stripped(edit[field])
            # A blank count is rejected; the other fields are optional.
            activity[field] = None if text == "" and field != "count" else text
    on_board = activity["board"] is not None
    typed = edit.get("grade", stored["original"] if isinstance(stored, dict) else None)
    activity["grade"] = _grade(
        stored if on_board == was_on_board else None,
        _stripped(typed),
        kind,
        venue=None if on_board else venue,
    )


def _stripped(value: JsonValue) -> JsonValue:
    return value.strip() if isinstance(value, str) else value


def _grade(
    stored: JsonValue, typed: JsonValue, kind: ClimbingKind, *, venue: Venue | None = None
) -> JsonValue:
    """The `stored` grade when the athlete kept its text, so its derived fields stay; none when
    blank; else the typed text with its scale detected for the activity's kind and venue."""
    if not typed:
        return None
    if isinstance(stored, dict) and stored.get("original") == typed:
        return stored
    if not isinstance(typed, str):
        return typed
    return normalize_grade(typed, kind, venue=venue).model_dump(mode="json")
