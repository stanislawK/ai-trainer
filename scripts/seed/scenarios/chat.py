"""Conversations and unsettled drafts to look at in Chat (ADR-0013, ADR-0015, #883). All text
is synthetic and hand-written."""

from datetime import datetime, time

from scripts.seed.builders.chat import ZONE, at, chat, just_now, local_day, session
from scripts.seed.builders.cycling import CYCLING_PROFILE, cycling_session, ride
from scripts.seed.scenario import Scenario, SeedData, SeedDraft


def _chats(anchor: datetime) -> SeedData:
    return SeedData(
        chats=(
            chat(
                at(anchor, 10, time(20)),
                (
                    "How should I warm up before a hard bouldering session?",
                    "Start with **10 minutes** of easy movement so your shoulders and fingers "
                    "warm up gradually, *before* touching anything limit-level.\n\n"
                    "- 5 min off-the-wall mobility (`arm circles`, wrist rolls)\n"
                    "- 2-3 easy traverses or `V0-V2` problems\n\n"
                    "1. Climb one *easy* problem smoothly\n"
                    "2. Step up difficulty gradually across 3-4 problems\n"
                    "3. Rest **2-3 minutes** before your first hard try",
                ),
            ),
            chat(
                at(anchor, 6, time(8, 30)),
                (
                    "What should I eat before a three hour ride?",
                    "A carbohydrate-rich meal two to three hours before you start works well, and "
                    "carry something easy to eat on the bike.",
                ),
                (
                    "And how much should I drink?",
                    "A common starting point is about half a litre an hour, more when it is hot.",
                ),
            ),
            chat(
                at(anchor, 2, time(21)),
                (
                    "My legs are still sore from squats. Should I train today?",
                    "Mild soreness is normal. An easy session or another muscle group is fine; "
                    "sharp or one-sided pain is a reason to stop and get it checked.",
                ),
            ),
        )
    )


def _draft(anchor: datetime) -> SeedData:
    logged = just_now(anchor)
    one = ride(
        km=45.5,
        minutes=100,
        climb_m=420,
        zones={2: 60, 3: 30, 4: 10},
        avg_watts=186,
        weighted_watts=204,
        avg_hr=142,
        training_load=96.5,
    )
    log = session(
        "cycling",
        "Rode 45.5 km in 1 h 40, 420 m up, 186 W average, 204 W weighted, HR 142, "
        "load 96.5. Z2 60 min, Z3 30 min, Z4 10 min",
        logged,
        cycling_session(logged.astimezone(ZONE).date(), one, timezone=ZONE.key),
    )
    return SeedData(sport_profiles={"cycling": CYCLING_PROFILE}, drafts=(SeedDraft(log),))


def _draft_question(anchor: datetime) -> SeedData:
    day = local_day(anchor, 1)
    earlier = session(
        "cycling",
        "Commute to work, 12 km in 35 min, 80 m up, Z2 35 min",
        at(anchor, 1, time(8)),
        cycling_session(day, ride(km=12, minutes=35, climb_m=80, zones={2: 35}), timezone=ZONE.key),
    )
    later = session(
        "cycling",
        "Rode home the long way, 21 km in 55 min, 160 m up, Z2 55 min",
        at(anchor, 1, time(18)),
        cycling_session(
            day, ride(km=21, minutes=55, climb_m=160, zones={2: 55}), timezone=ZONE.key
        ),
    )
    return SeedData(
        sport_profiles={"cycling": CYCLING_PROFILE},
        drafts=(SeedDraft(later, asks_about=earlier),),
    )


SCENARIOS = (
    Scenario(
        "chats",
        "3 answered conversations from the last two weeks, with no training.",
        "training",
        _chats,
    ),
    Scenario(
        "draft",
        "A pending ride with power, heart rate and load, to confirm, edit or discard.",
        "training",
        _draft,
    ),
    Scenario(
        "draft-question",
        "A pending ride whose card asks if it belongs to the ride logged earlier that day.",
        "training",
        _draft_question,
    ),
)
