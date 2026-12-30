"""Grade scale detection (ADR-0006, ADR-0027). Case matters: "6A" is Fontainebleau, "6a" French,
unless the climb's kind says which: a grade written either way is Font on a boulder and French on
a route, since athletes type the letter in either case (ticket #164, owner-directed 2026-10-21).
Kurtyka ("VI.3", "vi.3") is always Kurtyka, in either letter case (#1023). A bare number or colour
becomes "gym", and a Roman grade ("VI+") becomes "uiaa", only when the session's venue uses that
grading for the climb's discipline (ticket #974). A string no pattern matches keeps its original
text and gets no scale, so nothing is invented. Only surrounding whitespace is trimmed."""

import re
from collections.abc import Mapping

from pydantic import JsonValue

from ai_trainer.domain.sports.climbing.payload import (
    ClimbingActivity,
    ClimbingKind,
    ClimbingPayload,
    Grade,
    GradeScale,
)
from ai_trainer.domain.venues import (
    ColoursGrading,
    NumbersGrading,
    StandardGrading,
    Venue,
    VenueGrading,
)

_SCALE_PATTERNS: tuple[tuple[GradeScale, re.Pattern[str]], ...] = (
    ("font", re.compile(r"[3-9][ABC]\+?")),
    ("french", re.compile(r"[3-9][abc]\+?")),
    ("kurtyka", re.compile(r"[Vv][Ii]\.[1-8][+-]?")),
    # ASCII digits only, and only grades that exist: V0-V17 (plus VB), 5.0-5.15.
    ("v", re.compile(r"[Vv](B|1[0-7]|[0-9])[+-]?")),
    ("yds", re.compile(r"5\.(1[0-5]|[0-9])([abcd]|[+-])?")),
)
_UIAA_PATTERN = re.compile(r"(?:XII|XI|X|IX|VIII|VII|VI|IV|V|III|II|I)[+-]?")
_NUMBER_PATTERN = re.compile(r"[0-9]+")


def detect_scale(original: str) -> GradeScale | None:
    for scale, pattern in _SCALE_PATTERNS:
        if pattern.fullmatch(original):
            return scale
    return None


def _kind_scale(kind: ClimbingKind) -> GradeScale:
    return "font" if kind == "boulder" else "french"


def venue_grading_for(venue: Venue | None, kind: ClimbingKind) -> VenueGrading | None:
    """The venue's grading for a climb's discipline, if known."""
    if venue is None:
        return None
    return venue.boulder_grading if kind == "boulder" else venue.route_grading


def _venue_scale(text: str, kind: ClimbingKind | None, venue: Venue | None) -> GradeScale | None:
    if kind is None:
        return None
    grading = venue_grading_for(venue, kind)
    if isinstance(grading, NumbersGrading):
        if _NUMBER_PATTERN.fullmatch(text) and grading.min <= int(text) <= grading.max:
            return "gym"
    elif isinstance(grading, ColoursGrading):
        folded = text.casefold()
        if any(colour.casefold() == folded for colour in grading.colours):
            return "gym"
    elif (
        isinstance(grading, StandardGrading)
        and grading.scale == "uiaa"
        and _UIAA_PATTERN.fullmatch(text)
    ):
        return "uiaa"
    return None


def normalize_grade(
    original: str, kind: ClimbingKind | None = None, *, venue: Venue | None = None
) -> Grade:
    """The grade as typed and its scale; with the climb's `kind`, a Font or French grade takes
    the kind's scale whatever its letter case. With a `venue`, bare numbers, colours and UIAA
    grades are read against the venue's grading for `kind`. `french` and `ordinal` stay null."""
    text = original.strip()
    scale = detect_scale(text)
    if kind is not None and scale in ("font", "french"):
        scale = _kind_scale(kind)
    elif scale is None:
        scale = _venue_scale(text, kind, venue)
    return Grade(original=text, scale=scale)


def reread_climbing_grades(
    payload: Mapping[str, JsonValue], venue: Venue | None
) -> ClimbingPayload:
    """Recompute every non-null grade's scale against `venue` without inventing equivalents. A
    climb on a training board isn't the gym's, so its grade is read without the venue (B55). A
    drill has no grade."""
    current = ClimbingPayload.model_validate(payload)
    activities = [
        activity.model_copy(
            update={
                "grade": normalize_grade(
                    activity.grade.original,
                    activity.kind,
                    venue=venue if activity.board is None else None,
                )
            }
        )
        if isinstance(activity, ClimbingActivity) and activity.grade is not None
        else activity
        for activity in current.activities
    ]
    return current.model_copy(update={"activities": activities})


def grade_in_scale(original: str, kind: ClimbingKind) -> str:
    """The grade as a reading of `kind` would show it (ticket #164): a Font or French grade in
    the case of the kind's scale, Font for a boulder and French for a route, so "7a" read as a
    boulder is "7A". A grade of any other scale already says its scale and is left as typed."""
    text = original.strip()
    if detect_scale(text) not in ("font", "french"):
        return text
    return text.upper() if _kind_scale(kind) == "font" else text.lower()
