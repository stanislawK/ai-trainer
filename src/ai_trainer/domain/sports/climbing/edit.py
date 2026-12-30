"""The athlete's edit of a climbing draft (PRD-0004 F2, ticket #158) or of a saved climbing session
in History (PRD 0015 B4, ticket #978): each activity's count, grade and style, by position. What the
edit leaves out stays as it was, and `ClimbingPayload` validates the result. A changed grade's scale
comes from code, the activity's kind and the session's gym, as in an extraction; an unchanged one
keeps the scale it was saved with."""

from collections.abc import Mapping

from pydantic import JsonValue

from ai_trainer.domain.sports.climbing.normalize import normalize_grade
from ai_trainer.domain.sports.climbing.payload import ClimbingKind, ClimbingPayload
from ai_trainer.domain.venues import Venue

_EDITABLE = ("count", "grade", "style")


def apply_climbing_edit(
    payload: Mapping[str, JsonValue],
    changes: Mapping[str, JsonValue],
    *,
    venue: Venue | None = None,
) -> ClimbingPayload:
    """`payload` is the stored climbing payload and `changes` the athlete's form, with its
    `activities` as a list of `{count, grade, style}` strings. Raises `ValidationError`, located
    at the payload's own fields, when the result isn't a valid payload."""
    current = ClimbingPayload.model_validate(payload)
    activities = [activity.model_dump(mode="json") for activity in current.activities]
    edits = changes.get("activities")
    if isinstance(edits, list):
        for activity, edit, climb in zip(activities, edits, current.activities, strict=False):
            if isinstance(edit, dict):
                _apply(activity, edit, climb.kind, venue=venue)
    return ClimbingPayload.model_validate(
        {**current.model_dump(mode="json"), "activities": activities}
    )


def _apply(
    activity: dict[str, JsonValue],
    edit: Mapping[str, JsonValue],
    kind: ClimbingKind,
    *,
    venue: Venue | None = None,
) -> None:
    for field in _EDITABLE:
        if field not in edit:
            continue
        value = edit[field]
        text = value.strip() if isinstance(value, str) else value
        if field == "grade":
            activity["grade"] = _grade(activity.get("grade"), text, kind, venue=venue)
        elif field == "style":
            activity["style"] = text or None
        else:
            activity[field] = text


def _grade(
    stored: JsonValue, typed: JsonValue, kind: ClimbingKind, *, venue: Venue | None = None
) -> JsonValue:
    """The stored grade when the athlete kept its text, so its derived fields stay; none when
    blank; else the typed text with its scale detected for the activity's kind and venue."""
    if not typed:
        return None
    if isinstance(stored, dict) and stored.get("original") == typed:
        return stored
    if not isinstance(typed, str):
        return typed
    return normalize_grade(typed, kind, venue=venue).model_dump(mode="json")
