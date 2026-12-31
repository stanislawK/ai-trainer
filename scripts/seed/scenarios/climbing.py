"""Climbing to look at in Chat and History (ADR-0013, #883, #977)."""

from datetime import datetime, time, timedelta
from uuid import UUID

from ai_trainer.domain.goals import Goal, GoalKind
from ai_trainer.domain.sport_profile import SportProfile
from ai_trainer.domain.venues import (
    ColoursGrading,
    Discipline,
    NumbersGrading,
    StandardGrading,
    Venue,
    VenueArrival,
    VenueDetails,
)
from scripts.seed.builders.chat import ZONE, at, just_now, local_day, session
from scripts.seed.builders.climbing import climb, climbing_session, drill
from scripts.seed.builders.gym import gym_session, lift
from scripts.seed.scenario import Scenario, SeedArrival, SeedChat, SeedData, SeedDraft, SeedSession

# How each gym grades its walls, for My gyms in Settings (#967) and History (#977).
_MURALL_DETAILS = VenueDetails(
    name="Murall",
    disciplines=(Discipline.BOULDER, Discipline.LEAD),
    boulder_grading=NumbersGrading(min=1, max=9),
    route_grading=StandardGrading(scale="french"),
)
_AVATAR_DETAILS = VenueDetails(
    name="Avatar",
    disciplines=(Discipline.BOULDER,),
    boulder_grading=ColoursGrading(colours=("Yellow", "Green", "Blue", "Red", "Black")),
)
_GYMS = (_MURALL_DETAILS, _AVATAR_DETAILS)
_MURALL = Venue(
    id=UUID(int=1),
    name=_MURALL_DETAILS.name,
    disciplines=_MURALL_DETAILS.disciplines,
    boulder_grading=_MURALL_DETAILS.boulder_grading,
    route_grading=_MURALL_DETAILS.route_grading,
)
_AVATAR = Venue(
    id=UUID(int=2),
    name=_AVATAR_DETAILS.name,
    disciplines=_AVATAR_DETAILS.disciplines,
    boulder_grading=_AVATAR_DETAILS.boulder_grading,
)

# Days before the run, what was typed, gym name (if any), and what it became (within retention).
_VISITS = (
    (
        11,
        "Bouldering: 3x 6A, 2x 6B",
        None,
        (
            climb("boulder", "6A", count=3),
            climb("boulder", "6B", count=2),
        ),
    ),
    (8, "Lead: 2x 6a+ redpoint", None, (climb("lead", "6a+", count=2, style="redpoint"),)),
    # Only drills: no kind, no gym and nothing to edit yet (#983).
    (
        7,
        "Hangboard 6x 7 s on 15 mm with 5 kg, 3 min rest, then campus board 5 sets of 4",
        None,
        (
            drill("Hangboard", sets=6, work_s=7, rest_s=180, edge_mm=15, added_load_kg=5),
            drill("Campus board", sets=5, reps=4),
        ),
    ),
    # On training boards, whose bare "6" is not Murall's (#982), then a drill (#983).
    (
        6,
        "Murall: MoonBoard at 40°, 3x 6B+, then 2x 6 on the Kilter. Hangboard 5x 10 s on 20 mm",
        "Murall",
        (
            climb("boulder", "6B+", count=3, board="MoonBoard", angle=40),
            climb("boulder", "6", count=2, board="Kilter"),
            drill("Hangboard", sets=5, work_s=10, edge_mm=20),
        ),
    ),
    (
        4,
        "Murall boulders: 2x 6 flash, 1x 7",
        "Murall",
        (
            climb("boulder", "6", count=2, style="flash", venue=_MURALL),
            climb("boulder", "7", venue=_MURALL),
        ),
    ),
    (
        2,
        "Avatar boulders: 2x Blue, 1x Red",
        "Avatar",
        (
            climb("boulder", "Blue", count=2, venue=_AVATAR),
            climb("boulder", "Red", venue=_AVATAR),
        ),
    ),
    (
        1,
        "Top rope 3x 6b, then led a 6c onsight",
        None,
        (
            climb("top_rope", "6b", count=3),
            climb("lead", "6c", style="onsight"),
        ),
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
                climbing_session(local_day(anchor, days_ago), *activities, timezone=ZONE.key),
                gym=gym_name,
            )
            for days_ago, text, gym_name, activities in _VISITS
        ),
        drafts=(SeedDraft(draft),),
        gyms=_GYMS,
        venues=True,
    )


def _bouldering(logged: datetime, text: str, grade: str) -> SeedSession:
    return session(
        "climbing",
        text,
        logged,
        climbing_session(
            logged.astimezone(ZONE).date(), climb("boulder", grade), timezone=ZONE.key
        ),
    )


def _gym_question(anchor: datetime) -> SeedData:
    # A bare "6" that both gyms could be, and only Murall reads as its own (#981).
    asks = _bouldering(just_now(anchor), "one 6 boulder", "6")
    # "New session" on this one asks its gym next.
    earlier = _bouldering(at(anchor, 1, time(8)), "one 6A boulder", "6A")
    later = _bouldering(at(anchor, 1, time(18)), "one 6 boulder again", "6")
    return SeedData(
        sport_profiles={"climbing": SportProfile(level="Boulders 6B", sessions_per_week=2)},
        drafts=(
            SeedDraft(later, asks_about=earlier),
            SeedDraft(asks, asks_gym=(_MURALL.name, _AVATAR.name)),
        ),
        gyms=_GYMS,
    )


def _opener(gym: str) -> str:
    return f"I am on {gym} climbing gym for lead climbing"


def _arriving(name: str, sent_at: datetime) -> SeedChat:
    return SeedChat(
        arrives=SeedArrival(
            sport_id="climbing",
            text=_opener(name),
            sent_at=sent_at,
            read=VenueArrival(name=name, discipline=Discipline.LEAD),
        )
    )


def _arrival(anchor: datetime) -> SeedData:
    # One gym the athlete has saved, in another letter case, and one they haven't (#1026).
    return SeedData(
        sport_profiles={"climbing": SportProfile(level="Leads 6b+", sessions_per_week=2)},
        chats=(
            _arriving("murall", at(anchor, 1, time(18))),
            _arriving("eiger Wroclaw", just_now(anchor)),
        ),
        gyms=_GYMS,
    )


def _arrival_directory(anchor: datetime) -> SeedData:
    # In the directory: one gym, several, and none (#1028). The athlete has saved none.
    return SeedData(
        sport_profiles={"climbing": SportProfile(level="Leads 6b+", sessions_per_week=2)},
        chats=(
            _arriving("Makak", at(anchor, 2, time(18))),
            _arriving("Murall", at(anchor, 1, time(18))),
            _arriving("eiger Wroclaw", just_now(anchor)),
        ),
        venues=True,
    )


def _correction(anchor: datetime) -> SeedData:
    # The opener read as a gym log, whose "exercise" the card then asks about (#1027).
    logged = just_now(anchor)
    mistaken = lift("lead climbing", sets=1, reps=1).model_copy(update={"keep_name": False})
    log = session(
        "gym",
        _opener("eiger Wroclaw"),
        logged,
        gym_session(
            logged.astimezone(ZONE).date(),
            mistaken,
            timezone=ZONE.key,
            date_source="assumed_today",
        ),
    )
    return SeedData(
        sport_profiles={"climbing": SportProfile(level="Leads 6b+", sessions_per_week=2)},
        drafts=(SeedDraft(log, asks_exercise=mistaken.name_as_typed),),
        gyms=_GYMS,
    )


SCENARIOS = (
    Scenario(
        "climbing",
        "7 climbing sessions over the last two weeks (standard, gym-graded at Murall and "
        "Avatar, on training boards, and hangboard and campus board drills), a goal, a profile, "
        "two gyms and a pending draft to pick one on.",
        "training",
        _build,
    ),
    Scenario(
        "climbing-arrival",
        "2 chats that open with being at a gym for lead climbing, one saved and one new: each "
        "asks whether to use it.",
        "training",
        _arrival,
    ),
    Scenario(
        "climbing-arrival-directory",
        "3 chats that open with being at a gym for lead climbing, looked up in the seeded gym "
        "directory: one gym found, several to pick from, and one it doesn't list.",
        "training",
        _arrival_directory,
    ),
    Scenario(
        "climbing-correction",
        "A pending gym draft wrongly made from being at a gym for lead climbing: its card asks "
        "which exercise lead climbing is.",
        "training",
        _correction,
    ),
    Scenario(
        "climbing-gym-question",
        "2 pending climbs of a bare 6 with two gyms saved: one card asks which gym it was at, the "
        "other asks it after New session.",
        "training",
        _gym_question,
    ),
)
