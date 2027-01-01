"""Optional starter-plan card after onboarding (PRD 0019 F29, ADR-0043, ticket #1086):
shown once in the first empty chat after confirmed onboarding, dismissible across reloads via
localStorage, hidden once a plan exists or a conversation starts, and driving the inline
PlanCreation HTMX flow without re-asking confirmed onboarding facts."""

import re
from collections.abc import Callable
from datetime import timedelta
from decimal import Decimal
from uuid import UUID, uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.application.csrf import generate_csrf_token
from ai_trainer.application.reply import ReplyServices
from ai_trainer.domain.goals import Goal
from ai_trainer.domain.sport_profile import SportProfile
from ai_trainer.domain.sports.registry import default_sport_registry
from ai_trainer.domain.users import User
from ai_trainer.web.auth import SESSION_COOKIE_NAME
from ai_trainer.web.chat import build_chat_router
from ai_trainer.web.csrf import CSRF_HEADER_NAME, CsrfMiddleware
from ai_trainer.web.templating import build_templates
from tests.chat_support import (
    MERGE_WINDOW,
    InMemoryChatRepository,
    InMemoryClarificationRepository,
    InMemoryConversationRepository,
    InMemoryDraftRepository,
    InMemoryTrainingSessions,
    ScriptedConversation,
    ScriptedFastRouter,
    ScriptedQuestionSport,
    ScriptedSafetyScreen,
    sign_in_as,
)
from tests.plan_creation_support import COMPLETE, NOW, World, refusal

type Factory = Callable[[], AsyncSession]

_CSRF_SECRET = b"test-secret-for-starter-plan-csrf"
_GOAL = Goal(text="Squat my bodyweight", sport_id="gym")


def _build_client(
    world: World,
    *,
    user: User | None = None,
    conversations: InMemoryConversationRepository | None = None,
    with_csrf: bool = False,
) -> tuple[TestClient, dict[str, str]]:
    active_user = user or world.user
    conv_repo = conversations or InMemoryConversationRepository(clock=world.clock)
    chat_repo = InMemoryChatRepository()
    sports = default_sport_registry()
    replies = ReplyServices(
        chat=chat_repo,
        conversations=conv_repo,
        drafts=InMemoryDraftRepository(),
        clarifications=InMemoryClarificationRepository(),
        sessions=InMemoryTrainingSessions(),
        sports=sports,
        profile=world.profiles,
        conversation=ScriptedConversation(),
        fast_router=ScriptedFastRouter(),
        safety_screen=ScriptedSafetyScreen(),
        question_sport=ScriptedQuestionSport(),
        clock=world.clock,
        history_turns=10,
        merge_window=MERGE_WINDOW,
        max_clarification_options=5,
        recent_sessions=10,
    )
    templates = build_templates()
    app = FastAPI()
    if with_csrf:
        app.add_middleware(CsrfMiddleware, secret_key=_CSRF_SECRET, templates=templates)
    app.include_router(
        build_chat_router(
            templates,
            chat=chat_repo,
            replies=replies,
            sports=sports,
            retention_days=14,
            plans=world.plans,
            plan_creation=world.flow,
        )
    )
    sign_in_as(app, active_user)
    client = TestClient(app)
    headers: dict[str, str] = {"HX-Request": "true"}
    if with_csrf:
        session_id = uuid4()
        client.cookies.set(SESSION_COOKIE_NAME, str(session_id))
        headers[CSRF_HEADER_NAME] = generate_csrf_token(session_id, _CSRF_SECRET)
    return client, headers


def _onboarded(user: User) -> User:
    return user.model_copy(update={"onboarded_at": NOW})


def _extract_input(html: str, name: str) -> str:
    match = re.search(rf'name="{re.escape(name)}"\s+value="([^"]*)"', html)
    assert match is not None, f"missing input {name!r} in:\n{html}"
    return (
        match.group(1)
        .replace("&quot;", '"')
        .replace("&#34;", '"')
        .replace("&amp;", "&")
        .replace("&#39;", "'")
    )


def _extract_draft_id(html: str, action: str) -> str:
    match = re.search(rf"/chat/starter-plan/([0-9a-f-]{{36}})/{action}", html)
    assert match is not None, f"missing {action} URL in:\n{html}"
    return match.group(1)


# AC 1: Empty start still reaches chat in 2 actions with the composer immediately usable.
async def test_empty_start_reaches_chat_in_two_actions_with_usable_composer_and_starter_card(
    db_session_factory: Factory,
) -> None:
    world = await World.create(db_session_factory)
    await world.has(SportProfile(), sport_id="gym")
    client, _ = _build_client(world, user=_onboarded(world.user))

    response = client.get("/")

    assert response.status_code == 200
    html = response.text
    assert "data-chat-input" in html
    assert 'hx-post="/messages"' in html
    assert "data-plan-starter-card" in html
    assert "Preview my plan" in html
    assert "Maybe later" in html
    assert "/static/js/plan_starter.js" in html


async def test_starter_card_not_shown_before_onboarding_completes(
    db_session_factory: Factory,
) -> None:
    world = await World.create(db_session_factory)
    await world.has(SportProfile(), sport_id="gym")
    client, _ = _build_client(world, user=world.user.model_copy(update={"onboarded_at": None}))

    response = client.get("/")

    assert response.status_code == 200
    assert "data-plan-starter-card" not in response.text


# AC 2: Dismissing the card hides it permanently across reloads; creating a plan hides it too.
async def test_starter_card_renders_dismiss_controls_and_user_key(
    db_session_factory: Factory,
) -> None:
    world = await World.create(db_session_factory)
    await world.has(SportProfile(), sport_id="gym")
    user = _onboarded(world.user)
    client, _ = _build_client(world, user=user)

    response = client.get("/")

    assert response.status_code == 200
    html = response.text
    assert f'data-plan-starter-user="{user.id}"' in html
    assert html.count("data-plan-starter-dismiss") >= 2
    assert 'aria-label="Dismiss starter plan card"' in html
    assert "Maybe later" in html


async def test_starter_card_hidden_when_athlete_has_active_plan_or_after_confirm(
    db_session_factory: Factory,
) -> None:
    world = await World.create(db_session_factory)
    await world.has(COMPLETE, _GOAL, limits="none", sport_id="gym")
    user = _onboarded(world.user)
    client, headers = _build_client(world, user=user, with_csrf=True)

    # Before confirm, starter card is visible.
    assert "data-plan-starter-card" in client.get("/").text

    # Start -> straight to preview (complete profile), then confirm.
    preview_resp = client.post(
        "/chat/starter-plan/start", data={"sport_id": "gym"}, headers=headers
    )
    assert preview_resp.status_code == 200
    draft_id = _extract_draft_id(preview_resp.text, "confirm")
    accepted = re.findall(r'name="accepted"\s+value="([^"]+)"', preview_resp.text)
    assert accepted

    confirm_resp = client.post(
        f"/chat/starter-plan/{draft_id}/confirm",
        data={"accepted": accepted},
        headers=headers,
    )
    assert confirm_resp.status_code == 200
    assert 'href="/plans"' in confirm_resp.text

    # After confirm, active plan exists -> starter card is hidden on reload.
    assert "data-plan-starter-card" not in client.get("/").text


# AC 3: Tapping [Preview my plan] reuses confirmed onboarding facts without re-asking them.
async def test_preview_my_plan_reuses_confirmed_onboarding_facts_without_reasking(
    db_session_factory: Factory,
) -> None:
    world = await World.create(db_session_factory)
    await world.has(COMPLETE, _GOAL, limits="sore left knee", sport_id="gym")
    user = _onboarded(world.user)
    client, headers = _build_client(world, user=user, with_csrf=True)

    response = client.post("/chat/starter-plan/start", data={"sport_id": "gym"}, headers=headers)

    assert response.status_code == 200
    html = response.text
    assert "Use this plan" in html
    assert "Discard" in html
    assert "Week 1 overview" in html
    [brief] = world.writer.briefs
    assert (brief.goal_text, brief.level, brief.limits) == (
        "Squat my bodyweight",
        "beginner",
        "sore left knee",
    )
    assert (brief.sessions_per_week, brief.session_minutes) == (2, 60)


async def test_preview_my_plan_asks_only_missing_facts_and_advances_to_preview(
    db_session_factory: Factory,
) -> None:
    world = await World.create(db_session_factory)
    await world.has(
        SportProfile(level="beginner", sessions_per_week=3),
        _GOAL,
        limits="none",
        sport_id="gym",
    )
    user = _onboarded(world.user)
    client, headers = _build_client(world, user=user, with_csrf=True)

    step1 = client.post("/chat/starter-plan/start", data={"sport_id": "gym"}, headers=headers)
    assert step1.status_code == 200
    assert 'name="purpose" value="plan_minutes"' in step1.text
    assert "plan_goal" not in step1.text
    assert "plan_level" not in step1.text
    inputs_json = _extract_input(step1.text, "inputs_json")

    step2 = client.post(
        "/chat/starter-plan/answer",
        data={"inputs_json": inputs_json, "purpose": "plan_minutes", "option_id": "45"},
        headers=headers,
    )
    assert step2.status_code == 200
    assert "Use this plan" in step2.text
    [brief] = world.writer.briefs
    assert brief.session_minutes == 45
    assert brief.sessions_per_week == 3
    assert brief.goal_text == "Squat my bodyweight"


async def test_starter_card_hidden_when_athlete_already_has_conversation(
    db_session_factory: Factory,
) -> None:
    world = await World.create(db_session_factory)
    await world.has(SportProfile(), sport_id="gym")
    user = _onboarded(world.user)
    conversations = InMemoryConversationRepository(clock=world.clock)
    await conversations.create(user.id, "First chat", world.clock.now())
    client, _ = _build_client(world, user=user, conversations=conversations)

    assert "data-plan-starter-card" not in client.get("/").text
    assert "data-plan-starter-card" not in client.get("/c/new").text


async def test_starter_plan_routes_enforce_tenancy_404_for_other_user_draft(
    db_session_factory: Factory,
) -> None:
    ada = await World.create(db_session_factory)
    await ada.has(COMPLETE, _GOAL, limits="none", sport_id="gym")
    ada_client, ada_headers = _build_client(ada, user=_onboarded(ada.user), with_csrf=True)
    preview_resp = ada_client.post(
        "/chat/starter-plan/start", data={"sport_id": "gym"}, headers=ada_headers
    )
    draft_id = _extract_draft_id(preview_resp.text, "confirm")

    bob = await World.create(db_session_factory)
    await bob.has(COMPLETE, _GOAL, limits="none", sport_id="gym")
    bob_client, bob_headers = _build_client(bob, user=_onboarded(bob.user), with_csrf=True)

    confirm_resp = bob_client.post(
        f"/chat/starter-plan/{draft_id}/confirm",
        data={"accepted": ["equipment", "weeks", "start_date"]},
        headers=bob_headers,
    )
    discard_resp = bob_client.post(f"/chat/starter-plan/{draft_id}/discard", headers=bob_headers)

    assert confirm_resp.status_code == 404
    assert discard_resp.status_code == 404
    assert (await ada.plans.get_draft(ada.user.id, UUID(draft_id))).status == "pending"


async def test_starter_plan_error_preserves_inputs_for_retry(
    db_session_factory: Factory,
) -> None:
    world = await World.create(db_session_factory)
    await world.has(COMPLETE, _GOAL, limits="none", sport_id="gym")
    world.spend.spent = Decimal("0.50")
    user = _onboarded(world.user)
    client, headers = _build_client(world, user=user, with_csrf=True)

    failed_resp = client.post("/chat/starter-plan/start", data={"sport_id": "gym"}, headers=headers)
    assert failed_resp.status_code == 200
    assert "Try again" in failed_resp.text
    inputs_json = _extract_input(failed_resp.text, "inputs_json")

    world.spend.spent = Decimal(0)
    retry_resp = client.post(
        "/chat/starter-plan/start",
        data={"sport_id": "gym", "inputs_json": inputs_json},
        headers=headers,
    )
    assert retry_resp.status_code == 200
    assert "Use this plan" in retry_resp.text

    # Also cover provider_credit_exhausted & temporary_error rendering.
    world.writer.failures = [refusal(credit_exhausted=True), refusal(credit_exhausted=False)]
    credit_resp = client.post("/chat/starter-plan/start", data={"sport_id": "gym"}, headers=headers)
    assert credit_resp.status_code == 200
    assert "Try again" in credit_resp.text
    temp_resp = client.post("/chat/starter-plan/start", data={"sport_id": "gym"}, headers=headers)
    assert temp_resp.status_code == 200
    assert "Try again" in temp_resp.text


async def test_starter_plan_answer_rejects_unknown_option_and_invalid_inputs(
    db_session_factory: Factory,
) -> None:
    world = await World.create(db_session_factory)
    await world.has(SportProfile(), sport_id="gym")
    user = _onboarded(world.user)
    client, headers = _build_client(world, user=user, with_csrf=True)

    step1 = client.post("/chat/starter-plan/start", data={"sport_id": "gym"}, headers=headers)
    inputs_json = _extract_input(step1.text, "inputs_json")

    bad_option = client.post(
        "/chat/starter-plan/answer",
        data={"inputs_json": inputs_json, "purpose": "plan_goal", "option_id": "not_an_option"},
        headers=headers,
    )
    bad_json = client.post(
        "/chat/starter-plan/answer",
        data={"inputs_json": "{not-json", "purpose": "plan_goal", "option_id": "get_stronger"},
        headers=headers,
    )
    unowned_sport = client.post(
        "/chat/starter-plan/start", data={"sport_id": "climbing"}, headers=headers
    )
    blank_sport = client.post("/chat/starter-plan/start", data={"sport_id": ""}, headers=headers)
    mismatched_inputs = client.post(
        "/chat/starter-plan/start",
        data={"sport_id": "gym", "inputs_json": '{"sport_id": "climbing"}'},
        headers=headers,
    )
    unowned_answer = client.post(
        "/chat/starter-plan/answer",
        data={
            "inputs_json": '{"sport_id": "climbing"}',
            "purpose": "plan_goal",
            "option_id": "get_stronger",
        },
        headers=headers,
    )
    missing_csrf = client.post("/chat/starter-plan/start", data={"sport_id": "gym"})

    assert bad_option.status_code == 422
    assert bad_json.status_code == 422
    assert unowned_sport.status_code == 422
    assert blank_sport.status_code == 422
    assert mismatched_inputs.status_code == 422
    assert unowned_answer.status_code == 422
    assert missing_csrf.status_code == 403


async def test_starter_card_and_routes_handle_unsupported_sport_and_unwired_plans(
    db_session_factory: Factory,
) -> None:
    world = await World.create(db_session_factory)
    await world.has(SportProfile(), sport_id="cycling")
    user = _onboarded(world.user)
    client, headers = _build_client(world, user=user, with_csrf=True)

    # Cycling has no plans yet -> card hidden, and POST /start returns 422.
    assert "data-plan-starter-card" not in client.get("/").text
    unsupported = client.post(
        "/chat/starter-plan/start", data={"sport_id": "cycling"}, headers=headers
    )
    assert unsupported.status_code == 422

    # Router without plans / plan_creation returns 404 on starter-plan routes.
    app = FastAPI()
    sports = default_sport_registry()
    chat_repo = InMemoryChatRepository()
    replies = ReplyServices(
        chat=chat_repo,
        conversations=InMemoryConversationRepository(clock=world.clock),
        drafts=InMemoryDraftRepository(),
        clarifications=InMemoryClarificationRepository(),
        sessions=InMemoryTrainingSessions(),
        sports=sports,
        profile=world.profiles,
        conversation=ScriptedConversation(),
        fast_router=ScriptedFastRouter(),
        safety_screen=ScriptedSafetyScreen(),
        question_sport=ScriptedQuestionSport(),
        clock=world.clock,
        history_turns=10,
        merge_window=MERGE_WINDOW,
        max_clarification_options=5,
        recent_sessions=10,
    )
    app.include_router(
        build_chat_router(
            build_templates(), chat=chat_repo, replies=replies, sports=sports, retention_days=14
        )
    )
    sign_in_as(app, user)
    unwired_resp = TestClient(app).post("/chat/starter-plan/start", data={"sport_id": "gym"})
    assert unwired_resp.status_code == 404


async def test_starter_plan_confirm_requires_accepted_assumptions_and_handles_conflict(
    db_session_factory: Factory,
) -> None:
    world = await World.create(db_session_factory)
    await world.has(COMPLETE, _GOAL, limits="none", sport_id="gym")
    user = _onboarded(world.user)
    client, headers = _build_client(world, user=user, with_csrf=True)

    preview_resp = client.post(
        "/chat/starter-plan/start", data={"sport_id": "gym"}, headers=headers
    )
    draft_id = _extract_draft_id(preview_resp.text, "confirm")

    # Missing or invalid accepted assumptions -> 422.
    missing = client.post(f"/chat/starter-plan/{draft_id}/confirm", data={}, headers=headers)
    invalid_key = client.post(
        f"/chat/starter-plan/{draft_id}/confirm",
        data={"accepted": ["not_an_assumption"]},
        headers=headers,
    )
    assert missing.status_code == 422
    assert invalid_key.status_code == 422

    # Discard -> 200, then confirm or discard again -> 409.
    discarded = client.post(f"/chat/starter-plan/{draft_id}/discard", headers=headers)
    assert discarded.status_code == 200
    assert "Draft discarded" in discarded.text

    conflict_confirm = client.post(
        f"/chat/starter-plan/{draft_id}/confirm",
        data={"accepted": ["equipment", "weeks", "start_date"]},
        headers=headers,
    )
    conflict_discard = client.post(f"/chat/starter-plan/{draft_id}/discard", headers=headers)
    assert conflict_confirm.status_code == 409
    assert conflict_discard.status_code == 409

    # Outdated draft -> 409.
    late_resp = client.post("/chat/starter-plan/start", data={"sport_id": "gym"}, headers=headers)
    late_id = _extract_draft_id(late_resp.text, "confirm")
    world.clock.time += timedelta(days=4)
    outdated = client.post(
        f"/chat/starter-plan/{late_id}/confirm",
        data={"accepted": ["equipment", "weeks", "start_date"]},
        headers=headers,
    )
    assert outdated.status_code == 409
