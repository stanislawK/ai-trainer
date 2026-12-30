"""The gym question on a climbing draft's card (PRD 0015 B29, F9, ADR-0015, #981, the mock's
`state-choice-card`): its rows, what each answer does, and what is refused."""

import re
from datetime import date
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ai_trainer.application.reply.store_draft import store_draft
from ai_trainer.application.venue_settling import ClimbingVenueSettler
from ai_trainer.application.venues import MyGyms
from ai_trainer.domain.chat import ChatRole
from ai_trainer.domain.clarification import StoredClarification
from ai_trainer.domain.sports.climbing.normalize import normalize_grade
from ai_trainer.domain.sports.climbing.payload import (
    CLIMBING_SPORT_ID,
    ClimbingActivity,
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
)
from ai_trainer.web.templating import build_templates
from tests.chat_support import (
    CLIMBING_EXTRACT_TEMPLATE,
    FROZEN_NOW,
    FixedClock,
    InMemoryChatRepository,
    InMemoryClarificationRepository,
    InMemoryDraftRepository,
    InMemoryVenues,
    include_chat,
    reply_services,
    sign_in_as,
)

_HTMX = {"HX-Request": "true"}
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
    """The chat routes over the same stores the draft is made in."""

    def __init__(self) -> None:
        app = FastAPI()
        self.drafts = InMemoryDraftRepository()
        self.questions = InMemoryClarificationRepository()
        self.venues = InMemoryVenues()
        self.drafts.venues = self.venues
        self.chat = InMemoryChatRepository()
        gyms = MyGyms(self.venues, FixedClock())
        settlers = {CLIMBING_SPORT_ID: ClimbingVenueSettler(gyms)}
        include_chat(
            app,
            build_templates(),
            self.chat,
            drafts=self.drafts,
            clarifications=self.questions,
            gyms=gyms,
            venue_settlers=settlers,
        )
        self.services = reply_services(
            self.chat,
            drafts=self.drafts,
            clarifications=self.questions,
            gyms=gyms,
            venue_settlers=settlers,
        )
        self.user_id = sign_in_as(app).id
        self.client = TestClient(app)

    @classmethod
    async def asking(cls, *more: VenueDetails) -> tuple[_App, StoredDraft, StoredClarification]:
        """An athlete with two gyms, and any `more`, whose "one 6 boulder" asks which one it was
        at."""
        app = cls()
        for gym in (_MURALL, _AVATAR, *more):
            await app.venues.add(app.user_id, gym, when=FROZEN_NOW)
        draft, question = await app.log(app.user_id)
        assert question is not None, "the card asks no gym question"
        return app, draft, question

    async def log(self, user_id: UUID) -> tuple[StoredDraft, StoredClarification | None]:
        message = await self.chat.add(
            user_id, await self.chat.start(user_id), ChatRole.USER, "one 6 boulder", FROZEN_NOW
        )
        payload = ClimbingPayload(
            activities=[
                ClimbingActivity(kind="boulder", count=1, grade=normalize_grade("6", "boulder"))
            ]
        )
        return await store_draft(
            user_id,
            message,
            sport_id=CLIMBING_SPORT_ID,
            draft=SessionDraft(
                occurred_on=date(2026, 10, 2),
                date_source="assumed_today",
                timezone="Europe/Warsaw",
                payload=payload.model_dump(mode="json"),
            ),
            payload_version=1,
            template=CLIMBING_EXTRACT_TEMPLATE,
            services=self.services,
        )

    def gym(self, name: str) -> Venue:
        return next(gym for gym in self.venues.own(self.user_id) if gym.name == name)

    def card(self, draft: StoredDraft) -> str:
        response = self.client.get(f"/drafts/{draft.id}", headers=_HTMX)
        assert response.status_code == 200
        return response.text

    def post(self, path: str, status: int = 200, data: dict[str, str] | None = None) -> str:
        response = self.client.post(path, data=data or {}, headers=_HTMX)
        assert response.status_code == status
        return response.text

    def answer(self, question: StoredClarification, option: str, status: int = 200) -> str:
        return self.post(f"/clarifications/{question.id}/answer", status, {"option_ids": option})

    def stored(self) -> StoredDraft:
        [draft] = self.drafts.all_of(self.user_id)
        return draft

    def asked(self) -> StoredClarification:
        """The one gym question this draft ever asked."""
        [question] = self.questions.all_of(self.user_id)
        return question


def _text(html: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


def _question(html: str) -> str:
    """The question's block on the card."""
    (block,) = re.findall(r'<div [^>]*data-choice-card=.*?(?=<div class="flex gap-2">)', html, re.S)
    return str(block)


def _details(html: str) -> list[bool]:
    """Whether the venue picker, then its new gym field, is open."""
    return [
        " open" in tag
        for tag in re.findall(r'<details class="group/(?:venue|new-gym)"[^>]*>', html)
    ]


# AC 6 (#981): the markup of the mock's `state-choice-card`
async def test_the_card_shows_each_gym_with_its_grading_hint_and_the_two_other_options() -> None:
    app, draft, question = await _App.asking()

    html = app.card(draft)

    block = _question(html)
    assert _text(block) == (
        "Which gym was this session at? "
        "Murall Boulder: 1\u20139 · Lead: French "
        "Avatar Boulder: Yellow → Green "
        "Outdoors Crag or boulders outside "
        "Another gym Enter a gym name "
        "Let me type instead"
    )
    rows = re.findall(r"<button[^>]*data-choice-option=[^>]*>", block)
    assert [re.findall(r'data-choice-option="([^"]*)"', row)[0] for row in rows] == [
        str(app.gym("Murall").id),
        str(app.gym("Avatar").id),
        "outdoors",
        "another",
    ]
    for row in rows:
        assert 'class="lg lg-clear lg-row justify-between"' in row
        assert f'hx-post="/clarifications/{question.id}/answer"' in row
        assert 'hx-status:422="swap:outerHTML"' in row
    # `lg-row` starts its content on the left, so each arrow is pushed to the right edge.
    assert len(re.findall(r'<svg[^>]*class="[^"]*ml-auto', block)) == len(rows)
    [escape] = re.findall(r"<button[^>]*lg-ghost[^>]*>", block)
    assert f'hx-post="/clarifications/{question.id}/abandon"' in escape
    # It sits under the venue bar, which stays usable, and holds the Confirm back.
    assert html.index("data-venue-bar") < html.index("data-choice-card")
    assert re.search(r"<button[^>]*/confirm\"[^>]* disabled>", html)


# AC 4 (#981)
async def test_another_gym_opens_the_new_gym_field_and_is_not_asked_again() -> None:
    app, draft, question = await _App.asking()

    html = app.answer(question, "another")

    assert _details(html) == [True, True]
    assert 'aria-invalid="true"' not in html
    # `chat.js` puts the cursor in the field, not in the composer.
    assert re.search(r'<input[^>]*name="new_gym_name"[^>]*data-focus-on-swap', html)
    assert "data-choice-card" not in html
    assert app.stored().athlete_venue_id is None
    assert (app.asked().status, app.asked().answer_option_ids) == ("answered", ("another",))
    # A later look at the card neither asks again nor opens the field.
    later = app.card(draft)
    assert "data-choice-card" not in later
    assert _details(later) == [False, False]
    assert "data-focus-on-swap" not in later


# AC 4 (#981)
async def test_outdoors_leaves_the_gym_empty_and_is_not_asked_again() -> None:
    app, draft, question = await _App.asking()

    html = app.answer(question, "outdoors")

    assert (app.stored().athlete_venue_id, app.stored().draft.outdoors) == (None, True)
    assert (app.asked().status, app.asked().answer_option_ids) == ("answered", ("outdoors",))
    assert "data-choice-card" not in html
    assert "data-choice-card" not in app.card(draft)
    app.post(f"/drafts/{draft.id}/confirm")


# AC 5 (#981)
@pytest.mark.parametrize("option", ["another-users-gym", "Murall", ""], ids=["id", "name", "blank"])
async def test_an_unoffered_gym_is_a_422_and_changes_nothing(option: str) -> None:
    app, _, question = await _App.asking()
    if option == "another-users-gym":
        option = str((await app.venues.add(uuid4(), _MURALL, when=FROZEN_NOW)).id)
    before = app.stored()

    app.answer(question, option, 422)

    assert app.stored() == before
    assert app.asked().status == "open"


async def test_typing_instead_closes_the_question_with_no_gym() -> None:
    app, draft, question = await _App.asking()

    html = app.post(f"/clarifications/{question.id}/abandon")

    assert "data-choice-card" not in html
    assert _details(html) == [False, False]
    assert (app.stored().athlete_venue_id, app.stored().draft.outdoors) == (None, False)
    assert (app.asked().status, app.asked().answer_option_ids) == ("abandoned", ())
    app.post(f"/clarifications/{question.id}/abandon", 409)
    app.post(f"/drafts/{draft.id}/confirm")


async def test_a_gym_deleted_before_the_tap_is_a_422_that_keeps_asking() -> None:
    app, draft, question = await _App.asking()
    murall = app.gym("Murall")
    await app.venues.remove(app.user_id, murall.id)

    html = app.answer(question, str(murall.id), 422)

    assert "That gym is no longer in your list." in html
    assert 'data-choice-option="another"' in html
    # The deleted gym is no row any more; the other one still is.
    assert f'data-choice-option="{murall.id}"' not in html
    assert f'data-choice-option="{app.gym("Avatar").id}"' in html
    assert app.asked().status == "open"
    assert app.stored().athlete_venue_id is None
    app.post(f"/drafts/{draft.id}/confirm", 409)


async def test_a_pick_on_the_venue_bar_drops_the_question_from_the_card() -> None:
    app, draft, question = await _App.asking()

    html = app.post(f"/drafts/{draft.id}/gym", data={"gym": str(app.gym("Avatar").id)})

    assert "data-choice-card" not in html
    assert app.asked().status == "abandoned"
    app.answer(question, "outdoors", 409)


async def test_an_edit_keeps_the_question_while_its_gyms_still_fit() -> None:
    app, draft, question = await _App.asking()
    # Another draft's question in the chat is left alone.
    await app.questions.add(
        app.user_id,
        draft.conversation_id,
        draft.message_id,
        question.purpose,
        question.clarification,
        created_at=FROZEN_NOW,
        draft_id=uuid4(),
    )
    app.questions.rows.reverse()

    html = app.post(f"/drafts/{draft.id}/edit", data=_edit("5"))

    assert "data-choice-card" in html
    assert [q.status for q in app.questions.all_of(app.user_id)] == ["open", "open"]


@pytest.mark.parametrize(
    ("grade", "removed"),
    [("6B", None), ("12", None), ("5", "Avatar")],
    ids=["a-font-grade", "no-gym-reads-it", "one-gym-left"],
)
async def test_an_edit_after_which_the_gyms_no_longer_fit_drops_the_question(
    grade: str, removed: str | None
) -> None:
    app, draft, _ = await _App.asking()
    if removed is not None:
        await app.venues.remove(app.user_id, app.gym(removed).id)

    html = app.post(f"/drafts/{draft.id}/edit", data=_edit(grade))

    assert "data-choice-card" not in html
    assert (app.asked().status, app.asked().answer_option_ids) == ("abandoned", None)
    # An edit fills no gym in.
    assert app.stored().athlete_venue_id is None


async def test_an_unrelated_edit_after_a_gym_was_deleted_keeps_asking_between_the_others() -> None:
    app, draft, _ = await _App.asking(_AVATAR.model_copy(update={"name": "Bloc"}))
    await app.venues.remove(app.user_id, app.gym("Bloc").id)

    html = app.post(f"/drafts/{draft.id}/edit", data=_edit("6"))

    assert _question(html).count("data-choice-option") == 4
    assert app.asked().status == "open"


async def test_another_users_gym_question_is_not_found() -> None:
    app, _, _ = await _App.asking()
    eve = uuid4()
    for gym in (_MURALL, _AVATAR):
        await app.venues.add(eve, gym, when=FROZEN_NOW)
    _, theirs = await app.log(eve)
    assert theirs is not None

    app.answer(theirs, "outdoors", 404)
    app.post(f"/clarifications/{theirs.id}/abandon", 404)

    [stored] = app.questions.all_of(eve)
    assert stored.status == "open"


async def test_a_gym_question_with_no_draft_is_not_found() -> None:
    app, draft, question = await _App.asking()
    orphan = await app.questions.add(
        app.user_id,
        draft.conversation_id,
        draft.message_id,
        question.purpose,
        question.clarification,
        created_at=FROZEN_NOW,
    )

    app.answer(orphan, "outdoors", 404)


def _edit(grade: str) -> dict[str, str]:
    return {
        "occurred_on": "2026-10-02",
        "activities.0.count": "1",
        "activities.0.grade": grade,
    }
