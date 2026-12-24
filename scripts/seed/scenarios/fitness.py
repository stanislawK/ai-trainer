"""Fitness and mobility training: a stretch, a rower and a circuit (B41-B43, ADR-0013, #884)."""

from datetime import datetime, time

from scripts.seed.builders.chat import ZONE, at, just_now, session
from scripts.seed.builders.gym import GYM_PROFILE, cardio, circuit, gym_session, hold
from scripts.seed.scenario import Scenario, SeedData, SeedDraft, SeedSession

_ROWER = "Rowing machine"


def _row_only(logged_at: datetime) -> SeedSession:
    """An earlier, slower row, so the rower has progress to show."""
    return session(
        "gym",
        f"{_ROWER} 2000 m in 8:40",
        logged_at,
        gym_session(
            logged_at.astimezone(ZONE).date(),
            cardio(_ROWER, metres=2000, seconds=520),
            timezone=ZONE.key,
        ),
    )


def _full(logged_at: datetime) -> SeedSession:
    return session(
        "gym",
        f"Hamstring stretch 45 s, {_ROWER} 2000 m in 8:20, 3 rounds of Kettlebell swing x10. "
        "50 min in all, RPE 7",
        logged_at,
        gym_session(
            logged_at.astimezone(ZONE).date(),
            hold("Hamstring stretch", seconds=45),
            cardio(_ROWER, metres=2000, seconds=500),
            *circuit(3, ("Kettlebell swing", 10)),
            timezone=ZONE.key,
            duration_min=50,
            rpe=7,
        ),
    )


def _fitness(anchor: datetime) -> SeedData:
    return SeedData(
        sport_profiles={"gym": GYM_PROFILE},
        sessions=(_row_only(at(anchor, 8, time(18))), _full(at(anchor, 1, time(18)))),
    )


def _fitness_draft(anchor: datetime) -> SeedData:
    return SeedData(
        sport_profiles={"gym": GYM_PROFILE},
        sessions=(_row_only(at(anchor, 7, time(18))),),
        drafts=(SeedDraft(_full(just_now(anchor))),),
    )


SCENARIOS = (
    Scenario(
        "fitness",
        "2 gym sessions with a stretch, a rower that got faster and a 3-round circuit.",
        "training",
        _fitness,
    ),
    Scenario(
        "fitness-draft",
        "A rower session a week ago, and today's stretch, faster row and circuit left pending.",
        "training",
        _fitness_draft,
    ),
)
