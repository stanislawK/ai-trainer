"""Training for the Statistics page and its weekly report (ADR-0013, #884)."""

from datetime import datetime, time, timedelta

from ai_trainer.domain.goals import Goal, GoalKind
from scripts.seed.builders.chat import ZONE, at, earlier_today, local_day, session
from scripts.seed.builders.gym import GYM_PROFILE, gym_session, lift
from scripts.seed.scenario import Scenario, SeedData, SeedSession


def _squats(logged_at: datetime, kg: float) -> SeedSession:
    return session(
        "gym",
        f"Back squat 4x10 at {kg:g} kg",
        logged_at,
        gym_session(
            logged_at.astimezone(ZONE).date(),
            lift("Back squat", sets=4, reps=10, kg=kg),
            timezone=ZONE.key,
        ),
    )


def _build(anchor: datetime) -> SeedData:
    return SeedData(
        sport_profiles={"gym": GYM_PROFILE},
        goals=(
            Goal(
                text="Squat 120 kg",
                target_date=local_day(anchor, 0) + timedelta(days=60),
                sport_id="gym",
                kind=GoalKind.STRENGTH,
            ),
        ),
        # Today's counts in every range and this week's report, the other only from 30 days up.
        sessions=(_squats(at(anchor, 20, time(18)), 50), _squats(earlier_today(anchor), 60)),
    )


SCENARIOS = (
    Scenario(
        "stats",
        "2 squat sessions, today and 20 days ago, and a strength goal, for Statistics.",
        "training",
        _build,
    ),
)
