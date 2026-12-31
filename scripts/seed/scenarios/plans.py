"""A confirmed training plan, before anything has been logged for it (ADR-0043, #1077)."""

from datetime import date, datetime, timedelta

from pydantic import JsonValue

from ai_trainer.domain.plans import PlanPhase, PlanProposal, ProposedSession
from scripts.seed.builders.chat import local_day
from scripts.seed.builders.gym import GYM_PROFILE
from scripts.seed.scenario import Scenario, SeedData, SeedPlan

_WEEKS = 8
# The phase's last week, its name and focus, and the sets of every exercise in it.
_PHASES = (
    (3, "Learn the lifts", "Technique with light weights", 2),
    (6, "Build", "A little more weight each week", 3),
    (8, "Consolidate", "The same weights, moved well", 3),
)
# Days after Monday, the session's title and its exercises.
_DAYS = (
    (0, "Full body A", ("Goblet squat", "Bench press", "Seated cable row")),
    (3, "Full body B", ("Romanian deadlift", "Lat pulldown", "Overhead press")),
)


def _session(
    monday: date, week: int, sets: int, day: tuple[int, str, tuple[str, ...]]
) -> ProposedSession:
    offset, title, names = day
    steps: list[JsonValue] = [{"name": name, "sets": sets, "reps": 10} for name in names]
    return ProposedSession(
        week_number=week,
        scheduled_date=monday + timedelta(weeks=week - 1, days=offset),
        title=title,
        duration_min=45,
        effort_label="Easy" if sets == 2 else "Moderate",
        why_line="Each big muscle group twice a week.",
        workout={"steps": steps},
    )


def _build(anchor: datetime) -> SeedData:
    today = local_day(anchor, 0)
    monday = today - timedelta(days=today.weekday())
    phases, sessions, start = [], [], 1
    for end, name, focus, sets in _PHASES:
        phases.append(PlanPhase(name=name, start_week=start, end_week=end, focus_summary=focus))
        sessions += [
            _session(monday, week, sets, day) for week in range(start, end + 1) for day in _DAYS
        ]
        start = end + 1
    proposal = PlanProposal(
        title="First 8 weeks in the gym",
        goal_text="Get stronger and learn the main lifts",
        weeks_count=_WEEKS,
        start_date=monday,
        assumptions=("Two days a week, Monday and Thursday", "A gym with machines and barbells"),
        why_summary="Two full-body days leave time to recover and to practise each lift.",
        evidence_notes="Sample data for local testing, written by hand: no sources were read.",
        phases=tuple(phases),
        sessions=tuple(sessions),
    )
    return SeedData(sport_profiles={"gym": GYM_PROFILE}, plans=(SeedPlan("gym", proposal),))


SCENARIOS = (
    Scenario(
        "plans_beginner",
        "An active 8-week beginner gym plan on Mondays and Thursdays, in its first week.",
        "training",
        _build,
    ),
)
