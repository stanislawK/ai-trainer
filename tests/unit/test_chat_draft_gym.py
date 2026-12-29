"""The gym on a climbing draft's card (PRD 0015 B29, F2, ADR-0027, #970): a venue bar opens the
athlete's saved gyms and Outdoors, a pick answers with the card, a gym that isn't in their list is
refused, and the logged row names the gym. Other sports' cards have no bar."""

import re
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from ai_trainer.application.drafts import OUTDOORS, set_draft_gym
from ai_trainer.application.venues import MyGyms
from ai_trainer.domain.chat import ChatRole
from ai_trainer.domain.sports.cycling.payload import CyclingPayload, Ride
from ai_trainer.domain.sports.gym.payload import Exercise, GymPayload, GymSet
from ai_trainer.domain.sports.registry import default_sport_registry
from ai_trainer.domain.training import DraftNotFoundError, SessionDraft, SessionSpan, StoredDraft
from ai_trainer.domain.venues import (
    ColoursGrading,
    Discipline,
    NumbersGrading,
    StandardGrading,
    Venue,
    VenueDetails,
)
from ai_trainer.web.draft_gym import draft_gyms
from ai_trainer.web.templating import build_templates
from tests.chat_support import (
    FROZEN_NOW,
    THREE_6A_TWO_6B,
    FixedClock,
    InMemoryChatRepository,
    InMemoryDraftRepository,
    InMemoryVenues,
    include_chat,
    pending_draft,
    sign_in_as,
)

_HTMX = {"HX-Request": "true"}
_GONE = "That gym is no longer in your list."
_MURALL = VenueDetails(
    name="Murall",
    disciplines=(Discipline.BOULDER, Discipline.LEAD),
    boulder_grading=NumbersGrading(min=1, max=9),
    route_grading=StandardGrading(scale="french"),
)
_AVATAR = VenueDetails(
    name="Avatar",
    disciplines=(Discipline.BOULDER,),
    boulder_grading=ColoursGrading(colours=("Yellow", "Green")),
)


class _App:
    def __init__(self) -> None:
        app = FastAPI()
        self.drafts = InMemoryDraftRepository()
        self.venues = InMemoryVenues()
        self.drafts.venues = self.venues
        self.chat: InMemoryChatRepository = include_chat(
            app,
            build_templates(),
            drafts=self.drafts,
            gyms=MyGyms(self.venues, FixedClock()),
        )
        self.user_id = sign_in_as(app).id
        self.client = TestClient(app)

    async def gym(self, details: VenueDetails = _MURALL) -> Venue:
        return await self.venues.add(self.user_id, details, when=FROZEN_NOW)

    async def draft(self) -> StoredDraft:
        return await pending_draft(self.drafts, self.user_id)

    def card(self, draft: StoredDraft) -> str:
        response = self.client.get(f"/drafts/{draft.id}", headers=_HTMX)
        assert response.status_code == 200
        return response.text

    def pick(self, draft: StoredDraft, gym: str | UUID, status: int = 200) -> str:
        response = self.client.post(
            f"/drafts/{draft.id}/gym", data={"gym": str(gym)}, headers=_HTMX
        )
        assert response.status_code == status
        return response.text


def _text(html: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


def _bar(html: str) -> str:
    """What the closed bar says."""
    (summary,) = re.findall(r"<summary[^>]*data-venue-bar.*?</summary>", html, re.S)
    return _text(summary)


def _options(html: str) -> list[tuple[str, bool]]:
    """The picker's rows, by the value each posts, and whether it is the current pick."""
    rows = re.findall(r"<button[^>]*data-gym-option=[^>]*>", html)
    return [
        (re.findall(r'data-gym-option="([^"]*)"', row)[0], 'aria-pressed="true"' in row)
        for row in rows
    ]


async def test_the_bar_lists_saved_gyms_and_outdoors_and_a_pick_shows_on_it() -> None:
    app = _App()
    murall, avatar = await app.gym(), await app.gym(_AVATAR)
    draft = await app.draft()

    before = app.card(draft)
    picked = app.pick(draft, murall.id)
    outside = app.pick(draft, "outdoors")

    assert _bar(before) == "No gym set Tap to choose a gym or outdoors Change Hide"
    assert _options(before) == [
        (str(avatar.id), False),
        (str(murall.id), False),
        ("outdoors", False),
    ]
    assert "Avatar Boulder: Yellow → Green" in _text(before)
    assert _bar(picked) == "Murall Boulder: 1\u20139 · Lead: French Change Hide"
    assert (str(murall.id), True) in _options(picked)
    assert _bar(outside) == "Outdoors Change Hide"
    assert _options(outside)[-1] == ("outdoors", True)
    (stored,) = app.drafts.all_of(app.user_id)
    assert (stored.athlete_venue_id, stored.draft.outdoors) == (None, True)


async def test_a_pick_shows_a_skeleton_in_the_bar_while_it_runs() -> None:
    app = _App()
    await app.gym()
    draft = await app.draft()

    html = app.client.post(f"/drafts/{draft.id}/gym", data={"gym": OUTDOORS}, headers=_HTMX).text

    bar = html[html.index("<summary") : html.index("</summary>")]
    assert "data-venue-loading" in bar
    assert bar.count("skeleton ") == 2
    assert "loading-spinner" not in bar
    # Only a pick's own request, on the bar's `details`, shows it: a sport change marks the card.
    assert "[.htmx-request_&]" not in bar
    assert bar.count("group-[.htmx-request]/venue:") == 2


async def test_a_server_error_on_a_pick_leaves_the_card() -> None:
    app = _App()
    await app.gym()

    html = app.card(await app.draft())

    options = re.findall(r"<button[^>]*data-gym-option[^>]*>", html)
    assert len(options) == 2
    assert all('hx-status:5xx="swap:none"' in option for option in options)


async def test_an_athlete_with_no_gyms_can_add_one_from_the_card() -> None:
    app = _App()

    card = app.card(await app.draft())

    assert "Tap to add a gym or pick Outdoors" in _bar(card)
    assert _options(card) == [("outdoors", False)]
    assert "add your first gym below" in _text(card)
    assert 'name="new_gym_name"' in card


async def test_a_pending_new_gym_shows_saved_on_confirm_in_the_bar() -> None:
    app = _App()
    draft = await app.draft()

    response = app.client.post(
        f"/drafts/{draft.id}/gym",
        data={"gym": "new", "new_gym_name": "Camp4"},
        headers=_HTMX,
    )

    assert response.status_code == 200
    assert _bar(response.text) == "Camp4 New gym · saved on confirm Change Hide"


async def test_logged_row_names_the_gym() -> None:
    app = _App()
    murall = await app.gym()
    draft = await app.draft()
    app.pick(draft, murall.id)

    row = app.client.post(f"/drafts/{draft.id}/confirm", headers=_HTMX)

    assert "Logged 5 climbs at Murall to Fri 2 Oct" in _text(row.text)
    assert "Logged 5 climbs at Murall to Fri 2 Oct" in _text(app.card(draft))


async def test_the_chat_page_names_the_gym_and_reads_the_list_once() -> None:
    app = _App()
    murall = await app.gym()
    conversation_id = await app.chat.conversation_of(app.user_id)
    for _ in range(2):
        log = await app.chat.add(app.user_id, conversation_id, ChatRole.USER, "3 6A", FROZEN_NOW)
        await app.chat.add(
            app.user_id,
            conversation_id,
            ChatRole.ASSISTANT,
            "Here's the session.",
            FROZEN_NOW,
            sports=("climbing",),
            template_id="climbing.extract",
            template_version=1,
        )
        draft = await app.drafts.add(
            app.user_id,
            conversation_id,
            log.id,
            "climbing",
            _session_draft(THREE_6A_TWO_6B.to_payload()),
            payload_version=1,
            created_at=FROZEN_NOW,
        )
        await app.drafts.set_gym(app.user_id, draft.id, murall.id, outdoors=False)
    app.venues.reads = 0

    page = app.client.get(f"/c/{conversation_id}")

    assert page.status_code == 200
    assert page.text.count("data-venue-bar") == 2
    assert app.venues.reads == 1


async def test_an_addition_names_the_gym_and_outdoors_drops_it() -> None:
    app = _App()
    murall = await app.gym()
    session_id = uuid4()
    app.drafts.spans[session_id] = SessionSpan(
        id=session_id,
        occurred_on=THREE_6A_TWO_6B.occurred_on,
        first_logged_at=FROZEN_NOW,
        last_logged_at=FROZEN_NOW,
    )
    draft = await app.drafts.add(
        app.user_id,
        uuid4(),
        uuid4(),
        "climbing",
        _session_draft(THREE_6A_TWO_6B.to_payload()),
        payload_version=1,
        created_at=FROZEN_NOW,
        extends_session_id=session_id,
    )

    assert re.search(r"Add to the session at \d\d:\d\d · Murall", _text(app.pick(draft, murall.id)))
    assert "Add to the session" not in app.pick(draft, "outdoors")


async def test_a_card_promises_no_join_when_its_session_took_another_gym() -> None:
    app = _App()
    murall, avatar = await app.gym(), await app.gym(_AVATAR)
    session_id = uuid4()
    span = SessionSpan(
        id=session_id,
        occurred_on=THREE_6A_TWO_6B.occurred_on,
        first_logged_at=FROZEN_NOW,
        last_logged_at=FROZEN_NOW,
    )
    app.drafts.spans[session_id] = span
    draft = await app.drafts.add(
        app.user_id,
        uuid4(),
        uuid4(),
        "climbing",
        _session_draft(THREE_6A_TWO_6B.to_payload()),
        payload_version=1,
        created_at=FROZEN_NOW,
        extends_session_id=session_id,
    )
    assert "data-adds-to-session" in app.pick(draft, avatar.id)

    # Another draft is confirmed into the session, which takes that one's gym.
    app.drafts.spans[session_id] = span.model_copy(update={"athlete_venue_id": murall.id})

    assert "data-adds-to-session" not in app.card(draft)


@pytest.mark.parametrize("gym", ["foreign", "removed", "malformed", "missing"])
async def test_refused_gym_is_422_with_the_card_unchanged(gym: str) -> None:
    app = _App()
    murall, removed = await app.gym(), await app.gym(_AVATAR)
    foreign = await app.venues.add(uuid4(), VenueDetails(name="Makak"), when=FROZEN_NOW)
    await app.venues.remove(app.user_id, removed.id)
    draft = await app.draft()
    app.pick(draft, murall.id)
    before = app.drafts.all_of(app.user_id)
    values = {"foreign": str(foreign.id), "removed": str(removed.id), "malformed": "Murall"}

    card = app.pick(draft, values.get(gym, ""), status=422)

    assert _GONE in _text(card)
    assert _bar(card).startswith("Murall ")
    assert app.drafts.all_of(app.user_id) == before


async def test_another_athletes_draft_is_404_and_a_resolved_one_409() -> None:
    app = _App()
    murall = await app.gym()
    theirs = await pending_draft(app.drafts, uuid4())
    confirmed = await pending_draft(app.drafts, app.user_id, status="confirmed")
    discarded = await pending_draft(app.drafts, app.user_id, status="discarded")

    app.pick(theirs, murall.id, status=404)
    app.pick(confirmed, murall.id, status=409)
    app.pick(discarded, "outdoors", status=409)


async def test_a_draft_of_an_unknown_sport_takes_no_gym() -> None:
    drafts = InMemoryDraftRepository()
    user_id = uuid4()
    stored = await drafts.add(
        user_id,
        uuid4(),
        uuid4(),
        "judo",
        _session_draft(THREE_6A_TWO_6B.to_payload()),
        payload_version=1,
        created_at=FROZEN_NOW,
    )
    sports = default_sport_registry()

    with pytest.raises(DraftNotFoundError):
        await set_draft_gym(user_id, stored.id, OUTDOORS, drafts=drafts, sports=sports)

    gyms = MyGyms(InMemoryVenues(), FixedClock())
    assert await draft_gyms(user_id, [stored], sports=sports, gyms=gyms) == {}


def _session_draft(payload: BaseModel) -> SessionDraft:
    return SessionDraft.model_validate(
        {
            "occurred_on": THREE_6A_TWO_6B.occurred_on,
            "date_source": "stated",
            "timezone": "Europe/Warsaw",
            "payload": payload.model_dump(mode="json"),
        }
    )


async def test_gym_and_cycling_cards_have_no_venue_bar() -> None:
    app = _App()
    murall = await app.gym()
    assert "data-venue-bar" in app.card(await app.draft())
    app.venues.reads = 0
    others: dict[str, BaseModel] = {
        "gym": GymPayload(
            activities=[Exercise(name_as_typed="squat", measure="reps", sets=[GymSet(reps=5)])]
        ),
        "cycling": CyclingPayload(activities=[Ride(moving_time_min=60)]),
    }

    for sport_id, payload in others.items():
        draft = await app.drafts.add(
            app.user_id,
            uuid4(),
            uuid4(),
            sport_id,
            _session_draft(payload),
            payload_version=1,
            created_at=FROZEN_NOW,
        )
        assert "data-venue-bar" not in app.card(draft)
        app.pick(draft, murall.id, status=404)
    assert app.venues.reads == 0
