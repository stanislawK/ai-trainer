"""When a climbing draft's card asks which gym it was at, and what it offers (PRD 0015 B29, F9,
ADR-0015, ADR-0027, #981)."""

from datetime import date
from uuid import UUID, uuid4

import pytest

from ai_trainer.application.reply.store_draft import store_draft
from ai_trainer.application.venue_settling import ClimbingVenueSettler
from ai_trainer.application.venues import MyGyms
from ai_trainer.domain.chat import ChatRole
from ai_trainer.domain.clarification import StoredClarification
from ai_trainer.domain.sports.climbing.normalize import normalize_grade
from ai_trainer.domain.sports.climbing.payload import (
    CLIMBING_SPORT_ID,
    ClimbingActivity,
    ClimbingKind,
    ClimbingPayload,
)
from ai_trainer.domain.training import SessionDraft, StoredDraft
from ai_trainer.domain.venues import (
    ColoursGrading,
    Discipline,
    NumbersGrading,
    StandardGrading,
    Venue,
    VenueDetails,
    VenueGrading,
)
from tests.chat_support import (
    CLIMBING_EXTRACT_TEMPLATE,
    FROZEN_NOW,
    FixedClock,
    InMemoryChatRepository,
    InMemoryVenues,
    reply_services,
)

_NUMBERS = NumbersGrading(min=1, max=9)
_COLOURS = ColoursGrading(colours=("Yellow", "Green"))
_FONT = StandardGrading(scale="font")


def _boulders(name: str, grading: VenueGrading | None) -> VenueDetails:
    return VenueDetails(name=name, disciplines=(Discipline.BOULDER,), boulder_grading=grading)


class _Athlete:
    def __init__(self, *, max_options: int = 5) -> None:
        self.user_id = uuid4()
        self.venues = InMemoryVenues()
        self.chat = InMemoryChatRepository()
        gyms = MyGyms(self.venues, FixedClock())
        self.services = reply_services(
            self.chat,
            gyms=gyms,
            venue_settlers={CLIMBING_SPORT_ID: ClimbingVenueSettler(gyms)},
            max_clarification_options=max_options,
        )

    async def gym(self, details: VenueDetails) -> Venue:
        return await self.venues.add(self.user_id, details, when=FROZEN_NOW)

    async def log(
        self,
        *climbs: tuple[ClimbingKind, str | None],
        outdoors: bool = False,
        new_gym_name: str | None = None,
        venue_id: UUID | None = None,
    ) -> tuple[StoredDraft, StoredClarification | None]:
        message = await self.chat.add(
            self.user_id,
            await self.chat.start(self.user_id),
            ChatRole.USER,
            "one 6 boulder",
            FROZEN_NOW,
        )
        payload = ClimbingPayload(
            activities=[
                ClimbingActivity(
                    kind=kind, count=1, grade=None if raw is None else normalize_grade(raw, kind)
                )
                for kind, raw in climbs
            ]
        )
        return await store_draft(
            self.user_id,
            message,
            sport_id=CLIMBING_SPORT_ID,
            draft=SessionDraft(
                occurred_on=date(2026, 10, 2),
                date_source="assumed_today",
                timezone="Europe/Warsaw",
                outdoors=outdoors,
                new_gym_name=new_gym_name,
                payload=payload.model_dump(mode="json"),
            ),
            payload_version=1,
            template=CLIMBING_EXTRACT_TEMPLATE,
            services=self.services,
            venue_id=venue_id,
        )


def _offered(question: StoredClarification | None) -> list[str]:
    assert question is not None, "the card asks no gym question"
    return [option.id for option in question.clarification.options]


# AC 1 (#981)
async def test_two_bouldering_gyms_are_both_offered_for_a_bare_number() -> None:
    ada = _Athlete()
    avatar = await ada.gym(_boulders("Avatar", _COLOURS))
    murall = await ada.gym(_boulders("Murall", _NUMBERS))

    draft, question = await ada.log(("boulder", "6"))

    # Murall reads "6", so it comes first; Avatar only offers the discipline.
    assert _offered(question) == [str(murall.id), str(avatar.id), "outdoors", "another"]
    assert question is not None
    assert question.purpose == "venue"
    assert question.clarification.allow_free_text
    assert draft.athlete_venue_id is None


@pytest.mark.parametrize(
    ("gradings", "climb"),
    [
        ((_COLOURS, _FONT), "6"),
        ((_NUMBERS, None), "12"),
        ((_NUMBERS, _NUMBERS), "6B"),
        ((_NUMBERS, _NUMBERS), None),
        ((), "6"),
    ],
    ids=["no-gym-reads-it", "above-every-range", "a-font-grade", "no-grade", "no-gyms"],
)
async def test_no_question_when_no_gym_can_place_the_grade(
    gradings: tuple[VenueGrading | None, ...], climb: str | None
) -> None:
    ada = _Athlete()
    for index, grading in enumerate(gradings):
        await ada.gym(_boulders(f"Gym {index}", grading))

    draft, question = await ada.log(("boulder", climb))

    assert question is None
    assert draft.athlete_venue_id is None


@pytest.mark.parametrize(
    ("outdoors", "new_gym_name"), [(True, None), (False, "Bloc")], ids=["outdoors", "new-gym"]
)
async def test_no_question_when_the_log_says_where_it_was(
    outdoors: bool, new_gym_name: str | None
) -> None:
    ada = _Athlete()
    await ada.gym(_boulders("Avatar", _COLOURS))
    await ada.gym(_boulders("Murall", _NUMBERS))

    _, question = await ada.log(("boulder", "6"), outdoors=outdoors, new_gym_name=new_gym_name)

    assert question is None


async def test_no_question_when_the_log_names_a_saved_gym() -> None:
    ada = _Athlete()
    avatar = await ada.gym(_boulders("Avatar", _COLOURS))
    await ada.gym(_boulders("Murall", _NUMBERS))

    draft, question = await ada.log(("boulder", "6"), venue_id=avatar.id)

    assert question is None
    assert draft.athlete_venue_id == avatar.id


async def test_the_only_gym_that_offers_every_discipline_is_still_filled_in() -> None:
    ada = _Athlete()
    await ada.gym(_boulders("Avatar", _NUMBERS))
    murall = await ada.gym(
        VenueDetails(
            name="Murall",
            disciplines=(Discipline.BOULDER, Discipline.LEAD),
            boulder_grading=_NUMBERS,
            route_grading=_NUMBERS,
        )
    )

    draft, question = await ada.log(("boulder", "6"), ("lead", "5"))

    assert question is None
    assert draft.athlete_venue_id == murall.id


@pytest.mark.parametrize(
    ("max_options", "names"),
    [(5, ["Delta", "Echo", "Alpha"]), (4, ["Delta", "Echo"]), (2, None)],
    ids=["default", "two-gyms", "no-room-for-a-gym"],
)
async def test_gyms_that_read_the_grade_come_first_within_the_option_limit(
    max_options: int, names: list[str] | None
) -> None:
    ada = _Athlete(max_options=max_options)
    for name, grading in (
        ("Alpha", _COLOURS),
        ("Bravo", _FONT),
        ("Echo", _NUMBERS),
        ("Delta", _NUMBERS),
    ):
        await ada.gym(_boulders(name, grading))
    by_name = {gym.name: str(gym.id) for gym in ada.venues.own(ada.user_id)}

    _, question = await ada.log(("boulder", "6"))

    if names is None:
        assert question is None
    else:
        assert _offered(question) == [*(by_name[name] for name in names), "outdoors", "another"]


@pytest.mark.parametrize("outdoors", [True, False], ids=["outdoors", "new-gym"])
async def test_a_draft_that_says_where_it_was_has_no_gym_to_pick_or_ask_about(
    outdoors: bool,
) -> None:
    ada = _Athlete()
    draft, _ = await ada.log(("boulder", "6"))
    said = draft.draft.model_copy(
        update={"outdoors": outdoors, "new_gym_name": None if outdoors else "Bloc"}
    )
    settler = ada.services.venue_settlers[CLIMBING_SPORT_ID]
    gyms = [await ada.gym(_boulders(name, _NUMBERS)) for name in ("Avatar", "Murall")]

    assert settler.pick_only_gym(said, gyms[:1]) is None
    assert settler.fitting_gyms(said, gyms) == ()
