"""Climbing as the app's own domain objects, for scenarios (ADR-0013, #883)."""

from datetime import date

from ai_trainer.domain.sports.climbing.normalize import normalize_grade
from ai_trainer.domain.sports.climbing.payload import (
    AscentStyle,
    ClimbingActivity,
    ClimbingDrill,
    ClimbingKind,
    ClimbingPayload,
)
from ai_trainer.domain.training import SessionDraft
from ai_trainer.domain.venues import Venue


def climb(
    kind: ClimbingKind,
    grade: str,
    *,
    count: int = 1,
    style: AscentStyle | None = None,
    venue: Venue | None = None,
    board: str | None = None,
    angle: int | None = None,
) -> ClimbingActivity:
    """`count` climbs at `grade`: Font on a boulder and French on a rope, or by `venue` grading.
    A climb on a `board` is given no `venue`, as its grade is never the gym's (B55, #982)."""
    return ClimbingActivity(
        kind=kind,
        count=count,
        grade=normalize_grade(grade, kind, venue=venue),
        style=style,
        board=board,
        angle=angle,
    )


def drill(
    name: str,
    *,
    sets: int | None = None,
    reps: int | None = None,
    work_s: int | None = None,
    rest_s: int | None = None,
    edge_mm: float | None = None,
    added_load_kg: float | None = None,
) -> ClimbingDrill:
    """A drill with only the measures given, as a log states them (B56, #983)."""
    return ClimbingDrill(
        type="drill",
        name=name,
        sets=sets,
        reps=reps,
        work_s=work_s,
        rest_s=rest_s,
        edge_mm=edge_mm,
        added_load_kg=added_load_kg,
    )


def climbing_session(
    day: date, *activities: ClimbingActivity | ClimbingDrill, timezone: str = "Europe/Warsaw"
) -> SessionDraft:
    """The draft of one visit on the athlete's local `day`."""
    return SessionDraft(
        occurred_on=day,
        date_source="stated",
        timezone=timezone,
        payload=ClimbingPayload(activities=list(activities)).model_dump(mode="json"),
    )
