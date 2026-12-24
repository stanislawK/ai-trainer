"""A cycling log in the chat (PRD-0004 B1, F2, G4, ticket #160): it ends its stream with a
cycling draft card of stat chips, its confirm collapses to the "Logged … to <date>" row as the
other sports do, and its edit form carries the ride's distance, moving time and elevation. No
core code knows the sport: the cards are the plugin's own partials."""

import re
from datetime import date
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ai_trainer.domain.chat import ChatMessage, ChatRole
from ai_trainer.domain.conversation import Intent
from ai_trainer.domain.sports.cycling.extraction import CyclingExtraction
from ai_trainer.domain.sports.cycling.payload import CyclingPayload, Distance, Ride
from ai_trainer.domain.training import SessionDraft, StoredDraft
from ai_trainer.web.icons import render_icon
from ai_trainer.web.templating import build_templates
from tests.chat_support import (
    FROZEN_NOW,
    InMemoryChatRepository,
    InMemoryDraftRepository,
    ScriptedConversation,
    include_chat,
    sign_in_as,
)

_HTMX = {"HX-Request": "true"}
_RIDE_INTENTS = [[Intent(kind="log_session", sport="cycling")]]
_TODAY = date(2026, 10, 2)
_RODE_62 = "Rode 62 km with 800 m climbing this morning"
RODE_62_KM = CyclingExtraction.model_validate(
    {
        "occurred_on": _TODAY,
        "date_source": "relative",
        "activities": [
            {
                "distance": {"original": "62 km", "value": 62, "unit": "km"},
                "elevation": {"original": "800 m", "value": 800, "unit": "m"},
            }
        ],
    }
)
TWO_HOURS_EASY = CyclingExtraction.model_validate(
    {
        "occurred_on": _TODAY,
        "date_source": "assumed_today",
        "activities": [{"moving_time_min": 120}],
    }
)
FORTY_MILES = CyclingExtraction.model_validate(
    {
        "occurred_on": _TODAY,
        "date_source": "assumed_today",
        "activities": [
            {
                "distance": {"original": "40 miles", "value": 40, "unit": "mi"},
                "moving_time_min": 105,
                "elevation": {"original": "2000 ft", "value": 2000, "unit": "ft"},
                "zones": [{"zone": 2}],
            }
        ],
    }
)
TWO_RIDES = CyclingExtraction.model_validate(
    {
        "occurred_on": _TODAY,
        "date_source": "assumed_today",
        "activities": [{"moving_time_min": 25}, {"moving_time_min": 45}],
    }
)


def _client(
    extraction: CyclingExtraction = RODE_62_KM,
) -> tuple[TestClient, UUID, InMemoryChatRepository, InMemoryDraftRepository]:
    app = FastAPI()
    drafts = InMemoryDraftRepository()
    conversation = ScriptedConversation(intents=_RIDE_INTENTS, extractions=[extraction])
    chat = include_chat(app, build_templates(), conversation=conversation, drafts=drafts)
    user = sign_in_as(app)
    return TestClient(app), user.id, chat, drafts


async def _logged(chat: InMemoryChatRepository, user_id: UUID, text: str) -> ChatMessage:
    return await chat.add(
        user_id, await chat.conversation_of(user_id), ChatRole.USER, text, FROZEN_NOW
    )


async def _draft(
    chat: InMemoryChatRepository,
    drafts: InMemoryDraftRepository,
    user_id: UUID,
    extraction: CyclingExtraction,
) -> StoredDraft:
    """The athlete's ride log, its extraction reply, and the pending cycling draft under it."""
    conversation_id = await chat.conversation_of(user_id)
    log = await chat.add(user_id, conversation_id, ChatRole.USER, "my ride", FROZEN_NOW)
    await chat.add(
        user_id,
        conversation_id,
        ChatRole.ASSISTANT,
        "Here's the session.",
        FROZEN_NOW,
        sports=("cycling",),
        template_id="cycling.extract",
        template_version=1,
    )
    return await drafts.add(
        user_id,
        conversation_id,
        log.id,
        "cycling",
        SessionDraft(
            occurred_on=extraction.occurred_on,
            date_source=extraction.date_source,
            timezone="Europe/Warsaw",
            payload=extraction.to_payload().model_dump(mode="json"),
        ),
        payload_version=1,
        created_at=FROZEN_NOW,
    )


def _final(body: str) -> str:
    events = [block for block in body.replace("\r\n", "\n").split("\n\n") if block.strip()]
    return "\n".join(
        line.removeprefix("data: ") for line in events[-1].split("\n") if line.startswith("data:")
    )


def _card(html: str) -> str:
    card: str
    (card,) = re.findall(r'<article[^>]*aria-label="Draft session".*?</article>', html, re.S)
    return card


def _rides(card: str) -> list[str]:
    return re.findall(r"<li.*?</li>", card, re.S)


def _text(html: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


async def test_62_km_with_800_m_this_morning_ends_with_a_cycling_card_dated_today() -> None:
    client, user_id, chat, drafts = _client()
    asked = await _logged(chat, user_id, _RODE_62)

    card = _card(_final(client.get(f"/messages/{asked.id}/reply").text))

    assert "Cycling · draft" in card
    assert str(render_icon("bike", "size-4")) in card
    assert 'data-date-source="relative"' in card
    assert "Fri 2 Oct" in card
    assert "Assumed" not in card
    (ride,) = _rides(card)
    assert "62 km Distance" in _text(ride)
    assert "800 m Climbing" in _text(ride)
    (stored,) = drafts.all_of(user_id)
    assert (stored.sport_id, stored.payload_version) == ("cycling", 2)


async def test_two_hours_easy_shows_two_hours_of_moving_time() -> None:
    client, user_id, chat, _ = _client(TWO_HOURS_EASY)
    asked = await _logged(chat, user_id, "2 hours easy")

    (ride,) = _rides(_card(_final(client.get(f"/messages/{asked.id}/reply").text)))

    assert "2 h Moving" in _text(ride)
    assert "— Distance" in _text(ride)
    assert "— Climbing" in _text(ride)


async def test_a_ride_in_miles_shows_km_and_what_was_typed() -> None:
    client, user_id, chat, _ = _client(FORTY_MILES)
    asked = await _logged(chat, user_id, "40 miles, 2000 ft, 1:45 in Z2")

    (ride,) = _rides(_card(_final(client.get(f"/messages/{asked.id}/reply").text)))

    text = _text(ride)
    assert "64.4 km Distance" in text
    assert "1 h 45 min Moving" in text
    assert "610 m Climbing" in text
    assert "Typed: 40 miles · 2000 ft" in text
    assert "Z2" in text


async def test_several_rides_are_one_row_each() -> None:
    client, user_id, chat, _ = _client(TWO_RIDES)
    asked = await _logged(chat, user_id, "commute 25 min there and 45 back")

    rides = _rides(_card(_final(client.get(f"/messages/{asked.id}/reply").text)))

    assert ["25 min Moving" in _text(ride) for ride in rides] == [True, False]
    assert "45 min Moving" in _text(rides[1])


@pytest.mark.parametrize(
    ("extraction", "summary"),
    [
        (RODE_62_KM, "62 km ride"),
        (FORTY_MILES, "64.4 km ride"),
        (TWO_HOURS_EASY, "2 h ride"),
        (TWO_RIDES, "2 rides"),
        (
            CyclingExtraction.model_validate(
                {"occurred_on": _TODAY, "date_source": "assumed_today", "activities": [{}]}
            ),
            "ride",
        ),
    ],
)
async def test_confirm_saves_the_ride_and_collapses_to_its_logged_row(
    extraction: CyclingExtraction, summary: str
) -> None:
    client, user_id, chat, drafts = _client()
    draft = await _draft(chat, drafts, user_id, extraction)

    response = client.post(f"/drafts/{draft.id}/confirm", headers=_HTMX)

    assert response.status_code == 200
    assert f"Logged {summary} to Fri 2 Oct" in _text(response.text)
    (stored,) = drafts.all_of(user_id)
    assert (stored.status, drafts.confirmed_at) == ("confirmed", {draft.id: FROZEN_NOW})


async def test_a_confirmed_ride_stays_logged_on_a_reload_and_its_undo_removes_it() -> None:
    client, user_id, chat, drafts = _client()
    draft = await _draft(chat, drafts, user_id, FORTY_MILES)
    client.post(f"/drafts/{draft.id}/confirm", headers=_HTMX)
    (stored,) = drafts.all_of(user_id)

    reloaded = _text(client.get("/").text)
    undone = client.post(f"/drafts/{stored.id}/undo", headers=_HTMX)

    assert "Logged 64.4 km ride to Fri 2 Oct" in reloaded
    assert "Cycling · draft" not in reloaded
    assert undone.status_code == 200
    assert "Removed" in _text(client.get("/").text)
    assert drafts.removed_sessions == [stored.session_id]


async def test_the_edit_form_carries_each_rides_km_minutes_and_metres() -> None:
    client, user_id, chat, drafts = _client()
    draft = await _draft(chat, drafts, user_id, FORTY_MILES)

    form = client.get(f"/drafts/{draft.id}/edit", headers=_HTMX).text

    for name, value in (
        ("activities.0.distance", "64.37"),
        ("activities.0.moving_time_min", "105"),
        ("activities.0.elevation", "610"),
    ):
        assert re.search(rf'<input[^>]*name="{re.escape(name)}"[^>]*value="{value}"', form), name


async def test_saving_an_untouched_edit_form_keeps_the_miles_as_typed() -> None:
    client, user_id, chat, drafts = _client()
    draft = await _draft(chat, drafts, user_id, FORTY_MILES)

    response = client.post(
        f"/drafts/{draft.id}/edit",
        headers=_HTMX,
        data={
            "occurred_on": "2026-10-02",
            "duration_min": "",
            "rpe": "",
            "feeling": "",
            "activities.0.distance": "64.37",
            "activities.0.moving_time_min": "110",
            "activities.0.elevation": "610",
        },
    )

    assert response.status_code == 200
    (stored,) = drafts.all_of(user_id)
    assert stored.draft.payload == {
        **FORTY_MILES.to_payload().model_dump(mode="json"),
        "activities": [
            {
                **FORTY_MILES.to_payload().activities[0].model_dump(mode="json"),
                "moving_time_min": 110,
            }
        ],
    }
    assert "1 h 50 min Moving" in _text(_card(response.text))


async def test_a_rejected_distance_comes_back_marked_and_writes_nothing() -> None:
    client, user_id, chat, drafts = _client()
    draft = await _draft(chat, drafts, user_id, FORTY_MILES)

    response = client.post(
        f"/drafts/{draft.id}/edit",
        headers=_HTMX,
        data={"occurred_on": "2026-10-02", "activities.0.distance": "far"},
    )

    assert response.status_code == 422
    assert re.search(
        r'<input[^>]*name="activities\.0\.distance"[^>]*value="far"[^>]*aria-invalid="true"',
        response.text,
    )
    (stored,) = drafts.all_of(user_id)
    assert stored.draft == draft.draft


_IMPORTED = Ride(
    distance=Distance(original="62 km", value=62, unit="km", km=62),
    moving_time_min=90,
    avg_watts=215,
    weighted_watts=232,
    avg_hr=152,
    training_load=118.5,
    external_provider="intervals_icu",
    external_activity_id="i1",
)
_POWER_ONLY = Ride(moving_time_min=90, avg_watts=185)

# Captured from the templates before ticket #854, for the manual `RODE_62_KM` draft.
_MANUAL_RIDE = """<li class="flex flex-col gap-1">
    <div class="grid grid-cols-3 gap-2">
      <div class="flex flex-col"><span class="text-[16px] font-medium tabular-nums">62 km</span><span class="text-[12px] text-base-content/70">Distance</span></div>
      <div class="flex flex-col"><span class="text-[16px] font-medium tabular-nums">—</span><span class="text-[12px] text-base-content/70">Moving</span></div>
      <div class="flex flex-col"><span class="text-[16px] font-medium tabular-nums">800 m</span><span class="text-[12px] text-base-content/70">Climbing</span></div>
    </div>
  </li>"""  # noqa: E501
_MANUAL_ROW = """<div class="mat-content rounded-box px-4 py-3 flex flex-col gap-3" role="status" data-confirmed-draft="DRAFT_ID"><div class="flex flex-col gap-1"><div class="flex items-center gap-3"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" class="size-5 text-success" aria-hidden="true"><circle cx="12" cy="12" r="10" />
  <path d="m16 9-5.5 5.5L8 12" /></svg><span class="flex-1 text-[15px]">Logged 62 km ride to Fri 2 Oct</span><button type="button" class="lg lg-ghost lg-sm" hx-post="/drafts/DRAFT_ID/undo" hx-confirm="Remove this session? This can't be undone." hx-target="closest [data-confirmed-draft]" hx-swap="outerHTML" hx-disable="this" hx-status:4xx="swap:none"><span class="absolute -inset-x-px -inset-y-1" aria-hidden="true"></span>Undo</button></div></div></div>"""  # noqa: E501


async def _ride_draft(
    chat: InMemoryChatRepository,
    drafts: InMemoryDraftRepository,
    user_id: UUID,
    *rides: Ride,
) -> StoredDraft:
    """A pending cycling draft holding `rides` as they are, as an import leaves them."""
    conversation_id = await chat.conversation_of(user_id)
    log = await chat.add(user_id, conversation_id, ChatRole.USER, "my ride", FROZEN_NOW)
    await chat.add(
        user_id,
        conversation_id,
        ChatRole.ASSISTANT,
        "Here's the session.",
        FROZEN_NOW,
        sports=("cycling",),
        template_id="cycling.extract",
        template_version=1,
    )
    return await drafts.add(
        user_id,
        conversation_id,
        log.id,
        "cycling",
        SessionDraft(
            occurred_on=_TODAY,
            date_source="relative",
            timezone="Europe/Warsaw",
            payload=CyclingPayload(activities=list(rides)).model_dump(mode="json"),
        ),
        payload_version=2,
        created_at=FROZEN_NOW,
    )


def _draft_text(client: TestClient, draft: StoredDraft) -> str:
    return _text(_card(client.get(f"/drafts/{draft.id}", headers=_HTMX).text))


async def test_an_imported_ride_shows_its_power_heart_rate_load_and_source() -> None:
    client, user_id, chat, drafts = _client()
    draft = await _ride_draft(chat, drafts, user_id, _IMPORTED)

    text = _draft_text(client, draft)

    assert "62 km Distance 1 h 30 min Moving" in text
    assert "215 W Avg power 232 W Weighted 152 bpm Avg HR 118.5 Load" in text
    assert "Imported from Intervals.icu" in text


async def test_a_confirmed_imported_ride_shows_its_power_and_metrics() -> None:
    client, user_id, chat, drafts = _client()
    draft = await _ride_draft(chat, drafts, user_id, _IMPORTED)

    row = _text(client.post(f"/drafts/{draft.id}/confirm", headers=_HTMX).text)

    assert "Logged 62 km ride at 215 W to Fri 2 Oct" in row
    assert "232 W weighted · 152 bpm · load 118.5 · Imported from Intervals.icu" in row


async def test_several_confirmed_imported_rides_each_list_their_metrics() -> None:
    client, user_id, chat, drafts = _client()
    manual = Ride(moving_time_min=25)
    draft = await _ride_draft(
        chat, drafts, user_id, _IMPORTED, manual, _POWER_ONLY, Ride(avg_watts=0)
    )

    row = _text(client.post(f"/drafts/{draft.id}/confirm", headers=_HTMX).text)

    assert "Logged 4 rides to Fri 2 Oct" in row
    assert (
        "Ride 1: 215 W · 232 W weighted · 152 bpm · load 118.5 · Imported from Intervals.icu" in row
    )
    assert "Ride 2" not in row
    assert "Ride 3: 185 W" in row
    assert "Ride 4: 0 W" in row


async def test_a_manual_ride_renders_exactly_as_before() -> None:
    client, user_id, chat, drafts = _client()
    draft = await _draft(chat, drafts, user_id, RODE_62_KM)

    card = _card(client.get(f"/drafts/{draft.id}", headers=_HTMX).text)
    row = client.post(f"/drafts/{draft.id}/confirm", headers=_HTMX).text

    assert _rides(card) == [_MANUAL_RIDE]
    assert row.replace(str(draft.id), "DRAFT_ID") == _MANUAL_ROW


async def test_a_ride_with_only_time_and_power_shows_just_those() -> None:
    client, user_id, chat, drafts = _client()
    draft = await _ride_draft(chat, drafts, user_id, _POWER_ONLY)

    card = _draft_text(client, draft)
    response = client.post(f"/drafts/{draft.id}/confirm", headers=_HTMX)
    row = _text(response.text)

    assert "185 W Avg power" in card
    for absent in ("Weighted", "Avg HR", "Load", "Imported", "None"):
        assert absent not in card
    assert "Logged 1 h 30 min ride at 185 W to Fri 2 Oct" in row
    for absent in ("weighted", "bpm", "load", "Imported", "None", "·"):
        assert absent not in row


async def test_editing_an_imported_ride_keeps_its_metrics_on_the_card() -> None:
    client, user_id, chat, drafts = _client()
    draft = await _ride_draft(chat, drafts, user_id, _IMPORTED)

    response = client.post(
        f"/drafts/{draft.id}/edit",
        headers=_HTMX,
        data={
            "occurred_on": "2026-10-02",
            "duration_min": "",
            "rpe": "",
            "feeling": "",
            "activities.0.distance": "62",
            "activities.0.moving_time_min": "100",
            "activities.0.elevation": "",
        },
    )

    assert response.status_code == 200
    text = _text(_card(response.text))
    assert "1 h 40 min Moving" in text
    assert "215 W Avg power 232 W Weighted 152 bpm Avg HR 118.5 Load" in text
    assert "Imported from Intervals.icu" in text


async def test_an_imported_ride_can_be_discarded_and_undone() -> None:
    client, user_id, chat, drafts = _client()
    discarded = await _ride_draft(chat, drafts, user_id, _IMPORTED)
    logged = await _ride_draft(chat, drafts, user_id, _IMPORTED)

    discard = _text(client.post(f"/drafts/{discarded.id}/discard", headers=_HTMX).text)
    confirm = _text(client.post(f"/drafts/{logged.id}/confirm", headers=_HTMX).text)
    undo = _text(client.post(f"/drafts/{logged.id}/undo", headers=_HTMX).text)

    assert discard == "Draft discarded"
    assert "Imported from Intervals.icu" in confirm
    assert undo == "Removed"
