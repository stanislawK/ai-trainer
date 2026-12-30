"""Route and template tests for copied-session draft cards (ticket #955)."""

from datetime import date
from uuid import UUID

from fastapi import FastAPI
from fastapi.testclient import TestClient

from ai_trainer.application.copied_drafts import confirm_copied_draft
from ai_trainer.domain.chat import ChatRole
from ai_trainer.domain.sports.gym.names import GYM_SPORT_ID
from ai_trainer.domain.sports.gym.payload import Exercise, GymPayload, GymSet, Load
from ai_trainer.domain.sports.registry import default_sport_registry
from ai_trainer.domain.training import SESSION_COPIED_TEMPLATE_ID, SessionDraft, StoredDraft
from ai_trainer.web.draft_form import parse_copied_form
from ai_trainer.web.templating import build_templates
from tests.chat_support import (
    FROZEN_NOW,
    THREE_6A_TWO_6B,
    FixedClock,
    InMemoryChatRepository,
    InMemoryDraftRepository,
    ScriptedConversation,
    include_chat,
    sign_in_as,
)

_HTMX = {"HX-Request": "true"}


def _client() -> tuple[TestClient, UUID, InMemoryChatRepository, InMemoryDraftRepository]:
    app = FastAPI()
    drafts = InMemoryDraftRepository()
    chat = include_chat(app, build_templates(), conversation=ScriptedConversation(), drafts=drafts)
    user = sign_in_as(app)
    return TestClient(app), user.id, chat, drafts


def _copied_gym_payload() -> GymPayload:
    return GymPayload(
        activities=[
            Exercise(
                name_as_typed="Bench Press",
                measure="load_reps",
                sets=[GymSet(reps=8, load=Load(original="70 kg", value=70, unit="kg", kg=70.0))]
                * 3,
            ),
            Exercise(
                name_as_typed="Lat Pulldown",
                measure="load_reps",
                sets=[GymSet(reps=10, load=Load(original="55 kg", value=55, unit="kg", kg=55.0))]
                * 3,
            ),
            Exercise(
                name_as_typed="Assisted Pull-up",
                measure="band_reps",
                sets=[GymSet(reps=8, band_label="red")] * 3,
            ),
            Exercise(
                name_as_typed="Dumbbell Row",
                measure="load_reps",
                implements=2,
                sets=[
                    GymSet(
                        reps=10,
                        load=Load(original="22.5 kg", value=22.5, unit="kg", kg=22.5),
                    )
                ]
                * 3,
            ),
        ]
    )


async def _add_copied_gym_draft(
    chat: InMemoryChatRepository,
    drafts: InMemoryDraftRepository,
    user_id: UUID,
    *,
    copied_from: date | None = date(2026, 9, 28),
) -> StoredDraft:
    conv_id = await chat.conversation_of(user_id)
    msg = await chat.add(user_id, conv_id, ChatRole.USER, "Same as Monday", FROZEN_NOW)
    await chat.add(
        user_id,
        conv_id,
        ChatRole.ASSISTANT,
        "Here's a draft copied from Mon 28 Sep.",
        FROZEN_NOW,
        sports=(GYM_SPORT_ID,),
        template_id=SESSION_COPIED_TEMPLATE_ID,
        template_version=1,
    )
    return await drafts.add(
        user_id,
        conv_id,
        msg.id,
        GYM_SPORT_ID,
        SessionDraft(
            occurred_on=FROZEN_NOW.date(),
            date_source="assumed_today",
            timezone="Europe/Warsaw",
            duration_min=45,
            rpe=7,
            copied_from=copied_from,
            payload=_copied_gym_payload().model_dump(mode="json"),
        ),
        payload_version=10,
        created_at=FROZEN_NOW,
        template_id=SESSION_COPIED_TEMPLATE_ID,
        template_version=1,
    )


async def test_copied_draft_renders_source_date_and_confirms_with_undo() -> None:
    client, user_id, chat, drafts = _client()
    draft = await _add_copied_gym_draft(chat, drafts, user_id)

    page = client.get("/")
    assert page.status_code == 200
    assert "data-copied-from" in page.text
    assert "Mon 28 Sep" in page.text
    assert "4 of 4 exercises" in page.text
    assert "data-copied-field" in page.text
    assert "hx-include" in page.text
    assert "(\N{MULTIPLICATION SIGN}2)" in page.text
    assert "Exclude" in page.text
    assert "Restore" in page.text

    response = client.post(f"/drafts/{draft.id}/confirm", headers=_HTMX)
    assert response.status_code == 200
    assert "data-confirmed-draft" in response.text
    assert f'hx-post="/drafts/{draft.id}/undo"' in response.text
    (stored,) = drafts.all_of(user_id)
    assert stored.status == "confirmed"


async def test_exclude_skips_exercise_on_confirm_and_restore_keeps_original() -> None:
    client, user_id, chat, drafts = _client()
    draft = await _add_copied_gym_draft(chat, drafts, user_id)

    # Confirm with index 1 excluded (Lat Pulldown) and index 0 restored (excluded=0).
    response = client.post(
        f"/drafts/{draft.id}/confirm",
        headers=_HTMX,
        data={
            "copied.0.sets": "3",
            "copied.0.reps": "8",
            "copied.0.load": "70",
            "copied.0.excluded": "0",
            "copied.1.sets": "3",
            "copied.1.reps": "10",
            "copied.1.load": "55",
            "copied.1.excluded": "1",
            "copied.2.sets": "3",
            "copied.2.reps": "8",
            "copied.2.band": "red",
            "copied.2.excluded": "0",
            "copied.3.sets": "3",
            "copied.3.reps": "10",
            "copied.3.load": "22.5",
            "copied.3.excluded": "0",
        },
    )

    assert response.status_code == 200
    (stored,) = drafts.all_of(user_id)
    saved_payload = GymPayload.model_validate(stored.draft.payload)
    assert [ex.name_as_typed for ex in saved_payload.activities] == [
        "Bench Press",
        "Assisted Pull-up",
        "Dumbbell Row",
    ]
    assert saved_payload.activities[0].sets[0].load is not None
    assert saved_payload.activities[0].sets[0].load.kg == 70.0
    assert stored.draft.copied_from == date(2026, 9, 28)


async def test_inline_edit_and_confirm_saves_adjusted_values() -> None:
    client, user_id, chat, drafts = _client()
    draft = await _add_copied_gym_draft(chat, drafts, user_id)

    response = client.post(
        f"/drafts/{draft.id}/confirm",
        headers=_HTMX,
        data={
            "copied.0.sets": "4",
            "copied.0.reps": "6",
            "copied.0.load": "72.5",
            "copied.0.excluded": "0",
            "copied.2.band": "green",
            "copied.2.excluded": "0",
        },
    )

    assert response.status_code == 200
    (stored,) = drafts.all_of(user_id)
    saved_payload = GymPayload.model_validate(stored.draft.payload)
    bench = saved_payload.activities[0]
    assert len(bench.sets) == 4
    assert all(s.reps == 6 for s in bench.sets)
    assert all(s.load is not None and s.load.kg == 72.5 for s in bench.sets)
    assert saved_payload.activities[2].sets[0].band_label == "green"


async def test_invalid_inline_input_marks_aria_invalid_preserves_edits_and_writes_nothing() -> None:
    client, user_id, chat, drafts = _client()
    draft = await _add_copied_gym_draft(chat, drafts, user_id)

    response = client.post(
        f"/drafts/{draft.id}/confirm",
        headers=_HTMX,
        data={
            "copied.0.sets": "3",
            "copied.0.reps": "8",
            "copied.0.load": "-5",
            "copied.0.excluded": "0",
            "copied.1.excluded": "1",
            "copied.2.band": "green",
            "copied.2.excluded": "0",
        },
    )

    assert response.status_code == 422
    assert 'role="alert"' in response.text
    assert 'aria-invalid="true"' in response.text
    assert 'aria-describedby="copied-' in response.text
    assert 'value="-5"' in response.text
    assert 'value="green"' in response.text
    assert "Enter a load in kg above 0." in response.text
    assert "3 of 4 exercises" in response.text
    assert drafts.confirmed_at == {}
    (stored,) = drafts.all_of(user_id)
    assert stored.status == "pending"
    saved_payload = GymPayload.model_validate(stored.draft.payload)
    assert saved_payload.activities[0].sets[0].load is not None
    assert saved_payload.activities[0].sets[0].load.kg == 70.0


async def test_confirm_copied_draft_all_excluded_returns_422_alert() -> None:
    client, user_id, chat, drafts = _client()
    draft = await _add_copied_gym_draft(chat, drafts, user_id)

    response = client.post(
        f"/drafts/{draft.id}/confirm",
        headers=_HTMX,
        data={
            "copied.0.excluded": "1",
            "copied.1.excluded": "1",
            "copied.2.excluded": "1",
            "copied.3.excluded": "1",
        },
    )

    assert response.status_code == 422
    assert "Keep at least one exercise before confirming." in response.text
    assert "0 of 4 exercises" in response.text
    assert drafts.confirmed_at == {}


async def test_confirm_copied_draft_normal_draft_unchanged() -> None:
    _, user_id, chat, drafts = _client()
    conv_id = await chat.conversation_of(user_id)
    msg = await chat.add(user_id, conv_id, ChatRole.USER, "climbed", FROZEN_NOW)
    normal = await drafts.add(
        user_id,
        conv_id,
        msg.id,
        "climbing",
        SessionDraft(
            occurred_on=THREE_6A_TWO_6B.occurred_on,
            date_source="stated",
            timezone="Europe/Warsaw",
            payload=THREE_6A_TWO_6B.to_payload().model_dump(mode="json"),
        ),
        payload_version=1,
        created_at=FROZEN_NOW,
    )

    confirmed = await confirm_copied_draft(
        user_id,
        normal.id,
        values={"copied.0.reps": "99"},
        excluded=frozenset({0}),
        drafts=drafts,
        sports=default_sport_registry(),
        clock=FixedClock(),
    )

    assert confirmed.status == "confirmed"
    assert confirmed.draft.payload == normal.draft.payload


def test_parse_copied_form_extracts_fields_and_excluded_indices() -> None:
    values, excluded = parse_copied_form(
        [
            ("copied.0.sets", "4"),
            ("copied.0.load", "72.5"),
            ("copied.1.excluded", "1"),
            ("copied.2.excluded", "0"),
            ("copied.1000.excluded", "1"),
            ("copied.0.unknown", "1"),
            ("other_field", "ignored"),
        ]
    )

    assert values == {
        "copied.0.sets": "4",
        "copied.0.load": "72.5",
        "copied.1.excluded": "1",
        "copied.2.excluded": "0",
    }
    assert excluded == frozenset({1})
