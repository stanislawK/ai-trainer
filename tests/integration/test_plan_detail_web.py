"""Workout detail, prefilled draft logging, difficulty feedback, and manual linking on PostgreSQL
(PRD 0019 B58, B59, F27, ADR-0043, ADR-0031, ticket #1083)."""

import inspect
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import JsonValue
from pydantic_ai import models
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.chat_repository import SqlAlchemyChatRepository
from ai_trainer.adapters.clarification_repository import SqlAlchemyClarificationRepository
from ai_trainer.adapters.conversation_repository import SqlAlchemyConversationRepository
from ai_trainer.adapters.exercise_repository import SqlAlchemyExerciseRepository
from ai_trainer.adapters.exercise_simple_text_repository import (
    SqlAlchemyExerciseSimpleTextRepository,
)
from ai_trainer.adapters.media_repository import SqlAlchemyExerciseMediaRepository
from ai_trainer.adapters.onboarding_repository import SqlAlchemyOnboardingRepository
from ai_trainer.adapters.orm import ExerciseOrm, ExerciseTextOrm
from ai_trainer.adapters.plan_logging_repository import SqlAlchemyPlanLoggingRepository
from ai_trainer.adapters.plans_repository import SqlAlchemyPlansRepository
from ai_trainer.adapters.session_draft_repository import SqlAlchemySessionDraftRepository
from ai_trainer.adapters.sessions_repository import SqlAlchemySessionsRepository
from ai_trainer.adapters.training_session_repository import SqlAlchemyTrainingSessionRepository
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.application.csrf import generate_csrf_token
from ai_trainer.application.exercise_card_media import ExerciseCardMedia
from ai_trainer.application.plan_logging import PlanLoggingService
from ai_trainer.application.plan_schedule import PlanScheduleService
from ai_trainer.application.reply import ReplyServices
from ai_trainer.domain.chat import ChatRole
from ai_trainer.domain.exercise_simple_texts import SIMPLE_TEXT_LANG, NewSimpleText, source_sha256
from ai_trainer.domain.media import (
    MediaAsset,
    MediaDelivery,
    MediaKind,
    MediaLinkStatus,
    MediaRights,
)
from ai_trainer.domain.plan_workouts import PlannedStep, StepInterval, StepKind
from ai_trainer.domain.plans import (
    NewPlanDraft,
    PlanPhase,
    PlanProposal,
    PlanSession,
    ProposedSession,
)
from ai_trainer.domain.sessions import NewSession
from ai_trainer.domain.sports.climbing.payload import ClimbingActivity, ClimbingPayload, Grade
from ai_trainer.domain.sports.gym.payload import Exercise, GymPayload, GymSet, Load
from ai_trainer.domain.sports.registry import default_sport_registry
from ai_trainer.domain.training import SessionDraft
from ai_trainer.domain.users import NewUser, User, UserStatus
from ai_trainer.main import build_activity_stores
from ai_trainer.web.auth import SESSION_COOKIE_NAME
from ai_trainer.web.chat.context import ChatContext
from ai_trainer.web.chat.drafts import build_drafts_router
from ai_trainer.web.csrf import CSRF_HEADER_NAME, CsrfMiddleware
from ai_trainer.web.plan_detail import build_plan_detail_router
from ai_trainer.web.plans import build_plans_router
from ai_trainer.web.templating import build_templates
from tests.chat_support import (
    MERGE_WINDOW,
    ScriptedConversation,
    ScriptedFastRouter,
    ScriptedQuestionSport,
    ScriptedSafetyScreen,
    sign_in_as,
)

type Factory = Callable[[], AsyncSession]

_START = date(2026, 12, 28)  # Monday
_CREATED = datetime(2026, 12, 27, 10, 0, tzinfo=UTC)
_MON_NOW = datetime(2026, 12, 28, 10, 0, tzinfo=UTC)
_SECRET = b"test-csrf-secret-key-32-bytes-ok"


class _Clock:
    def __init__(self, moment: datetime) -> None:
        self._now = moment

    def now(self) -> datetime:
        return self._now


async def _user(factory: Factory, *, timezone: str = "Europe/Warsaw") -> User:
    sub = f"plan-detail-{uuid4()}"
    user = await SqlAlchemyUsersRepository(factory).create(
        NewUser(
            sub=sub,
            email=f"{sub}@example.com",
            name="Kasia Nowak",
            locale="en",
            status=UserStatus.ACTIVE,
        )
    )
    return user.model_copy(update={"timezone": timezone})


async def _confirm_gym_plan(
    factory: Factory,
    user: User,
    *,
    workout: dict[str, JsonValue] | None = None,
    citations: tuple[dict[str, JsonValue], ...] = (),
    evidence_notes: str = "Evidence on machine vs free weight order is mixed for beginners.",
    sport_id: str = "gym",
) -> PlanSession:
    repo = SqlAlchemyPlansRepository(factory)
    default_workout: dict[str, JsonValue] = {
        "heavy": ["legs", "pull"],
        "what": "Full-body beginner session focused on controlled form.",
        "why": "Builds foundational strength without excess soreness.",
        "personal_tailoring": "Scheduled Monday to leave arms fresh for Tuesday climbing.",
        "science": {
            "evidence": "supported",
            "claims": ["Two full-body sessions per week build beginner strength steadily."],
            "uncertainty_or_conflict": "Machine vs free weights show similar early gains.",
        },
        "steps": [
            {
                "kind": "warm_up",
                "what_to_do": "Brisk walk or easy bike",
                "amount": "5 min",
                "exercise": None,
                "difficulty_guidance": "",
                "effort_feel": "Easy",
                "rest": "",
                "stop_cue": "",
                "alternatives": [],
            },
            {
                "kind": "main",
                "what_to_do": "Leg press",
                "amount": "3 x 10",
                "exercise": None,
                "difficulty_guidance": "Leave 2-3 reps in reserve.",
                "effort_feel": "Steady",
                "rest": "90 seconds",
                "stop_cue": "Stop if knees feel sharp pain.",
                "alternatives": [],
            },
        ],
    }
    sessions = tuple(
        ProposedSession(
            week_number=week,
            scheduled_date=_START + timedelta(weeks=week - 1, days=offset),
            title=f"{label} W{week}",
            duration_min=45,
            effort_label="Steady",
            why_line="Builds foundational strength steadily.",
            workout=(
                workout if (week == 1 and offset == 0 and workout is not None) else default_workout
            ),
            citations=citations if (week == 1 and offset == 0) else (),
        )
        for week in range(1, 5)
        for offset, label in ((0, "Getting familiar with the gym"), (3, "Full body B"))
    )
    proposal = PlanProposal(
        title="First 4 weeks at the gym",
        goal_text="Feel comfortable at the gym",
        weeks_count=4,
        start_date=_START,
        assumptions=("Two days a week",),
        why_summary="Two full-body days leave time to recover.",
        evidence_notes=evidence_notes,
        phases=(
            PlanPhase(name="Learn", start_week=1, end_week=2, focus_summary="Technique first"),
            PlanPhase(name="Build", start_week=3, end_week=4, focus_summary="Steady load"),
        ),
        sessions=sessions,
    )
    draft = await repo.save_draft(
        user.id,
        NewPlanDraft(sport_id=sport_id, kind="create", proposal=proposal),
        when=_CREATED,
    )
    confirmed = await repo.confirm_draft(user.id, draft.id, when=_CREATED + timedelta(minutes=1))
    return confirmed.sessions[0]


async def _log_saved_session(
    factory: Factory,
    user: User,
    *,
    sport_id: str,
    occurred_on: date,
    duration_min: int = 45,
    rpe: int | None = 7,
    feeling: str | None = None,
    notes: str | None = None,
) -> UUID:
    sports = default_sport_registry()
    clock = _Clock(_MON_NOW)
    conversations = SqlAlchemyConversationRepository(factory, clock=clock, retention_days=30)
    chat = SqlAlchemyChatRepository(factory)
    stores = build_activity_stores(sports, clock=clock)
    drafts = SqlAlchemySessionDraftRepository(factory, sports, stores=stores)
    conv = await conversations.create(user.id, f"{sport_id} log", _MON_NOW)
    msg = await chat.add(user.id, conv.id, ChatRole.USER, "logged", _MON_NOW, sports=(sport_id,))
    if sport_id == "gym":
        payload = GymPayload(
            activities=[
                Exercise(
                    name_as_typed="Goblet squat",
                    keep_name=True,
                    measure="reps",
                    sets=[GymSet(reps=10, load=Load(original="16 kg", value=16, unit="kg", kg=16))],
                )
            ]
        ).model_dump(mode="json")
    else:
        payload = ClimbingPayload(
            activities=[
                ClimbingActivity(
                    kind="boulder",
                    count=3,
                    grade=Grade(original="6A", scale="font"),
                )
            ]
        ).model_dump(mode="json")
    spec = sports.get(sport_id).extraction
    assert spec is not None
    stored = await drafts.add(
        user.id,
        conv.id,
        msg.id,
        sport_id,
        SessionDraft(
            occurred_on=occurred_on,
            date_source="stated",
            timezone=user.timezone,
            duration_min=duration_min,
            rpe=rpe,
            feeling=feeling,
            notes=notes,
            payload=payload,
        ),
        payload_version=spec.payload_version,
        created_at=_MON_NOW,
        template_id=spec.template_id,
    )
    confirmed = await drafts.confirm(user.id, stored.id, confirmed_at=_MON_NOW)
    assert confirmed.session_id is not None
    return confirmed.session_id


def _build_app(
    factory: Factory,
    user: User,
    *,
    now: datetime = _MON_NOW,
    with_csrf: bool = False,
    media_base_url: str | None = "https://cdn.example.com",
) -> tuple[FastAPI, PlanLoggingService]:
    app = FastAPI()
    clock = _Clock(now)
    templates = build_templates()
    sports = default_sport_registry()
    conversations = SqlAlchemyConversationRepository(factory, clock=clock, retention_days=30)
    chat = SqlAlchemyChatRepository(factory)
    stores = build_activity_stores(sports, clock=clock)
    drafts = SqlAlchemySessionDraftRepository(factory, sports, stores=stores)
    card_media = ExerciseCardMedia(
        media=SqlAlchemyExerciseMediaRepository(factory),
        public_base_url=media_base_url,
    )
    plan_logging = PlanLoggingService(
        plan_logging=SqlAlchemyPlanLoggingRepository(factory),
        drafts=drafts,
        conversations=conversations,
        chat=chat,
        clock=clock,
        sports=sports,
        card_media=card_media,
        simple_texts=SqlAlchemyExerciseSimpleTextRepository(factory),
        exercises=SqlAlchemyExerciseRepository(factory),
    )
    plans_repo = SqlAlchemyPlansRepository(factory)
    app.include_router(
        build_plans_router(
            templates,
            plans=plans_repo,
            schedule=PlanScheduleService(plans_repo, sports, clock),
            sports=sports,
            clock=clock,
        )
    )
    app.include_router(
        build_plan_detail_router(
            templates,
            logging=plan_logging,
            sports=sports,
            clock=clock,
        )
    )
    replies = ReplyServices(
        chat=chat,
        conversations=conversations,
        drafts=drafts,
        clarifications=SqlAlchemyClarificationRepository(factory),
        sessions=SqlAlchemyTrainingSessionRepository(factory, stores=stores),
        sports=sports,
        profile=SqlAlchemyOnboardingRepository(factory),
        conversation=ScriptedConversation(),
        fast_router=ScriptedFastRouter(),
        safety_screen=ScriptedSafetyScreen(),
        question_sport=ScriptedQuestionSport(),
        clock=clock,
        history_turns=10,
        merge_window=MERGE_WINDOW,
        max_clarification_options=4,
        recent_sessions=5,
    )
    app.include_router(
        build_drafts_router(
            ChatContext(
                templates=templates,
                chat=chat,
                replies=replies,
                sports=sports,
                retention_days=30,
            )
        )
    )
    if with_csrf:
        app.add_middleware(CsrfMiddleware, secret_key=_SECRET, templates=templates)
    sign_in_as(app, user)
    return app, plan_logging


async def test_log_as_planned_opens_confirmable_draft_and_confirm_marks_completed(
    db_session_factory: Factory,
) -> None:
    """AC1: Clicking Log as planned opens a confirmable draft without overwriting planned data,
    and confirming creates a linked training session and marks the planned session completed."""
    user = await _user(db_session_factory)
    planned = await _confirm_gym_plan(db_session_factory, user)
    app, service = _build_app(db_session_factory, user)
    client = TestClient(app)

    # /plans links to the workout detail page.
    plans_resp = client.get("/plans")
    assert plans_resp.status_code == 200
    assert f"/plans/sessions/{planned.id}" in plans_resp.text

    # POST /log-as-planned opens a confirmable draft card without mutating the planned session.
    draft_resp = client.post(
        f"/plans/sessions/{planned.id}/log-as-planned",
        headers={"HX-Request": "true"},
    )
    assert draft_resp.status_code == 200
    assert "data-draft-id=" in draft_resp.text
    assert "Leg press" in draft_resp.text
    assert "Confirm" in draft_resp.text

    before_confirm = await service.get_detail(user.id, planned.id)
    assert before_confirm.detail.session.status == "planned"
    assert before_confirm.detail.session.title == planned.title
    assert before_confirm.detail.linked_session is None

    # Extract draft_id and confirm via the existing /drafts/{id}/confirm route.
    marker = 'data-draft-id="'
    start = draft_resp.text.index(marker) + len(marker)
    draft_id = draft_resp.text[start : draft_resp.text.index('"', start)]

    confirm_resp = client.post(
        f"/drafts/{draft_id}/confirm",
        headers={"HX-Request": "true"},
    )
    assert confirm_resp.status_code == 200
    assert "Logged" in confirm_resp.text

    after_confirm = await service.get_detail(user.id, planned.id)
    assert after_confirm.detail.session.status == "completed"
    assert after_confirm.detail.linked_session is not None
    assert after_confirm.detail.session.title == planned.title


def _riding_step(
    kind: StepKind, what: str, amount: str, feel: str, ride: StepInterval
) -> JsonValue:
    return PlannedStep(
        kind=kind,
        what_to_do=what,
        amount=amount,
        exercise=None,
        difficulty_guidance="",
        effort_feel=feel,
        rest="2 minutes very easy" if ride.recovery_seconds else "",
        stop_cue="",
        alternatives=(),
        intervals=ride,
    ).model_dump(mode="json")


async def test_a_planned_ride_shows_its_effort_cues_and_can_be_logged(
    db_session_factory: Factory,
) -> None:
    """#1080 AC1: every section of a ride says how hard it should feel, in plain words."""
    user = await _user(db_session_factory)
    easy = StepInterval(repeats=1, work_seconds=600, effort="easy", recovery_seconds=0)
    hard = StepInterval(repeats=4, work_seconds=60, effort="hard", recovery_seconds=120)
    steps = [
        _riding_step("warm_up", "Ride gently", "10 minutes", "You can sing", easy),
        _riding_step("main", "Ride uphill", "4 times 1 minute", "You can say a few words", hard),
        _riding_step("cool_down", "Spin home", "10 minutes", "You breathe calmly", easy),
    ]
    planned = await _confirm_gym_plan(
        db_session_factory, user, workout={"steps": steps}, sport_id="cycling"
    )
    app, _ = _build_app(db_session_factory, user)
    client = TestClient(app)

    page = client.get(f"/plans/sessions/{planned.id}").text

    for feel in ("You can sing", "You can say a few words", "You breathe calmly"):
        assert f"Effort: {feel}" in page
    logged = client.post(
        f"/plans/sessions/{planned.id}/log-as-planned", headers={"HX-Request": "true"}
    )
    assert logged.status_code == 200
    assert "data-draft-id=" in logged.text


async def test_difficulty_feedback_endpoint_saves_and_logging_without_it_succeeds(
    db_session_factory: Factory,
) -> None:
    """AC2: Optional difficulty feedback saves when picked, clears cleanly, and can be skipped."""
    user = await _user(db_session_factory)
    planned = await _confirm_gym_plan(db_session_factory, user)
    app, service = _build_app(db_session_factory, user)
    client = TestClient(app)

    # Pick "too_hard"
    resp = client.post(
        f"/plans/sessions/{planned.id}/feedback",
        data={"difficulty": "too_hard", "tab": "what"},
        headers={"HX-Request": "true"},
    )
    assert resp.status_code == 200
    assert "Saved" in resp.text
    loaded = await service.get_detail(user.id, planned.id)
    assert loaded.detail.session.difficulty_feedback == "too_hard"

    # Clear feedback cleanly
    clear_resp = client.post(
        f"/plans/sessions/{planned.id}/feedback",
        data={"difficulty": "", "tab": "what"},
        headers={"HX-Request": "true"},
    )
    assert clear_resp.status_code == 200
    cleared = await service.get_detail(user.id, planned.id)
    assert cleared.detail.session.difficulty_feedback is None

    # Invalid value rejected with 422
    bad_resp = client.post(
        f"/plans/sessions/{planned.id}/feedback",
        data={"difficulty": "impossible"},
        headers={"HX-Request": "true"},
    )
    assert bad_resp.status_code == 422

    # Logging without difficulty feedback still succeeds cleanly.
    draft_resp = client.post(
        f"/plans/sessions/{planned.id}/log-as-planned",
        headers={"HX-Request": "true"},
    )
    assert draft_resp.status_code == 200
    assert "data-draft-id=" in draft_resp.text


async def test_manual_link_lists_same_sport_only_and_marks_plan_session_completed(
    db_session_factory: Factory,
) -> None:
    """AC3: Manual link picker lists only the athlete's own recent unlinked same-sport sessions,
    and linking marks the planned session completed."""
    user = await _user(db_session_factory)
    other = await _user(db_session_factory)
    planned = await _confirm_gym_plan(db_session_factory, user)

    recent_gym = await _log_saved_session(
        db_session_factory,
        user,
        sport_id="gym",
        occurred_on=date(2026, 12, 27),
        duration_min=52,
        feeling="strong",
    )
    old_gym = await _log_saved_session(
        db_session_factory, user, sport_id="gym", occurred_on=date(2026, 11, 1), duration_min=33
    )
    recent_climb = await _log_saved_session(
        db_session_factory,
        user,
        sport_id="climbing",
        occurred_on=date(2026, 12, 27),
        duration_min=77,
    )
    other_gym = await _log_saved_session(
        db_session_factory, other, sport_id="gym", occurred_on=date(2026, 12, 27), duration_min=88
    )

    app, service = _build_app(db_session_factory, user)
    client = TestClient(app)

    picker_resp = client.get(f"/plans/sessions/{planned.id}?link_picker=1")
    assert picker_resp.status_code == 200
    assert str(recent_gym) in picker_resp.text
    assert "52 min" in picker_resp.text
    assert str(old_gym) not in picker_resp.text
    assert str(recent_climb) not in picker_resp.text
    assert str(other_gym) not in picker_resp.text

    # Wrong-sport session rejected with 404.
    wrong_sport_resp = client.post(
        f"/plans/sessions/{planned.id}/link",
        data={"training_session_id": str(recent_climb)},
        headers={"HX-Request": "true"},
    )
    assert wrong_sport_resp.status_code == 404

    # Valid same-sport link succeeds and marks planned session completed.
    link_resp = client.post(
        f"/plans/sessions/{planned.id}/link",
        data={"training_session_id": str(recent_gym)},
        headers={"HX-Request": "true"},
    )
    assert link_resp.status_code == 200
    assert "Linked to" in link_resp.text
    assert "52 min" in link_resp.text

    after_link = await service.get_detail(user.id, planned.id)
    assert after_link.detail.session.status == "completed"
    assert after_link.detail.linked_session is not None
    assert after_link.detail.linked_session.id == recent_gym


async def test_cross_user_plan_session_and_training_session_ids_return_404(
    db_session_factory: Factory,
) -> None:
    """AC4: Cross-user plan_session_id and training_session_id are rejected with 404."""
    alice = await _user(db_session_factory)
    bob = await _user(db_session_factory)
    alice_planned = await _confirm_gym_plan(db_session_factory, alice)
    bob_planned = await _confirm_gym_plan(db_session_factory, bob)
    alice_logged = await _log_saved_session(
        db_session_factory, alice, sport_id="gym", occurred_on=date(2026, 12, 27)
    )

    bob_app, _ = _build_app(db_session_factory, bob)
    client = TestClient(bob_app)

    assert client.get(f"/plans/sessions/{alice_planned.id}").status_code == 404
    assert client.get("/plans/sessions/not-a-uuid").status_code == 404
    assert (
        client.post(
            f"/plans/sessions/{alice_planned.id}/feedback",
            data={"difficulty": "just_right"},
        ).status_code
        == 404
    )
    assert client.post(f"/plans/sessions/{alice_planned.id}/log-as-planned").status_code == 404
    assert (
        client.post(
            f"/plans/sessions/{bob_planned.id}/link",
            data={"training_session_id": str(alice_logged)},
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/plans/sessions/{alice_planned.id}/link",
            data={"training_session_id": str(alice_logged)},
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/plans/sessions/{bob_planned.id}/link",
            data={"training_session_id": "not-a-uuid"},
        ).status_code
        == 404
    )


async def test_workout_detail_renders_three_disclosure_levels_and_exercise_media(
    db_session_factory: Factory,
) -> None:
    """Extra: 3-level disclosure (What / Why / Science & sources), ADR-0031 exercise media &
    how-to text, and zero LLM calls."""
    assert models.ALLOW_MODEL_REQUESTS is False
    params = inspect.signature(build_plan_detail_router).parameters
    assert not any("llm" in name or "gateway" in name for name in params)

    user = await _user(db_session_factory)
    ex_id = uuid4()
    instructions = "Sit on the leg press machine with feet shoulder-width apart and push smoothly."
    async with db_session_factory() as db:
        db.add(
            ExerciseOrm(
                id=ex_id,
                sport_id="gym",
                owner_user_id=None,
                default_measure="reps",
                source="wger",
                source_ref=f"test-{ex_id}",
                name="Leg press",
            )
        )
        await db.flush()
        db.add(
            ExerciseTextOrm(
                exercise_id=ex_id,
                lang=SIMPLE_TEXT_LANG,
                instructions=instructions,
                steps=[],
            )
        )
        await db.commit()

    media_repo = SqlAlchemyExerciseMediaRepository(db_session_factory)
    asset_id = await media_repo.add_asset(
        MediaAsset(
            kind=MediaKind.IMAGE,
            rights=MediaRights.LICENSED,
            delivery=MediaDelivery.STORED,
            storage_key="exercises/leg-press.png",
            source="wger",
            source_ref="https://wger.de/en/exercise/99/view",
            license="CC-BY-SA 4.0",
            attribution="Test Author · CC-BY-SA 4.0",
            sha256="a" * 64,
        )
    )
    await media_repo.link(ex_id, asset_id, position=0, status=MediaLinkStatus.APPROVED)

    simple_repo = SqlAlchemyExerciseSimpleTextRepository(db_session_factory)
    await simple_repo.write(
        NewSimpleText(
            exercise_id=ex_id,
            lang=SIMPLE_TEXT_LANG,
            source_sha256=source_sha256(instructions),
            text="Push the sled smoothly with feet shoulder-width apart.",
            template_id="exercise.simple_howto",
            template_version=1,
            model="test-model",
            check_version=1,
            created_at=_CREATED,
        )
    )

    workout: dict[str, JsonValue] = {
        "heavy": ["legs"],
        "what": "Guided leg press workout.",
        "why": "Builds leg strength safely.",
        "personal_tailoring": "Monday keeps Tuesday climbing fresh.",
        "science": {
            "evidence": "supported",
            "claims": ["Novice lifters gain strength from 2 weekly sessions."],
            "uncertainty_or_conflict": "Machine vs free weights show mixed short-term results.",
        },
        "steps": [
            {
                "kind": "main",
                "what_to_do": "Leg press",
                "amount": "3 x 10",
                "exercise": {"exercise_id": str(ex_id), "name": "Leg press"},
                "difficulty_guidance": "2-3 reps in reserve",
                "effort_feel": "Steady",
                "rest": "90 seconds",
                "stop_cue": "",
                "alternatives": [{"exercise_id": str(uuid4()), "name": "Goblet squat"}],
            }
        ],
    }
    citations: tuple[dict[str, JsonValue], ...] = (
        {
            "claim": "Novice lifters gain strength from 2 weekly sessions.",
            "source": {
                "source_id": str(uuid4()),
                "title": "ACSM Resistance Training Guidelines",
                "authors": "ACSM",
                "year": 2024,
                "url": "https://example.org/acsm",
            },
        },
    )
    planned = await _confirm_gym_plan(
        db_session_factory, user, workout=workout, citations=citations
    )
    app, _ = _build_app(db_session_factory, user)
    client = TestClient(app)

    # Level 1: What to do + ADR-0031 exercise picture + credit + how-to
    what_resp = client.get(f"/plans/sessions/{planned.id}?tab=what")
    assert what_resp.status_code == 200
    assert "What to do" in what_resp.text
    assert "Leg press" in what_resp.text
    assert "3 x 10" in what_resp.text
    assert "https://cdn.example.com/exercises/leg-press.png" in what_resp.text
    assert "How to use" in what_resp.text
    assert "Goblet squat" in what_resp.text

    # Level 2: Why this helps
    why_resp = client.get(f"/plans/sessions/{planned.id}?tab=why", headers={"HX-Request": "true"})
    assert why_resp.status_code == 200
    assert "<html" not in why_resp.text
    assert "Builds leg strength safely." in why_resp.text
    assert "Monday keeps Tuesday climbing fresh." in why_resp.text

    # Level 3: Science & sources
    science_resp = client.get(
        f"/plans/sessions/{planned.id}?tab=science", headers={"HX-Request": "true"}
    )
    assert science_resp.status_code == 200
    assert "Novice lifters gain strength from 2 weekly sessions." in science_resp.text
    assert "Machine vs free weights show mixed short-term results." in science_resp.text
    assert "ACSM Resistance Training Guidelines" in science_resp.text


async def test_plan_logging_posts_require_csrf(db_session_factory: Factory) -> None:
    """Extra: Every POST endpoint enforces CSRF token validation."""
    user = await _user(db_session_factory)
    planned = await _confirm_gym_plan(db_session_factory, user)
    logged_id = await _log_saved_session(
        db_session_factory, user, sport_id="gym", occurred_on=date(2026, 12, 27)
    )
    session_repo = SqlAlchemySessionsRepository(db_session_factory)
    session = await session_repo.create(
        NewSession(user_id=user.id, expires_at=_MON_NOW + timedelta(days=1))
    )
    token = generate_csrf_token(session.id, _SECRET)

    app, _ = _build_app(db_session_factory, user, with_csrf=True)
    client = TestClient(app)
    client.cookies.set(SESSION_COOKIE_NAME, str(session.id))

    # Without CSRF header → 403
    assert (
        client.post(
            f"/plans/sessions/{planned.id}/feedback", data={"difficulty": "just_right"}
        ).status_code
        == 403
    )
    assert client.post(f"/plans/sessions/{planned.id}/log-as-planned").status_code == 403
    assert (
        client.post(
            f"/plans/sessions/{planned.id}/link", data={"training_session_id": str(logged_id)}
        ).status_code
        == 403
    )

    # With valid CSRF header → 200
    ok_resp = client.post(
        f"/plans/sessions/{planned.id}/feedback",
        data={"difficulty": "just_right"},
        headers={CSRF_HEADER_NAME: token, "HX-Request": "true"},
    )
    assert ok_resp.status_code == 200


async def test_non_htmx_posts_and_malformed_workout_fields_render_safely(
    db_session_factory: Factory,
) -> None:
    """Non-HTMX POST fallbacks redirect/render full page and malformed workout JSON degrades
    safely."""
    user = await _user(db_session_factory)
    logged_id = await _log_saved_session(
        db_session_factory, user, sport_id="gym", occurred_on=date(2026, 12, 27)
    )
    # Workout with non-list steps (first session) and another with malformed entries/citations
    planned_empty = await _confirm_gym_plan(
        db_session_factory,
        user,
        workout={"steps": "not-a-list"},
        citations=({"claim": "No title", "source": {}},),
    )
    app, _ = _build_app(db_session_factory, user)
    client = TestClient(app, follow_redirects=False)

    assert client.get(f"/plans/sessions/{planned_empty.id}?tab=science").status_code == 200

    # Non-HTMX POSTs: feedback redirects 303, log-as-planned renders full page, link redirects 303
    fb_resp = client.post(
        f"/plans/sessions/{planned_empty.id}/feedback", data={"difficulty": "too_easy"}
    )
    assert fb_resp.status_code == 303
    assert fb_resp.headers["location"].endswith(f"/plans/sessions/{planned_empty.id}?tab=what")

    log_resp = client.post(f"/plans/sessions/{planned_empty.id}/log-as-planned")
    assert log_resp.status_code == 200
    assert "<html" in log_resp.text
    assert "data-draft-id=" in log_resp.text

    link_resp = client.post(
        f"/plans/sessions/{planned_empty.id}/link",
        data={"training_session_id": str(logged_id)},
    )
    assert link_resp.status_code == 303

    # Malformed step entries (non-dict, empty title, bad exercise_id) are skipped cleanly.
    user2 = await _user(db_session_factory)
    planned_weird = await _confirm_gym_plan(
        db_session_factory,
        user2,
        workout={
            "steps": [
                "not-a-dict",
                {"kind": "main", "exercise": {"exercise_id": "bad-uuid", "name": ""}},
                {"kind": "main", "exercise": {"exercise_id": 123, "name": "Goblet squat"}},
            ]
        },
    )
    app2, _ = _build_app(db_session_factory, user2)
    resp2 = TestClient(app2).get(f"/plans/sessions/{planned_weird.id}")
    assert resp2.status_code == 200
    assert "Goblet squat" in resp2.text


async def test_link_rejects_session_linked_to_another_plan_session_and_replaces_prior_link(
    db_session_factory: Factory,
) -> None:
    """Review fix: linking a training session already linked to plan session A into B returns
    404, while re-linking A to a fresh session clears A's previous link."""
    user = await _user(db_session_factory)
    plans_repo = SqlAlchemyPlansRepository(db_session_factory)
    draft = await plans_repo.save_draft(
        user.id,
        NewPlanDraft(
            sport_id="gym",
            kind="create",
            proposal=PlanProposal(
                title="Two-day plan",
                goal_text="Strength",
                weeks_count=4,
                start_date=date(2026, 12, 28),
                why_summary="Two sessions",
                phases=(PlanPhase(name="Base", start_week=1, end_week=4, focus_summary="Base"),),
                sessions=(
                    ProposedSession(
                        week_number=1,
                        scheduled_date=date(2026, 12, 28),
                        title="Session A",
                        duration_min=45,
                        effort_label="Easy",
                        why_line="A",
                        workout={"steps": []},
                    ),
                    ProposedSession(
                        week_number=1,
                        scheduled_date=date(2026, 12, 31),
                        title="Session B",
                        duration_min=45,
                        effort_label="Easy",
                        why_line="B",
                        workout={"steps": []},
                    ),
                ),
            ),
        ),
        when=_MON_NOW,
    )
    plan = await plans_repo.confirm_draft(user.id, draft.id, when=_MON_NOW)
    session_a, session_b = plan.sessions[0], plan.sessions[1]
    logged_1 = await _log_saved_session(
        db_session_factory, user, sport_id="gym", occurred_on=date(2026, 12, 28)
    )
    logged_2 = await _log_saved_session(
        db_session_factory, user, sport_id="gym", occurred_on=date(2026, 12, 29)
    )

    app, _ = _build_app(db_session_factory, user)
    client = TestClient(app)

    # Link logged_1 to session_a
    r1 = client.post(
        f"/plans/sessions/{session_a.id}/link",
        data={"training_session_id": str(logged_1)},
        headers={"HX-Request": "true"},
    )
    assert r1.status_code == 200

    # Trying to link logged_1 to session_b is rejected with 404
    r2 = client.post(
        f"/plans/sessions/{session_b.id}/link",
        data={"training_session_id": str(logged_1)},
        headers={"HX-Request": "true"},
    )
    assert r2.status_code == 404

    # Re-linking session_a to logged_2 clears logged_1's link so logged_1 becomes linkable again
    r3 = client.post(
        f"/plans/sessions/{session_a.id}/link",
        data={"training_session_id": str(logged_2)},
        headers={"HX-Request": "true"},
    )
    assert r3.status_code == 200

    # Now logged_1 can be linked to session_b
    r4 = client.post(
        f"/plans/sessions/{session_b.id}/link",
        data={"training_session_id": str(logged_1)},
        headers={"HX-Request": "true"},
    )
    assert r4.status_code == 200
