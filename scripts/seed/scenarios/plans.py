"""Confirmed training plans: a gym one with structured steps and recent unlinked sessions for
workout detail and manual linking (ADR-0043, #1077, #1083), and a cycling one of timed steps
(#1080)."""

from datetime import date, datetime, time, timedelta

from pydantic import JsonValue

from ai_trainer.domain.plan_workouts import (
    PlannedScience,
    PlannedStep,
    PlannedWorkout,
    RideEffort,
    StepInterval,
    StepKind,
)
from ai_trainer.domain.plans import PlanPhase, PlanProposal, ProposedSession
from scripts.seed.builders.chat import at, local_day, session
from scripts.seed.builders.cycling import CYCLING_PROFILE
from scripts.seed.builders.gym import GYM_PROFILE, gym_session, lift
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
    steps: list[JsonValue] = [
        {
            "kind": "warm_up",
            "what_to_do": "Easy brisk walk or stationary bike, then slow arm circles.",
            "amount": "5 min",
            "exercise": None,
            "difficulty_guidance": "",
            "effort_feel": "Easy",
            "rest": "",
            "stop_cue": "",
            "alternatives": [],
        },
    ]
    for name in names:
        steps.append(
            {
                "kind": "main",
                "what_to_do": name,
                "amount": f"{sets} x 10",
                "exercise": None,
                "difficulty_guidance": "Pick a weight where you could still do 2-3 steady reps.",
                "effort_feel": "Easy" if sets == 2 else "Moderate",
                "rest": "90 seconds",
                "stop_cue": "Stop if form breaks or a joint feels sharp pain.",
                "alternatives": [],
            }
        )
    workout: dict[str, JsonValue] = {
        "heavy": ["legs", "push", "pull"],
        "what": f"{title}: warm-up plus {len(names)} guided strength lifts.",
        "why": "Each big muscle group twice a week builds steady strength without excess soreness.",
        "personal_tailoring": "Monday and Thursday spacing leaves two days between gym sessions.",
        "science": {
            "evidence": "insufficient",
            "claims": [],
            "uncertainty_or_conflict": (
                "Sample data for local testing, written by hand: no sources were read."
            ),
        },
        "steps": steps,
    }
    return ProposedSession(
        week_number=week,
        scheduled_date=monday + timedelta(weeks=week - 1, days=offset),
        title=title,
        duration_min=45,
        effort_label="Easy" if sets == 2 else "Moderate",
        why_line="Each big muscle group twice a week.",
        workout=workout,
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
    recent_unlinked = (
        session(
            "gym",
            "Goblet squat 3x10 at 16 kg, seated cable row 3x10 at 35 kg",
            at(anchor, 2, time(18, 15)),
            gym_session(
                local_day(anchor, 2),
                lift("Goblet squat", sets=3, reps=10, kg=16),
                lift("Seated cable row", sets=3, reps=10, kg=35),
                duration_min=42,
                rpe=6,
            ),
        ),
        session(
            "gym",
            "Romanian deadlift 3x10 at 30 kg, lat pulldown 3x10 at 30 kg",
            at(anchor, 5, time(17, 45)),
            gym_session(
                local_day(anchor, 5),
                lift("Romanian deadlift", sets=3, reps=10, kg=30),
                lift("Lat pulldown", sets=3, reps=10, kg=30),
                duration_min=48,
                rpe=7,
            ),
        ),
    )
    return SeedData(
        sport_profiles={"gym": GYM_PROFILE},
        plans=(SeedPlan("gym", proposal),),
        sessions=recent_unlinked,
    )


_RIDE_WEEKS = 4
_NO_SOURCES = "Sample data for local testing, written by hand: no sources were read."


def _riding(effort: RideEffort, work: int, *, repeats: int = 1, recovery: int = 0) -> StepInterval:
    return StepInterval(
        repeats=repeats, work_seconds=work, effort=effort, recovery_seconds=recovery
    )


def _ride_step(
    kind: StepKind, what: str, amount: str, feel: str, ride: StepInterval
) -> PlannedStep:
    return PlannedStep(
        kind=kind,
        what_to_do=what,
        amount=amount,
        exercise=None,
        difficulty_guidance="Ease off if you can't keep the effort even." if kind == "main" else "",
        effort_feel=feel,
        rest="2 minutes of very easy riding after each" if ride.recovery_seconds else "None",
        stop_cue="Stop if a knee hurts or you feel dizzy." if kind == "main" else "",
        alternatives=(),
        intervals=ride,
    )


_WARM_UP = _ride_step(
    "warm_up", "Ride gently on a flat road.", "10 minutes", "You can sing.", _riding("easy", 600)
)
_COOL_DOWN = _ride_step(
    "cool_down", "Spin home gently.", "5 minutes", "Your breath is calm.", _riding("very_easy", 300)
)
# Days after Monday, the ride's title, its minutes, its effort and its main step.
_RIDES = (
    (
        1,
        "Short hills",
        30,
        "Hard",
        _ride_step(
            "main",
            "Ride up a gentle hill, then roll back down.",
            "4 times 1 minute",
            "You can say only a few words.",
            _riding("hard", 60, repeats=4, recovery=120),
        ),
    ),
    (
        5,
        "Steady ride",
        45,
        "Easy",
        _ride_step(
            "main",
            "Ride at an even pace.",
            "30 minutes",
            "You can talk in full sentences.",
            _riding("steady", 1800),
        ),
    ),
)


def _build_cycling(anchor: datetime) -> SeedData:
    today = local_day(anchor, 0)
    monday = today - timedelta(days=today.weekday())
    sessions = tuple(
        ProposedSession(
            week_number=week,
            scheduled_date=monday + timedelta(weeks=week - 1, days=offset),
            title=title,
            duration_min=minutes,
            effort_label=effort,
            why_line="One harder ride and one easy ride a week.",
            workout=PlannedWorkout(
                heavy=(),
                steps=(_WARM_UP, main, _COOL_DOWN),
                what=f"{title}: a warm-up, one main part and a cool-down.",
                why="Mixing easy and harder riding builds fitness without tiring you out.",
                personal_tailoring="Tuesday and Saturday leave days to recover between rides.",
                science=PlannedScience(
                    evidence="insufficient", claims=(), uncertainty_or_conflict=_NO_SOURCES
                ),
            ).model_dump(mode="json"),
        )
        for week in range(1, _RIDE_WEEKS + 1)
        for offset, title, minutes, effort, main in _RIDES
    )
    proposal = PlanProposal(
        title="First 4 weeks on the bike",
        goal_text="Ride an hour without getting tired",
        weeks_count=_RIDE_WEEKS,
        start_date=monday,
        assumptions=("Two rides a week, Tuesday and Saturday",),
        why_summary="One harder ride and one easy ride leave time to recover.",
        evidence_notes=_NO_SOURCES,
        phases=(
            PlanPhase(name="Settle in", start_week=1, end_week=2, focus_summary="Easy riding"),
            PlanPhase(name="Build", start_week=3, end_week=4, focus_summary="Steady riding"),
        ),
        sessions=sessions,
    )
    return SeedData(
        sport_profiles={"cycling": CYCLING_PROFILE}, plans=(SeedPlan("cycling", proposal),)
    )


SCENARIOS = (
    Scenario(
        "plans_beginner",
        "An active 8-week beginner gym plan on Mondays and Thursdays, in its first week, "
        "with two recent unlinked gym sessions.",
        "training",
        _build,
    ),
    Scenario(
        "plans_cycling",
        "An active 4-week beginner cycling plan on Tuesdays and Saturdays, in its first week, "
        "with timed steps.",
        "training",
        _build_cycling,
    ),
)
