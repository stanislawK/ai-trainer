"""Climbing as the app's own domain objects, for scenarios (ADR-0013, #883)."""

from datetime import date

from ai_trainer.domain.sports.climbing.normalize import normalize_grade
from ai_trainer.domain.sports.climbing.payload import (
    AscentStyle,
    ClimbingActivity,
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


def climbing_session(
    day: date, *climbs: ClimbingActivity, timezone: str = "Europe/Warsaw"
) -> SessionDraft:
    """The draft of one visit on the athlete's local `day`."""
    return SessionDraft(
        occurred_on=day,
        date_source="stated",
        timezone=timezone,
        payload=ClimbingPayload(activities=list(climbs)).model_dump(mode="json"),
    )
