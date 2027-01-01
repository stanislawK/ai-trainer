"""Machine photo browser behavior (PRD 0014 B47, F25, ADR-0037, #687): camera input attributes,
client-side canvas resize under `machine_photo_max_bytes` (<= 1024 px, EXIF stripped), CSRF
header on multipart POST, and seamless htmx 4 SSE draft streaming."""

import io
import json
import os
import re
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Iterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from playwright.sync_api import Page, Request, Route, expect
from pydantic import BaseModel
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.chat_repository import SqlAlchemyChatRepository
from ai_trainer.adapters.clarification_repository import SqlAlchemyClarificationRepository
from ai_trainer.adapters.climbing_session_reader import SqlAlchemyClimbingSessionReader
from ai_trainer.adapters.conversation_repository import SqlAlchemyConversationRepository
from ai_trainer.adapters.cycling_session_reader import SqlAlchemyRideSessionReader
from ai_trainer.adapters.db import build_engine, build_session_factory
from ai_trainer.adapters.exercise_history import SqlAlchemyExerciseHistory
from ai_trainer.adapters.exercise_repository import SqlAlchemyExerciseRepository
from ai_trainer.adapters.gym_band_order import SqlAlchemyBandOrder
from ai_trainer.adapters.gym_session_reader import SqlAlchemyGymSessionReader
from ai_trainer.adapters.machine_repository import SqlAlchemyMachineRepository
from ai_trainer.adapters.onboarding_repository import SqlAlchemyOnboardingRepository
from ai_trainer.adapters.orm import (
    AthleteMachineOrm,
    ExerciseOrm,
    GymExerciseEntryOrm,
    GymSetOrm,
    TrainingSessionOrm,
    TrainingSessionSourceOrm,
    UserOrm,
)
from ai_trainer.adapters.pillow_photos import PillowPhotoReencoder
from ai_trainer.adapters.session_draft_repository import SqlAlchemySessionDraftRepository
from ai_trainer.adapters.training_session_editor import (
    SqlAlchemySessionDeleter,
    SqlAlchemySessionEditor,
)
from ai_trainer.adapters.training_session_repository import SqlAlchemyTrainingSessionRepository
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.application.csrf import generate_csrf_token
from ai_trainer.application.exercise_progress import ExerciseProgress
from ai_trainer.application.exercise_resolution import ResolutionLimits, ResolveExercises
from ai_trainer.application.machine_photos import (
    MachinePhotoDailyLimit,
    MachinePhotos,
    PendingPhotoStore,
)
from ai_trainer.application.machine_resolution import (
    MachineDrafted,
    MachineResolution,
    MachineResolutionLimits,
    ResolveMachine,
)
from ai_trainer.application.ports.decision_gateway import DecisionResult
from ai_trainer.application.ports.llm_gateway import (
    ImageInput,
    LlmGatewayResult,
    LlmStreamEvent,
    StreamEnd,
    ToolLoop,
)
from ai_trainer.application.reply import ReplyServices
from ai_trainer.application.session_history import (
    GymSessionDelete,
    GymSessionEdit,
    GymSessionHistory,
    SessionEdit,
    SessionHistory,
)
from ai_trainer.application.training_history import ExerciseTrainingHistory
from ai_trainer.domain.conversation import Intent
from ai_trainer.domain.llm_calls import LlmCallOutcome, ProviderPreferences, ReasoningEffort
from ai_trainer.domain.sports.gym.extraction import (
    ExtractedExercise,
    ExtractedLoad,
    GymExtraction,
)
from ai_trainer.domain.sports.gym.machines import MachineReading
from ai_trainer.domain.sports.gym.names import GYM_SPORT_ID
from ai_trainer.domain.sports.gym.payload import Exercise, GymPayload, GymSet, MachineNew
from ai_trainer.domain.sports.registry import default_sport_registry
from ai_trainer.domain.users import NewUser, User, UserStatus
from ai_trainer.llm.conversation import LlmConversation, build_prompt_registry
from ai_trainer.llm.exercise_shortlist import JevExercisePicker
from ai_trainer.llm.machine_pick import JevMachinePicker
from ai_trainer.llm.machine_read import LlmMachineReader, MachineReadCall
from ai_trainer.llm.question_sport import JevQuestionSport
from ai_trainer.llm.router_fast import JevFastRouter, RouterFastThresholds
from ai_trainer.llm.safety_screen import JevSafetyScreen
from ai_trainer.main import build_activity_stores
from ai_trainer.settings import Settings
from ai_trainer.web.chat import build_chat_router
from ai_trainer.web.csrf import CSRF_HEADER_NAME, CsrfMiddleware
from ai_trainer.web.exercise_progress import build_exercise_progress_router
from ai_trainer.web.history import build_history_router
from ai_trainer.web.templating import build_templates
from tests.chat_support import (
    FROZEN_NOW,
    FixedClock,
    InMemoryChatRepository,
    InMemoryProfile,
    ScriptedConversation,
    include_chat,
    sign_in_as,
)
from tests.e2e.conftest import BASE_URL

_STATIC = Path(__file__).resolve().parents[2] / "src" / "ai_trainer" / "web" / "static"
_ORIGIN = "http://photo.test"
_SECRET = b"e2e-photo-secret"
_TYPES = {
    ".css": "text/css",
    ".js": "text/javascript",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".webmanifest": "application/manifest+json",
}


class _StubMachineReader:
    async def read(self, *, user_id: Any, image: Any) -> MachineReading:
        return MachineReading(
            is_machine=True,
            kind="cable tower",
            brand="Fitness Park",
            likely_exercises=["Lat Pulldown"],
        )


class _StubMachineResolver:
    async def resolve(
        self,
        user_id: Any,
        reading: MachineReading,
        *,
        timezone: str,
        sets: Any = None,
    ) -> MachineResolution:
        return MachineDrafted(
            payload=GymPayload(
                activities=[
                    Exercise(
                        name_as_typed="Lat Pulldown",
                        measure="load_reps",
                        sets=[GymSet()],
                        machine_new=MachineNew(
                            label="Fitness Park cable tower",
                            kind="cable tower",
                            brand="Fitness Park",
                        ),
                    )
                ]
            )
        )

    async def resolve_with_machine(
        self,
        user_id: Any,
        reading: MachineReading,
        *,
        machine_id: Any,
        sets: Any = None,
    ) -> MachineDrafted:
        raise NotImplementedError

    async def resolve_as_new(
        self,
        user_id: Any,
        reading: MachineReading,
        *,
        sets: Any = None,
    ) -> MachineDrafted:
        raise NotImplementedError


@dataclass
class _CapturedUpload:
    body: bytes
    headers: dict[str, str]


@dataclass
class _PhotoBrowserApp:
    page: Page
    uploads: list[_CapturedUpload] = field(default_factory=list)


def _make_app() -> TestClient:
    app = FastAPI()
    user = sign_in_as(app)
    chat = InMemoryChatRepository()
    profile = InMemoryProfile(sports={user.id: [GYM_SPORT_ID]})
    photos = MachinePhotos(
        conversations=chat.conversations,
        profile=profile,
        limit=MachinePhotoDailyLimit(limit=30, clock=FixedClock()),
        reencoder=PillowPhotoReencoder(),
        max_bytes=1_500_000,
    )
    templates = build_templates()
    include_chat(
        app,
        templates,
        chat,
        conversation=ScriptedConversation(
            intents=[[Intent(kind="log_session", sport=GYM_SPORT_ID)]]
        ),
        profile=profile,
        machine_photos=photos,
        pending_photos=PendingPhotoStore(clock=FixedClock()),
        machine_reader=_StubMachineReader(),
        machine_resolver=_StubMachineResolver(),
    )
    session_id = uuid4()
    csrf = generate_csrf_token(session_id, _SECRET)
    app.add_middleware(CsrfMiddleware, secret_key=_SECRET, templates=templates)

    @app.middleware("http")
    async def _inject_csrf(request: Any, call_next: Any) -> Any:
        request.state.csrf_token = csrf
        return await call_next(request)

    client = TestClient(app)
    client.cookies.set("session_id", str(session_id))
    return client


def _extract_photo_part(content_type: str, body: bytes) -> bytes:
    boundary = content_type.split("boundary=")[1].split(";")[0].strip().strip('"').encode()
    for part in body.split(b"--" + boundary):
        if b'name="photo"' in part and b"\r\n\r\n" in part:
            payload = part.split(b"\r\n\r\n", 1)[1]
            return payload.removesuffix(b"\r\n")
    raise AssertionError("photo part missing from multipart body")


@pytest.fixture
def photo_app(page: Page) -> _PhotoBrowserApp:
    client = _make_app()
    harness = _PhotoBrowserApp(page=page)

    def serve(route: Route, request: Request) -> None:
        url_path = request.url.removeprefix(_ORIGIN)
        if url_path.startswith("/static/"):
            file = _STATIC / url_path.removeprefix("/static/")
            if file.is_file():
                route.fulfill(path=file, content_type=_TYPES.get(file.suffix, "text/plain"))
                return
            try:
                route.fulfill(response=route.fetch(url=f"{BASE_URL}{url_path}"))
            except Exception:
                route.fulfill(
                    status=200, body="", content_type=_TYPES.get(file.suffix, "text/plain")
                )
            return
        headers = {k: v for k, v in request.headers.items() if k.lower() != "host"}
        body = request.post_data_buffer or b""
        if request.method == "POST" and url_path.endswith("/photos"):
            harness.uploads.append(_CapturedUpload(body=body, headers=dict(request.headers)))
        resp = client.request(request.method, url_path, headers=headers, content=body or None)
        route.fulfill(
            status=resp.status_code,
            body=resp.content,
            headers={k: v for k, v in resp.headers.items() if k.lower() != "content-length"},
        )

    page.route(f"{_ORIGIN}/**", serve)
    page.goto(f"{_ORIGIN}/c/new")
    return harness


def test_machine_photo_upload_resizes_and_streams_draft(photo_app: _PhotoBrowserApp) -> None:
    page = photo_app.page
    file_input = page.locator("[data-photo-input]")
    expect(file_input).to_have_attribute("accept", "image/*")
    expect(file_input).to_have_attribute("capture", "environment")

    buf = io.BytesIO()
    Image.new("RGB", (640, 480), color=(40, 120, 200)).save(buf, format="PNG")
    file_input.set_input_files(
        {"name": "machine.png", "mimeType": "image/png", "buffer": buf.getvalue()}
    )

    expect(page.locator("#chat-history")).to_contain_text("Photo of a machine")
    expect(page.locator("[data-machine-label]")).to_have_value("Fitness Park cable tower")


def test_large_image_resized_under_limit_before_upload(photo_app: _PhotoBrowserApp) -> None:
    page = photo_app.page
    buf = io.BytesIO()
    Image.frombytes("RGB", (1400, 1200), os.urandom(1400 * 1200 * 3)).save(buf, format="PNG")
    raw = buf.getvalue()
    assert len(raw) > 2_500_000

    page.locator("[data-photo-input]").set_input_files(
        {"name": "huge.png", "mimeType": "image/png", "buffer": raw}
    )

    expect(page.locator("#chat-history")).to_contain_text("Photo of a machine")
    assert len(photo_app.uploads) == 1
    captured = photo_app.uploads[0]
    assert captured.headers.get(CSRF_HEADER_NAME.lower())
    uploaded = _extract_photo_part(captured.headers["content-type"], captured.body)
    assert len(uploaded) < 1_500_000
    with Image.open(io.BytesIO(uploaded)) as img:
        assert max(img.size) <= 1024


# #688: machine photo end-to-end journey (send -> read -> draft -> confirm -> progress)

_PROMPTS_ROOT = Path(__file__).resolve().parents[2] / "src" / "ai_trainer" / "llm" / "prompts"
_SMOKE_PHOTO = (
    Path(__file__).resolve().parents[2]
    / "evals"
    / "smoke"
    / "gym.machine_read"
    / "matrix-smith-machine.jpg"
)
_MACHINE_LABEL = "Matrix smith machine"
_OTHER_MACHINE_LABEL = "Technogym smith machine"
_EXERCISE_NAME = "Smith machine squat"
_SMITH_READING = MachineReading(
    is_machine=True,
    kind="smith machine",
    brand="Matrix",
    model=None,
    description="Counterbalanced smith machine",
    likely_exercises=[_EXERCISE_NAME],
)
_SETS_PATTERN = re.compile(r"(\d+)\s*x\s*(\d+)\s+(\d+)")


class _SteppingClock:
    def __init__(self, current: datetime = FROZEN_NOW) -> None:
        self.current = current

    def now(self) -> datetime:
        return self.current

    def advance(self, delta: timedelta) -> None:
        self.current += delta


def _parse_sets_from_prompt(prompt: str) -> tuple[int, int, int]:
    match = _SETS_PATTERN.search(prompt)
    if match is None:
        return 3, 10, 60
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


@dataclass
class _FakeLlmGateway:
    """`LlmGatewayPort` fake recording only `(media_type, byte_count)` for images (ADR-0037)."""

    clock: _SteppingClock
    reading: MachineReading = _SMITH_READING
    recorded_images: list[tuple[str, int]] = field(default_factory=list)

    async def run[OutputT: BaseModel](
        self,
        *,
        user_id: UUID,
        template_id: str,
        template_version: int,
        model_id: str,
        output_type: type[OutputT] | tuple[type[OutputT], ...],
        instructions: str,
        prompt: str = "",
        temperature: float | None = None,
        output_retries: int | None = None,
        provider: ProviderPreferences | None = None,
        reasoning_effort: ReasoningEffort | None = None,
        session_id: str | None = None,
        timeout_seconds: float | None = None,
        images: Sequence[ImageInput] = (),
    ) -> LlmGatewayResult[OutputT]:
        for image in images:
            self.recorded_images.append((image.media_type, len(image.data)))
        if template_id == "gym.machine_read":
            return LlmGatewayResult(
                output=cast(OutputT, self.reading),
                friendly_error=None,
                outcome=LlmCallOutcome.SUCCESS,
            )
        if template_id == "gym.extract":
            sets_count, reps_count, kg = _parse_sets_from_prompt(prompt)
            day = self.clock.now().astimezone(ZoneInfo("Europe/Warsaw")).date()
            extraction = GymExtraction(
                occurred_on=day,
                date_source="assumed_today",
                activities=[
                    ExtractedExercise(
                        name=_EXERCISE_NAME,
                        sets=sets_count,
                        reps=reps_count,
                        load=ExtractedLoad(original=str(kg), value=float(kg), unit="kg"),
                    )
                ],
            )
            return LlmGatewayResult(
                output=cast(OutputT, extraction),
                friendly_error=None,
                outcome=LlmCallOutcome.SUCCESS,
            )
        raise AssertionError(f"Unexpected template_id in e2e fake gateway: {template_id}")

    async def stream(
        self,
        *,
        user_id: UUID,
        template_id: str,
        template_version: int,
        model_id: str,
        instructions: str,
        prompt: str,
        tool_loop: ToolLoop | None = None,
        provider: ProviderPreferences | None = None,
        reasoning_effort: ReasoningEffort | None = None,
        session_id: str | None = None,
        timeout_seconds: float | None = None,
        images: Sequence[ImageInput] = (),
    ) -> AsyncGenerator[LlmStreamEvent]:
        for image in images:
            self.recorded_images.append((image.media_type, len(image.data)))
        yield StreamEnd(
            LlmGatewayResult(output="", friendly_error=None, outcome=LlmCallOutcome.SUCCESS)
        )


@dataclass
class _FakeDecisionGateway:
    """`DecisionGatewayPort` fake for `safety_screen`, `router_fast`, `machine_pick`, and
    `exercise_shortlist` (ADR-0020)."""

    called_decisions: list[str] = field(default_factory=list)

    async def decide[OutputT: BaseModel](
        self,
        *,
        user_id: UUID,
        decision_id: str,
        decision_version: int,
        output_type: type[OutputT],
        state: str,
    ) -> DecisionResult[OutputT]:
        self.called_decisions.append(decision_id)
        if decision_id == "safety_screen":
            return DecisionResult(
                output=output_type.model_validate({"pain": 0.02, "severity": 0}),
                outcome=LlmCallOutcome.SUCCESS,
            )
        if decision_id == "router_fast":
            return DecisionResult(
                output=output_type.model_validate(
                    {"multi_request": 0.05, "intent": "log_session", "sport": GYM_SPORT_ID}
                ),
                outcome=LlmCallOutcome.SUCCESS,
                probabilities={"intent": {"log_session": 0.96}, "sport": {GYM_SPORT_ID: 0.98}},
            )
        if decision_id == "machine_pick":
            options = [
                opt["const"]
                for opt in output_type.model_json_schema()["properties"]["machine"]["anyOf"]
            ]
            pick = options[0] if options and options[0] != "new" else "new"
            return DecisionResult(
                output=output_type.model_validate({"machine": pick}),
                outcome=LlmCallOutcome.SUCCESS,
                probabilities={"machine": {pick: 0.95}},
            )
        if decision_id == "exercise_shortlist":
            options = [
                opt["const"]
                for opt in output_type.model_json_schema()["properties"]["exercise"]["anyOf"]
            ]
            pick = next((opt for opt in options if opt != "none"), "none")
            return DecisionResult(
                output=output_type.model_validate({"exercise": pick}),
                outcome=LlmCallOutcome.SUCCESS,
                probabilities={"exercise": {pick: 0.95}},
            )
        raise AssertionError(f"Unexpected decision_id in e2e fake gateway: {decision_id}")


@dataclass
class _FlowBrowserApp:
    page: Page
    recorded_images: list[tuple[str, int]]
    called_decisions: list[str]
    advance_clock: Callable[[timedelta], None]
    fetch_machines: Callable[[], list[tuple[UUID, str]]]
    fetch_entries: Callable[[], list[tuple[UUID | None, UUID | None, str]]]
    seed_other_machine_session: Callable[[], None]


def _serve_through_test_client(page: Page, client: TestClient) -> None:
    def serve(route: Route, request: Request) -> None:
        url_path = request.url.removeprefix(_ORIGIN)
        if url_path.startswith("/static/"):
            file = _STATIC / url_path.removeprefix("/static/")
            if file.is_file():
                route.fulfill(path=file, content_type=_TYPES.get(file.suffix, "text/plain"))
                return
            try:
                route.fulfill(response=route.fetch(url=f"{BASE_URL}{url_path}"))
            except Exception:
                route.fulfill(
                    status=200, body="", content_type=_TYPES.get(file.suffix, "text/plain")
                )
            return
        headers = {k: v for k, v in request.headers.items() if k.lower() != "host"}
        body = request.post_data_buffer or b""
        resp = client.request(request.method, url_path, headers=headers, content=body or None)
        route.fulfill(
            status=resp.status_code,
            body=resp.content,
            headers={k: v for k, v in resp.headers.items() if k.lower() != "content-length"},
        )

    page.route(f"{_ORIGIN}/**", serve)


@dataclass
class _FlowState:
    user: User | None = None
    exercise_id: UUID = field(default_factory=uuid4)


@pytest.fixture
def machine_flow_app(page: Page) -> Iterator[_FlowBrowserApp]:
    """Real PostgreSQL repositories + real machine photo/resolution/history/progress + fakes for
    `LlmGatewayPort` and `DecisionGatewayPort`."""
    settings = Settings()
    engine = build_engine(str(settings.database_url))
    factory: Callable[[], AsyncSession] = build_session_factory(engine)
    clock = _SteppingClock()
    gateway = _FakeLlmGateway(clock=clock)
    decisions = _FakeDecisionGateway()
    state = _FlowState()
    session_id = uuid4()
    csrf = generate_csrf_token(session_id, _SECRET)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        suffix = uuid4().hex[:8]
        user = await SqlAlchemyUsersRepository(factory).create(
            NewUser(
                sub=f"e2e-machine-flow-{suffix}",
                email=f"e2e-machine-flow-{suffix}@example.com",
                name="Ada Lovelace",
                locale="en",
                status=UserStatus.ACTIVE,
            )
        )
        onboarding = SqlAlchemyOnboardingRepository(factory)
        await onboarding.replace_sports(user.id, [GYM_SPORT_ID])
        await onboarding.set_onboarded_at(user.id, clock.now())
        async with factory() as db:
            db.add(
                ExerciseOrm(
                    id=state.exercise_id,
                    sport_id=GYM_SPORT_ID,
                    owner_user_id=user.id,
                    source="custom",
                    name=_EXERCISE_NAME,
                    default_measure="load_reps",
                    equipment="smith machine",
                )
            )
            await db.commit()
        state.user = user
        try:
            yield
        finally:
            async with factory() as db:
                await db.execute(delete(UserOrm).where(UserOrm.id == user.id))
                await db.commit()
            await engine.dispose()

    app = FastAPI(lifespan=lifespan)
    sports = default_sport_registry()
    stores = build_activity_stores(sports, clock=clock)
    registry = build_prompt_registry(_PROMPTS_ROOT, sports)
    conversation = LlmConversation(
        registry=registry,
        gateway=gateway,
        sports=sports,
        router_model=settings.router_model,
        chitchat_model=settings.chitchat_model,
        extract_model=settings.extract_model,
        answer_model=settings.answer_model,
        history_turns=settings.chat_history_turns,
    )
    machines = SqlAlchemyMachineRepository(factory)
    exercises_repo = SqlAlchemyExerciseRepository(factory)
    shortlist_size = min(settings.exercise_shortlist_size, settings.max_clarification_options - 1)
    gym_exercises = ResolveExercises(
        exercises_repo,
        JevExercisePicker(decisions, threshold=settings.exercise_pick_threshold),
        question=conversation.exercise_question,
        limits=ResolutionLimits(
            near_match=settings.exercise_near_match_threshold,
            candidate_floor=settings.exercise_candidate_floor,
            shortlist_size=shortlist_size,
            machine_match_threshold=settings.machine_match_threshold,
        ),
        machines=machines,
    )
    machine_reader = LlmMachineReader(
        registry=registry,
        gateway=gateway,
        call=MachineReadCall(
            model=settings.machine_read_model,
            provider=settings.machine_read_provider_preferences,
            reasoning_effort=settings.machine_read_reasoning_effort,
            timeout_seconds=settings.machine_read_call_timeout_seconds,
        ),
    )
    machine_resolver = ResolveMachine(
        machines=machines,
        machine_picker=JevMachinePicker(decisions, threshold=settings.machine_pick_threshold),
        exercises=gym_exercises,
        machine_question=conversation.machine_question,
        not_a_machine_question=conversation.not_a_machine_question,
        limits=MachineResolutionLimits(
            match_threshold=settings.machine_match_threshold, shortlist_size=shortlist_size
        ),
    )
    chat_repo = SqlAlchemyChatRepository(factory)
    conversations = SqlAlchemyConversationRepository(
        factory, clock=clock, retention_days=settings.conversation_retention_days
    )
    onboarding = SqlAlchemyOnboardingRepository(factory)
    replies = ReplyServices(
        chat=chat_repo,
        conversations=conversations,
        drafts=SqlAlchemySessionDraftRepository(factory, sports, stores=stores),
        clarifications=SqlAlchemyClarificationRepository(factory),
        sessions=SqlAlchemyTrainingSessionRepository(factory, stores=stores),
        sports=sports,
        profile=onboarding,
        conversation=conversation,
        fast_router=JevFastRouter(
            decisions,
            thresholds=RouterFastThresholds(
                multi_request=settings.router_fast_multi_request_threshold,
                intent=settings.router_fast_intent_threshold,
                sport=settings.router_fast_sport_threshold,
                plausible_floor=settings.router_fast_plausible_sport_floor,
                sport_question=settings.router_fast_sport_question_threshold,
            ),
            sport_questions=default_sport_registry().sure_log_questions(),
        ),
        safety_screen=JevSafetyScreen(decisions, threshold=settings.safety_screen_pain_threshold),
        question_sport=JevQuestionSport(
            decisions,
            threshold=settings.question_sport_threshold,
            plan_threshold=settings.question_plan_threshold,
            plan_floor=settings.question_plan_floor,
        ),
        clock=clock,
        history_turns=settings.chat_history_turns,
        merge_window=timedelta(minutes=settings.session_merge_window_min),
        max_clarification_options=settings.max_clarification_options,
        recent_sessions=settings.extract_recent_sessions,
        settlers={GYM_SPORT_ID: gym_exercises},
        band_orders={GYM_SPORT_ID: SqlAlchemyBandOrder(factory)},
        pending_photos=PendingPhotoStore(clock=clock),
        machine_reader=machine_reader,
        machine_resolver=machine_resolver,
    )
    templates = build_templates()
    app.include_router(
        build_chat_router(
            templates,
            chat=chat_repo,
            replies=replies,
            sports=sports,
            retention_days=settings.conversation_retention_days,
            machine_photos=MachinePhotos(
                conversations=conversations,
                profile=onboarding,
                limit=MachinePhotoDailyLimit(limit=settings.machine_photo_daily_limit, clock=clock),
                reencoder=PillowPhotoReencoder(),
                max_bytes=settings.machine_photo_max_bytes,
            ),
            machines=machines,
            machine_context=machines,
        )
    )
    gym_sessions = SqlAlchemyGymSessionReader(factory)
    session_history = GymSessionHistory(gym_sessions)
    app.include_router(
        build_history_router(
            templates,
            sports=sports,
            history=SessionHistory(
                session_history,
                SqlAlchemyRideSessionReader(factory),
                SqlAlchemyClimbingSessionReader(factory),
            ),
            editing=SessionEdit(
                GymSessionEdit(
                    gym_sessions,
                    SqlAlchemySessionEditor(factory, stores=stores, clock=clock),
                )
            ),
            deleting=GymSessionDelete(SqlAlchemySessionDeleter(factory, clock=clock)),
        )
    )
    app.include_router(
        build_exercise_progress_router(
            templates,
            progress=ExerciseProgress(
                session_history,
                ExerciseTrainingHistory(exercises_repo, SqlAlchemyExerciseHistory(factory)),
                SqlAlchemyBandOrder(factory),
            ),
        )
    )
    app.add_middleware(CsrfMiddleware, secret_key=_SECRET, templates=templates)

    @app.middleware("http")
    async def _inject_user_and_csrf(request: Any, call_next: Any) -> Any:
        assert state.user is not None
        request.state.user = state.user
        request.state.csrf_token = csrf
        return await call_next(request)

    with TestClient(app) as client:
        client.cookies.set("session_id", str(session_id))
        assert client.portal is not None
        portal = client.portal

        async def _fetch_machines() -> list[tuple[UUID, str]]:
            assert state.user is not None
            async with factory() as db:
                rows = await db.execute(
                    select(AthleteMachineOrm.id, AthleteMachineOrm.label).where(
                        AthleteMachineOrm.user_id == state.user.id
                    )
                )
                return list(rows)

        async def _fetch_entries() -> list[tuple[UUID | None, UUID | None, str]]:
            assert state.user is not None
            async with factory() as db:
                rows = await db.execute(
                    select(
                        GymExerciseEntryOrm.athlete_machine_id,
                        GymExerciseEntryOrm.exercise_id,
                        GymExerciseEntryOrm.name_as_typed,
                    ).where(GymExerciseEntryOrm.user_id == state.user.id)
                )
                return list(rows)

        async def _seed_other_machine_session() -> None:
            assert state.user is not None
            logged_at = clock.now() - timedelta(days=7)
            day = logged_at.astimezone(ZoneInfo("Europe/Warsaw")).date()
            other_machine_id = uuid4()
            sess_id, src_id, entry_id = uuid4(), uuid4(), uuid4()
            async with factory() as db:
                db.add(
                    AthleteMachineOrm(
                        id=other_machine_id,
                        user_id=state.user.id,
                        label=_OTHER_MACHINE_LABEL,
                        kind="smith machine",
                        brand="Technogym",
                        created_at=logged_at,
                        updated_at=logged_at,
                        last_used_at=logged_at,
                    )
                )
                db.add(
                    TrainingSessionOrm(
                        id=sess_id,
                        user_id=state.user.id,
                        sport_id=GYM_SPORT_ID,
                        occurred_on=day,
                        timezone="Europe/Warsaw",
                        payload={},
                        payload_version=2,
                        created_at=logged_at,
                        updated_at=logged_at,
                    )
                )
                await db.flush()
                db.add(
                    TrainingSessionSourceOrm(
                        id=src_id,
                        user_id=state.user.id,
                        session_id=sess_id,
                        raw_text="3x8 80",
                        source="chat",
                        logged_at=logged_at,
                    )
                )
                await db.flush()
                db.add(
                    GymExerciseEntryOrm(
                        id=entry_id,
                        user_id=state.user.id,
                        session_id=sess_id,
                        source_id=src_id,
                        position=1,
                        exercise_id=state.exercise_id,
                        athlete_machine_id=other_machine_id,
                        name_as_typed=_EXERCISE_NAME,
                        measure="load_reps",
                    )
                )
                await db.flush()
                for set_no in range(1, 4):
                    db.add(
                        GymSetOrm(
                            user_id=state.user.id,
                            entry_id=entry_id,
                            set_no=set_no,
                            reps=8,
                            load_kg=Decimal("80"),
                            load_original="80 kg",
                        )
                    )
                await db.commit()

        _serve_through_test_client(page, client)
        page.goto(f"{_ORIGIN}/c/new")
        yield _FlowBrowserApp(
            page=page,
            recorded_images=gateway.recorded_images,
            called_decisions=decisions.called_decisions,
            advance_clock=clock.advance,
            fetch_machines=lambda: portal.call(_fetch_machines),
            fetch_entries=lambda: portal.call(_fetch_entries),
            seed_other_machine_session=lambda: portal.call(_seed_other_machine_session),
        )


def _upload_smoke_photo(page: Page, *, text: str | None = None) -> None:
    if text is not None:
        page.locator("[data-chat-input]").fill(text)
    page.locator("[data-photo-input]").set_input_files(
        {
            "name": "matrix-smith-machine.jpg",
            "mimeType": "image/jpeg",
            "buffer": _SMOKE_PHOTO.read_bytes(),
        }
    )


def test_machine_photo_first_draft_shows_chip_and_confirm_saves(
    machine_flow_app: _FlowBrowserApp,
) -> None:
    page = machine_flow_app.page
    _upload_smoke_photo(page, text="3x10 60")

    expect(page.locator("#chat-history")).to_contain_text("Photo of a machine")
    draft = page.get_by_role("article", name="Draft session")
    expect(draft).to_contain_text(_EXERCISE_NAME)
    expect(draft).to_contain_text("60 kg")
    chip = page.locator("[data-machine-label]")
    expect(chip).to_have_value(_MACHINE_LABEL)
    expect(chip).to_be_editable()
    assert len(machine_flow_app.recorded_images) == 1
    media_type, byte_count = machine_flow_app.recorded_images[0]
    assert media_type == "image/jpeg"
    assert byte_count > 0

    draft.get_by_role("button", name="Confirm").click()
    expect(page.locator("[data-confirmed-draft]")).to_be_visible()

    saved_machines = machine_flow_app.fetch_machines()
    assert len(saved_machines) == 1
    machine_id, label = saved_machines[0]
    assert label == _MACHINE_LABEL

    saved_entries = machine_flow_app.fetch_entries()
    assert len(saved_entries) == 1
    assert saved_entries[0][0] == machine_id
    assert saved_entries[0][1] is not None


def test_machine_photo_second_upload_recognises_saved_machine_without_choice_card(
    machine_flow_app: _FlowBrowserApp,
) -> None:
    page = machine_flow_app.page
    _upload_smoke_photo(page, text="3x10 60")
    expect(page.locator("[data-machine-label]")).to_have_value(_MACHINE_LABEL)
    page.get_by_role("article", name="Draft session").get_by_role("button", name="Confirm").click()
    expect(page.locator("[data-confirmed-draft]")).to_be_visible()

    machine_flow_app.advance_clock(timedelta(days=1))
    page.goto(f"{_ORIGIN}/c/new")
    _upload_smoke_photo(page, text="3x10 65")

    expect(page.locator("#chat-history")).to_contain_text("Photo of a machine")
    expect(page.locator("[data-machine-label]")).to_have_value(_MACHINE_LABEL)
    expect(page.locator("[data-choice-option]")).to_have_count(0)
    expect(page.locator("[data-machine-chip]")).to_contain_text("Last time on this machine")
    assert "machine_pick" in machine_flow_app.called_decisions


def test_machine_photo_progress_opened_from_entry_shows_machine_series(
    machine_flow_app: _FlowBrowserApp,
) -> None:
    page = machine_flow_app.page
    _upload_smoke_photo(page, text="3x10 60")
    expect(page.locator("[data-machine-label]")).to_have_value(_MACHINE_LABEL)
    page.get_by_role("article", name="Draft session").get_by_role("button", name="Confirm").click()
    expect(page.locator("[data-confirmed-draft]")).to_be_visible()

    machine_flow_app.seed_other_machine_session()
    page.goto(f"{_ORIGIN}/history")
    page.get_by_role("link", name=re.compile(r"Fri\s*2\s*Oct")).first.click()
    session_region = page.get_by_role("region", name="Saved session")
    expect(session_region).to_be_visible()
    session_region.get_by_role("link", name=re.compile(_EXERCISE_NAME)).click()

    expect(page.get_by_role("heading", level=1, name=_EXERCISE_NAME)).to_be_visible()
    machine_nav = page.get_by_role("navigation", name="Machine")
    expect(machine_nav.get_by_role("link", name=_MACHINE_LABEL)).to_have_attribute(
        "aria-pressed", "true"
    )
    expect(machine_nav.get_by_role("link", name=_OTHER_MACHINE_LABEL)).to_have_attribute(
        "aria-pressed", "false"
    )
    expect(machine_nav.get_by_role("link", name="All machines")).to_have_attribute(
        "aria-pressed", "false"
    )

    payload = page.locator("#progress-chart").get_attribute("data-chart")
    assert payload is not None
    chart = json.loads(payload)
    assert chart["values"] == [60.0]
    assert chart["labels"] == ["2 Oct"]

    table = page.get_by_role("table", name="Sessions with this exercise")
    expect(table.get_by_role("row")).to_have_count(2)
    expect(table).to_contain_text("60 kg")
    expect(table).not_to_contain_text("80 kg")

    machine_nav.get_by_role("link", name="All machines").click()
    expect(
        page.get_by_role("table", name="Sessions with this exercise").get_by_role("row")
    ).to_have_count(3)
    expect(page.get_by_role("table", name="Sessions with this exercise")).to_contain_text("80 kg")


def test_machine_photo_text_file_shows_error_state(machine_flow_app: _FlowBrowserApp) -> None:
    page = machine_flow_app.page
    page.locator("[data-photo-input]").set_input_files(
        {"name": "notes.txt", "mimeType": "text/plain", "buffer": b"not a photo"}
    )

    alert = page.locator('[data-photo-error="415"]')
    expect(alert).to_be_visible()
    expect(alert).to_have_attribute("role", "alert")
    expect(alert).to_contain_text("Wrong file type")
    expect(alert).to_contain_text("Use a JPEG, PNG or WebP photo.")
    expect(page.locator("[data-photo-message]")).to_have_count(0)
