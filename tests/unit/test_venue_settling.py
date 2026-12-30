"""Unit tests for `ClimbingVenueSettler` (ADR-0027, PRD 0015 B28, B29, #980)."""

from datetime import date
from uuid import UUID, uuid4

import pytest

from ai_trainer.application.venue_settling import ClimbingVenueSettler
from ai_trainer.application.venues import MyGyms
from ai_trainer.domain.sports.climbing.normalize import normalize_grade
from ai_trainer.domain.sports.climbing.payload import (
    ClimbingActivity,
    ClimbingKind,
    ClimbingPayload,
)
from ai_trainer.domain.training import SessionDraft
from ai_trainer.domain.venues import (
    ColoursGrading,
    Discipline,
    NumbersGrading,
    StandardGrading,
    Venue,
    VenueDetails,
    VenueGrading,
)
from tests.chat_support import FROZEN_NOW, FixedClock, InMemoryVenues


def _draft(
    *activities: tuple[ClimbingKind, str | None],
    outdoors: bool = False,
    new_gym_name: str | None = None,
) -> SessionDraft:
    payload = ClimbingPayload(
        activities=[
            ClimbingActivity(
                kind=kind,
                count=1,
                grade=None if raw is None else normalize_grade(raw, kind),
            )
            for kind, raw in activities
        ]
    )
    return SessionDraft(
        occurred_on=date(2026, 10, 2),
        date_source="assumed_today",
        timezone="Europe/Warsaw",
        outdoors=outdoors,
        new_gym_name=new_gym_name,
        payload=payload.model_dump(mode="json"),
    )


def _settler() -> tuple[ClimbingVenueSettler, InMemoryVenues]:
    venues = InMemoryVenues()
    return ClimbingVenueSettler(MyGyms(venues, FixedClock())), venues


async def _add_gym(
    venues: InMemoryVenues,
    user_id: UUID,
    name: str,
    disciplines: tuple[Discipline, ...],
    *,
    boulder_grading: VenueGrading | None = None,
    route_grading: VenueGrading | None = None,
) -> Venue:
    return await venues.add(
        user_id,
        VenueDetails(
            name=name,
            disciplines=disciplines,
            boulder_grading=boulder_grading,
            route_grading=route_grading,
        ),
        when=FROZEN_NOW,
    )


# AC 1 (#980)
@pytest.mark.parametrize(
    ("grading", "grade_text"),
    [
        (NumbersGrading(min=1, max=8), "6"),
        (ColoursGrading(colours=("red", "blue")), "red"),
    ],
    ids=["numbers", "colours"],
)
async def test_only_bouldering_gym_fills_bare_number_and_colours(
    grading: VenueGrading, grade_text: str
) -> None:
    settler, venues = _settler()
    user_id = uuid4()
    gym = await _add_gym(venues, user_id, "Murall", (Discipline.BOULDER,), boulder_grading=grading)

    found = await settler.only_gym(user_id, _draft(("boulder", grade_text)))

    assert found == gym.id


# AC 3 (#980)
async def test_unsaved_new_gym_name_fills_nothing() -> None:
    settler, venues = _settler()
    user_id = uuid4()
    await _add_gym(
        venues,
        user_id,
        "Murall",
        (Discipline.BOULDER,),
        boulder_grading=NumbersGrading(min=1, max=8),
    )

    found = await settler.only_gym(user_id, _draft(("boulder", "6"), new_gym_name="Bloc"))

    assert found is None


# AC 4 (#980)
@pytest.mark.parametrize("grade_text", ["6A", "6a", "VI.3", "V4", "5.10a"])
async def test_font_grades_fill_nothing(grade_text: str) -> None:
    settler, venues = _settler()
    user_id = uuid4()
    await _add_gym(
        venues,
        user_id,
        "Murall",
        (Discipline.BOULDER,),
        boulder_grading=NumbersGrading(min=1, max=8),
    )

    found = await settler.only_gym(user_id, _draft(("boulder", grade_text)))

    assert found is None


async def test_no_grade_fills_nothing() -> None:
    settler, venues = _settler()
    user_id = uuid4()
    await _add_gym(
        venues,
        user_id,
        "Murall",
        (Discipline.BOULDER,),
        boulder_grading=NumbersGrading(min=1, max=8),
    )

    assert await settler.only_gym(user_id, _draft(("boulder", None))) is None


async def test_no_gym_or_wrong_discipline_fills_nothing() -> None:
    settler, venues = _settler()
    user_id = uuid4()

    assert await settler.only_gym(user_id, _draft(("boulder", "6"))) is None

    await _add_gym(
        venues, user_id, "Murall", (Discipline.LEAD,), route_grading=NumbersGrading(min=1, max=8)
    )
    assert await settler.only_gym(user_id, _draft(("boulder", "6"))) is None


async def test_multiple_gyms_for_discipline_fill_nothing() -> None:
    settler, venues = _settler()
    user_id = uuid4()
    await _add_gym(
        venues,
        user_id,
        "Murall",
        (Discipline.BOULDER,),
        boulder_grading=NumbersGrading(min=1, max=8),
    )
    # Second gym offers the same discipline without numbers/colours grading configured:
    # must still not guess which gym the climb was at.
    await _add_gym(venues, user_id, "Avatar", (Discipline.BOULDER,))

    assert await settler.only_gym(user_id, _draft(("boulder", "6"))) is None


@pytest.mark.parametrize(
    ("grading", "grade_text"),
    [
        (NumbersGrading(min=1, max=8), "12"),
        (ColoursGrading(colours=("red", "blue")), "purple"),
    ],
    ids=["out-of-range-number", "unknown-colour"],
)
async def test_out_of_range_number_or_unknown_colour_fills_nothing(
    grading: VenueGrading, grade_text: str
) -> None:
    settler, venues = _settler()
    user_id = uuid4()
    await _add_gym(venues, user_id, "Murall", (Discipline.BOULDER,), boulder_grading=grading)

    assert await settler.only_gym(user_id, _draft(("boulder", grade_text))) is None


@pytest.mark.parametrize(
    ("grading", "grade_text"),
    [
        (None, "6"),
        (StandardGrading(scale="uiaa"), "VI+"),
    ],
    ids=["unconfigured", "uiaa"],
)
async def test_unconfigured_or_uiaa_gym_fills_nothing(
    grading: VenueGrading | None, grade_text: str
) -> None:
    settler, venues = _settler()
    user_id = uuid4()
    await _add_gym(venues, user_id, "Murall", (Discipline.BOULDER,), boulder_grading=grading)

    assert await settler.only_gym(user_id, _draft(("boulder", grade_text))) is None


async def test_outdoors_draft_fills_nothing() -> None:
    settler, venues = _settler()
    user_id = uuid4()
    await _add_gym(
        venues,
        user_id,
        "Murall",
        (Discipline.BOULDER,),
        boulder_grading=NumbersGrading(min=1, max=8),
    )

    assert await settler.only_gym(user_id, _draft(("boulder", "6"), outdoors=True)) is None


# AC 5 (#980)
async def test_other_athletes_gym_is_never_used() -> None:
    settler, venues = _settler()
    ada, ben = uuid4(), uuid4()
    await _add_gym(
        venues,
        ben,
        "Ben's Gym",
        (Discipline.BOULDER,),
        boulder_grading=NumbersGrading(min=1, max=8),
    )

    assert await settler.only_gym(ada, _draft(("boulder", "6"))) is None


async def test_multi_activity_with_bare_number_and_font_fills_only_gym() -> None:
    settler, venues = _settler()
    user_id = uuid4()
    gym = await _add_gym(
        venues,
        user_id,
        "Murall",
        (Discipline.BOULDER,),
        boulder_grading=NumbersGrading(min=1, max=8),
    )

    found = await settler.only_gym(user_id, _draft(("boulder", "6"), ("boulder", "6A")))

    assert found == gym.id


async def test_multi_activity_mixing_disciplines_when_gym_lacks_one_fills_nothing() -> None:
    settler, venues = _settler()
    user_id = uuid4()
    await _add_gym(
        venues,
        user_id,
        "Murall",
        (Discipline.BOULDER,),
        boulder_grading=NumbersGrading(min=1, max=8),
    )

    found = await settler.only_gym(user_id, _draft(("boulder", "6"), ("lead", "6")))

    assert found is None


def _with_board(draft: SessionDraft, *boards: str | None) -> SessionDraft:
    """`draft` with each climb on the board at its position."""
    payload = ClimbingPayload.model_validate(draft.payload)
    climbs = [
        climb.model_copy(update={"board": board})
        for climb, board in zip(payload.activities, boards, strict=True)
    ]
    on_boards = ClimbingPayload(activities=climbs).model_dump(mode="json")
    return draft.model_copy(update={"payload": on_boards})


# AC 3 (#982)
async def test_a_board_climb_fills_no_gym() -> None:
    settler, venues = _settler()
    user_id = uuid4()
    gym = await _add_gym(
        venues,
        user_id,
        "Murall",
        (Discipline.BOULDER,),
        boulder_grading=NumbersGrading(min=1, max=8),
    )

    alone = _with_board(_draft(("boulder", "6")), "MoonBoard")
    # The wall's "6" still fills the gym, and a board's "12" it can't read doesn't stop it.
    beside = _with_board(_draft(("boulder", "12"), ("boulder", "6")), "MoonBoard", None)

    assert await settler.only_gym(user_id, alone) is None
    assert await settler.only_gym(user_id, beside) == gym.id


# AC 3 (#982)
async def test_a_board_climb_asks_no_gym() -> None:
    settler, venues = _settler()
    user_id = uuid4()
    for name in ("Avatar", "Murall"):
        await _add_gym(
            venues,
            user_id,
            name,
            (Discipline.BOULDER,),
            boulder_grading=NumbersGrading(min=1, max=8),
        )

    alone = _with_board(_draft(("boulder", "6")), "MoonBoard")
    beside = _with_board(_draft(("boulder", "12"), ("boulder", "6")), "MoonBoard", None)

    assert await settler.several_gyms(user_id, alone) == ()
    asked = await settler.several_gyms(user_id, beside)
    assert [venue.name for venue in asked] == ["Avatar", "Murall"]
