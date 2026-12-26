"""A pending copied gym session draft matching the Copy session card mock (ADR-0013, #955)."""

from datetime import datetime, timedelta

from ai_trainer.domain.sports.gym.payload import Exercise, GymPayload, GymSet, Load
from ai_trainer.domain.training import SessionDraft
from scripts.seed.builders.chat import ZONE, just_now, session
from scripts.seed.builders.gym import GYM_PROFILE, gym_session
from scripts.seed.scenario import Scenario, SeedData, SeedDraft


def _mock_exercises() -> tuple[Exercise, ...]:
    return (
        Exercise(
            name_as_typed="Bench Press",
            keep_name=True,
            measure="load_reps",
            sets=[GymSet(reps=8, load=Load(original="70 kg", value=70, unit="kg", kg=70.0))] * 3,
        ),
        Exercise(
            name_as_typed="Lat Pulldown",
            keep_name=True,
            measure="load_reps",
            sets=[GymSet(reps=10, load=Load(original="55 kg", value=55, unit="kg", kg=55.0))] * 3,
        ),
        Exercise(
            name_as_typed="Assisted Pull-up",
            keep_name=True,
            measure="band_reps",
            sets=[GymSet(reps=8, band_label="red")] * 3,
        ),
        Exercise(
            name_as_typed="Dumbbell Row",
            keep_name=True,
            measure="load_reps",
            implements=2,
            sets=[GymSet(reps=10, load=Load(original="22.5 kg", value=22.5, unit="kg", kg=22.5))]
            * 3,
        ),
    )


def _build(anchor: datetime) -> SeedData:
    now = just_now(anchor)
    source_time = now - timedelta(days=5)
    source_date = source_time.astimezone(ZONE).date()
    today = now.astimezone(ZONE).date()
    exercises = _mock_exercises()

    past_log = session(
        "gym",
        (
            "Upper body: bench 3x8 70 kg, lat pulldown 3x10 55 kg, "
            "assisted pull-up 3x8 red band, db row 3x10 22.5 kg"
        ),
        source_time,
        gym_session(
            source_date,
            *exercises,
            timezone=ZONE.key,
            duration_min=45,
            rpe=7,
            date_source="stated",
        ),
    )
    copied_draft = session(
        "gym",
        "Same upper body session as Monday",
        now,
        SessionDraft(
            occurred_on=today,
            date_source="assumed_today",
            timezone=ZONE.key,
            duration_min=45,
            rpe=7,
            copied_from=source_date,
            payload=GymPayload(activities=list(exercises)).model_dump(mode="json"),
        ),
    )
    return SeedData(
        sport_profiles={"gym": GYM_PROFILE},
        sessions=(past_log,),
        drafts=(SeedDraft(copied_draft),),
    )


SCENARIOS = (
    Scenario(
        "copied-session-draft",
        "A past upper-body gym session and a pending copied draft matching the mock.",
        "training",
        _build,
    ),
)
