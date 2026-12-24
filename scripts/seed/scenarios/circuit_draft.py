"""A pending circuit to try the draft card on (B43, ADR-0013, #884)."""

from datetime import datetime

from scripts.seed.builders.chat import ZONE, just_now, session
from scripts.seed.builders.gym import GYM_PROFILE, circuit, gym_session, hold
from scripts.seed.scenario import Scenario, SeedData, SeedDraft


def _build(anchor: datetime) -> SeedData:
    logged = just_now(anchor)
    log = session(
        "gym",
        "3 rounds: 10 burpees, 15 squats, then a 45 s plank",
        logged,
        gym_session(
            logged.astimezone(ZONE).date(),
            *circuit(3, ("burpees", 10), ("squats", 15)),
            hold("plank", seconds=45),
            timezone=ZONE.key,
            date_source="assumed_today",
        ),
    )
    return SeedData(sport_profiles={"gym": GYM_PROFILE}, drafts=(SeedDraft(log),))


SCENARIOS = (
    Scenario(
        "circuit-draft",
        "A pending 3-round circuit and a plank, to confirm, edit or discard.",
        "training",
        _build,
    ),
)
