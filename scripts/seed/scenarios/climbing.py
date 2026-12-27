"""Climbing to look at in Chat (ADR-0013, #883). History lists no climbing until M2."""

from datetime import datetime, time, timedelta

from ai_trainer.domain.goals import Goal, GoalKind
from ai_trainer.domain.sport_profile import SportProfile
from ai_trainer.domain.venues import (
    ColoursGrading,
    Discipline,
    NumbersGrading,
    StandardGrading,
    VenueDetails,
)
from scripts.seed.builders.chat import ZONE, at, just_now, local_day, session
from scripts.seed.builders.climbing import climb, climbing_session
from scripts.seed.scenario import Scenario, SeedData, SeedDraft

# Days before the run, what was typed, and what it became. All within chat retention.
_VISITS = (
    (
        11,
        "Bouldering: 3x 6A, 2x 6B",
        (
            climb("boulder", "6A", count=3),
            climb("boulder", "6B", count=2),
        ),
    ),
    (8, "Lead: 2x 6a+ redpoint", (climb("lead", "6a+", count=2, style="redpoint"),)),
    (4, "Flashed a 6B+ boulder", (climb("boulder", "6B+", style="flash"),)),
    (
        1,
        "Top rope 3x 6b, then led a 6c onsight",
        (
            climb("top_rope", "6b", count=3),
            climb("lead", "6c", style="onsight"),
        ),
    ),
)

# How each gym grades its walls, for My gyms in Settings (#967).
_GYMS = (
    VenueDetails(
        name="Murall",
        disciplines=(Discipline.BOULDER, Discipline.LEAD),
        boulder_grading=NumbersGrading(min=1, max=9),
        route_grading=StandardGrading(scale="french"),
    ),
    VenueDetails(
        name="Avatar",
        disciplines=(Discipline.BOULDER,),
        boulder_grading=ColoursGrading(colours=("Yellow", "Green", "Blue", "Red", "Black")),
    ),
)


def _build(anchor: datetime) -> SeedData:
    logged = just_now(anchor)
    # Its gym is still to pick on the card (#970).
    draft = session(
        "climbing",
        "Bouldering: 2x 6A, 1x 6B",
        logged,
        climbing_session(
            logged.astimezone(ZONE).date(),
            climb("boulder", "6A", count=2),
            climb("boulder", "6B"),
            timezone=ZONE.key,
        ),
    )
    return SeedData(
        sport_profiles={
            "climbing": SportProfile(
                level="Boulders 6B, leads 6b+",
                sessions_per_week=2,
                session_minutes=120,
                preferred_days=(0, 3),
            )
        },
        goals=(
            Goal(
                text="Redpoint a 7a on a rope",
                target_date=local_day(anchor, 0) + timedelta(days=120),
                sport_id="climbing",
                kind=GoalKind.STRENGTH,
            ),
        ),
        sessions=tuple(
            session(
                "climbing",
                text,
                at(anchor, days_ago, time(19)),
                climbing_session(local_day(anchor, days_ago), *climbs, timezone=ZONE.key),
            )
            for days_ago, text, climbs in _VISITS
        ),
        drafts=(SeedDraft(draft),),
        gyms=_GYMS,
    )


SCENARIOS = (
    Scenario(
        "climbing",
        "4 climbing sessions over the last two weeks, Font boulders and French routes, "
        "a goal, a profile, two gyms and a pending draft to pick one on.",
        "training",
        _build,
    ),
)
