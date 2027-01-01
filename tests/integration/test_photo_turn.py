"""Machine photo chat turns end to end on PostgreSQL (PRD-0014 B47-B50, B16, ADR-0008,
ADR-0037, #686): `POST /c/{conversation_id}/photos` saves a text-only user message, stashes the
re-encoded photo in `PendingPhotoStore`, and streams the reply over `GET /messages/{id}/reply`
through the real gateways, prompt templates, Jev decision sets, and SQLAlchemy repositories."""

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import PostgresDsn, SecretStr
from pydantic_ai import (
    BinaryContent,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    UserPromptPart,
)
from pydantic_ai.models import Model
from pydantic_ai.models import decision as decision_models
from pydantic_ai.models.decision import (
    ChoiceAnswer,
    ChoiceQuestion,
    DecisionAnswer,
    DecisionModel,
    DecisionModelSettings,
    DecisionRequest,
    DecisionResponse,
    NoulAnswer,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RequestUsage
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.types import ASGIApp, Receive, Scope, Send

from ai_trainer.adapters.chat_repository import SqlAlchemyChatRepository
from ai_trainer.adapters.clarification_repository import SqlAlchemyClarificationRepository
from ai_trainer.adapters.conversation_repository import SqlAlchemyConversationRepository
from ai_trainer.adapters.exercise_history import SqlAlchemyExerciseHistory
from ai_trainer.adapters.exercise_repository import SqlAlchemyExerciseRepository
from ai_trainer.adapters.llm_calls_repository import SqlAlchemyLlmCallsRepository
from ai_trainer.adapters.machine_repository import SqlAlchemyMachineRepository
from ai_trainer.adapters.onboarding_repository import SqlAlchemyOnboardingRepository
from ai_trainer.adapters.pillow_photos import PillowPhotoReencoder
from ai_trainer.adapters.session_draft_repository import SqlAlchemySessionDraftRepository
from ai_trainer.adapters.training_session_repository import SqlAlchemyTrainingSessionRepository
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.application.chat import PHOTO_MESSAGE_LABEL
from ai_trainer.application.exercise_catalogue import import_catalogue
from ai_trainer.application.exercise_lookup import ExerciseFinder
from ai_trainer.application.exercise_resolution import ResolutionLimits, ResolveExercises
from ai_trainer.application.knowledge_search import KnowledgeSearch
from ai_trainer.application.machine_photos import (
    MachinePhotoDailyLimit,
    MachinePhotos,
    PendingPhotoStore,
)
from ai_trainer.application.machine_resolution import MachineResolutionLimits, ResolveMachine
from ai_trainer.application.reply import ReplyServices
from ai_trainer.application.training_history import ExerciseTrainingHistory, TrainingHistory
from ai_trainer.domain.chat import ChatMessage, ChatRole
from ai_trainer.domain.clarification import EXERCISE_PURPOSE, SAME_SESSION_PURPOSE, SPORT_PURPOSE
from ai_trainer.domain.exercises import ExerciseMeasure
from ai_trainer.domain.llm_calls import LlmCall, NewLlmCall
from ai_trainer.domain.sports.gym.machines import MachineReading
from ai_trainer.domain.sports.gym.payload import GymPayload, first_given
from ai_trainer.domain.training import SessionDraft
from ai_trainer.domain.users import NewUser, User, UserStatus
from ai_trainer.llm.conversation import LlmConversation, build_prompt_registry
from ai_trainer.llm.debug_log import LlmDebugLog
from ai_trainer.llm.decision_gateway import OpenRouterDecisionGateway
from ai_trainer.llm.exercise_shortlist import JevExercisePicker
from ai_trainer.llm.gateway import OpenRouterGateway
from ai_trainer.llm.machine_pick import JevMachinePicker
from ai_trainer.llm.machine_read import LlmMachineReader, MachineReadCall
from ai_trainer.llm.question_sport import JevQuestionSport
from ai_trainer.llm.router_fast import JevFastRouter, RouterFastThresholds
from ai_trainer.llm.safety_screen import JevSafetyScreen
from ai_trainer.main import build_activity_stores
from ai_trainer.mcp.citations import cited_sources
from ai_trainer.mcp.server import build_mcp_server
from ai_trainer.mcp.toolset import build_toolset
from ai_trainer.settings import Settings
from ai_trainer.web.chat import build_chat_router
from ai_trainer.web.templating import build_templates
from tests.chat_support import FROZEN_NOW, sign_in_as, sports_with_rowing
from tests.exercise_support import sample_source
from tests.mcp_support import EMBEDDING_MODEL, FixedPassages, QueryEmbeddings

SessionFactory = Callable[[], AsyncSession]
_PROMPTS_ROOT = Path(__file__).parents[2] / "src" / "ai_trainer" / "llm" / "prompts"
_PHOTOS = Path(__file__).resolve().parents[1] / "fixtures" / "photos"
_JEV_SNAPSHOT = "typesafe/jev-1.13-20260917"
_HTMX = {"HX-Request": "true"}

_LEG_PRESS_READING = MachineReading(
    is_machine=True,
    kind="leg press",
    brand="Technogym",
    model="Selection 900",
    description="45-degree seated leg press machine",
    likely_exercises=["sled 45° leg press", "Leg press"],
)


class _SteppingClock:
    def __init__(self, current: datetime = FROZEN_NOW) -> None:
        self.current = current

    def now(self) -> datetime:
        return self.current


class _FakeJev(DecisionModel[None]):
    """Handles all Jev decision sets cleanly without touching the network."""

    max_choice_options = 255
    max_score_levels = 10

    def __init__(
        self, *, pick_first_exercise: bool = True, pick_saved_machine: bool = False
    ) -> None:
        super().__init__()
        self.pick_first_exercise = pick_first_exercise
        self.pick_saved_machine = pick_saved_machine
        self.calls: list[list[str]] = []

    @property
    def model_name(self) -> str:
        return _JEV_SNAPSHOT

    @property
    def system(self) -> str:
        return "fake"

    @property
    def base_url(self) -> str:
        return "https://jev.invalid"

    async def decide(
        self, request: DecisionRequest, model_settings: DecisionModelSettings
    ) -> DecisionResponse:
        keys = sorted(request.questions)
        self.calls.append(keys)
        answers: dict[str, DecisionAnswer] = {}
        if "pain" in request.questions:
            answers["pain"] = NoulAnswer(noul=0.04)
        elif "multi_request" in request.questions:
            answers["multi_request"] = NoulAnswer(noul=0.92)
            for name, q in request.questions.items():
                if isinstance(q, ChoiceQuestion):
                    opts = list(q.criteria)
                    answers[name] = ChoiceAnswer(
                        choice=opts[0],
                        confidence=0.4,
                        probabilities={o: 1.0 / len(opts) for o in opts},
                    )
        elif "sport" in request.questions:
            q = request.questions["sport"]
            assert isinstance(q, ChoiceQuestion)
            opts = list(q.criteria)
            answers["sport"] = ChoiceAnswer(
                choice="none",
                confidence=0.4,
                probabilities={o: 1.0 / len(opts) for o in opts},
            )
        elif "machine" in request.questions:
            q = request.questions["machine"]
            assert isinstance(q, ChoiceQuestion)
            opts = list(q.criteria)
            pick = (
                opts[0]
                if self.pick_saved_machine and opts
                else ("new" if "new" in opts else opts[0])
            )
            answers["machine"] = ChoiceAnswer(
                choice=pick,
                confidence=0.95,
                probabilities={o: 0.95 if o == pick else 0.05 for o in opts},
            )
        elif "exercise" in request.questions:
            q = request.questions["exercise"]
            assert isinstance(q, ChoiceQuestion)
            opts = list(q.criteria)
            pick = opts[0]
            conf = 0.95 if self.pick_first_exercise else 0.4
            rest = (1.0 - conf) / max(len(opts) - 1, 1)
            answers["exercise"] = ChoiceAnswer(
                choice=pick,
                confidence=conf,
                probabilities={o: conf if o == pick else rest for o in opts},
            )
        return DecisionResponse(
            answers=answers, model_name=_JEV_SNAPSHOT, usage=RequestUsage(input_tokens=100)
        )


@pytest.fixture(autouse=True)
def _allow_fake_decision_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(decision_models, "check_allow_model_requests", lambda: None)


def _refuse(request: httpx2.Request) -> httpx2.Response:
    raise AssertionError(f"test reached network: {request.url}")


class _OneWriteAtATime:
    def __init__(self, calls: SqlAlchemyLlmCallsRepository) -> None:
        self._calls = calls
        self._locks: dict[asyncio.AbstractEventLoop, asyncio.Lock] = {}

    async def record(self, call: NewLlmCall) -> LlmCall:
        async with self._locks.setdefault(asyncio.get_running_loop(), asyncio.Lock()):
            return await self._calls.record(call)

    async def list_for_user(self, user_id: UUID) -> list[LlmCall]:
        return await self._calls.list_for_user(user_id)


@dataclass
class _ScriptedModel:
    """Records every prompt and BinaryContent seen by templates, and scripts responses."""

    machine_readings: list[MachineReading | Exception] = field(
        default_factory=lambda: [_LEG_PRESS_READING]
    )
    extractions: list[dict[str, Any] | Exception] = field(default_factory=list)
    router_intents: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    answer_chunks: list[str] = field(
        default_factory=lambda: ["Adjust the seat, ", "then press with control."]
    )
    machine_read_calls: int = 0
    seen_images: list[tuple[str, int]] = field(default_factory=list)
    seen_prompts: list[tuple[str, str]] = field(default_factory=list)
    extract_prompts: list[str] = field(default_factory=list)
    answer_prompts: list[str] = field(default_factory=list)
    router_prompts: list[str] = field(default_factory=list)

    def handle(self, messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        request = messages[-1]
        assert isinstance(request, ModelRequest)
        part = request.parts[-1]
        assert isinstance(part, UserPromptPart)
        instructions = str(request.instructions)

        if not isinstance(part.content, str):
            for item in part.content:
                if isinstance(item, BinaryContent):
                    self.seen_images.append((item.media_type, len(item.data)))
            call = self.machine_read_calls
            self.machine_read_calls += 1
            scripted = self.machine_readings[min(call, len(self.machine_readings) - 1)]
            if isinstance(scripted, Exception):
                raise scripted
            tool = next(t.name for t in info.output_tools)
            return ModelResponse(
                parts=[ToolCallPart(tool, scripted.model_dump(mode="json"))],
                provider_details={"cost": 0.0001},
            )

        assert isinstance(part.content, str)
        text_prompt = part.content
        self.seen_prompts.append((instructions[:40], text_prompt))

        if "turn the athlete's gym log into structured data" in instructions:
            call = len(self.extract_prompts)
            self.extract_prompts.append(text_prompt)
            outcome = self.extractions[min(call, len(self.extractions) - 1)]
            if isinstance(outcome, Exception):
                raise outcome
            tool = next(
                (t.name for t in info.output_tools if "Extraction" in t.name),
                info.output_tools[0].name,
            )
            return ModelResponse(
                parts=[ToolCallPart(tool, json.dumps(outcome))],
                provider_details={"cost": 0.0001},
            )

        self.router_prompts.append(text_prompt)
        intents = self.router_intents.get(
            text_prompt,
            [{"kind": "log_session", "sport": "gym", "confidence": 0.95, "span": text_prompt}],
        )
        return ModelResponse(
            parts=[TextPart(json.dumps({"intents": intents}))],
            provider_details={"cost": 0.0001},
        )

    async def stream(self, messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[str]:
        request = messages[-1]
        assert isinstance(request, ModelRequest)
        part = request.parts[-1]
        assert isinstance(part, UserPromptPart)
        assert isinstance(part.content, str)
        self.answer_prompts.append(part.content)
        for chunk in self.answer_chunks:
            yield chunk


class _ModelOverride:
    def __init__(
        self,
        app: ASGIApp,
        *,
        gateways: tuple[OpenRouterGateway, OpenRouterDecisionGateway],
        model: Model,
        jev: _FakeJev,
    ) -> None:
        self.app, self.gateways, self.model, self.jev = app, gateways, model, jev

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        gateway, decisions = self.gateways
        with (
            gateway.agent.override(model=self.model),
            gateway.tool_agent.override(model=self.model),
            decisions.agent.override(model=self.jev),
        ):
            await self.app(scope, receive, send)


async def _user(factory: SessionFactory, sub: str, *, sports: list[str]) -> User:
    user = await SqlAlchemyUsersRepository(factory).create(
        NewUser(
            sub=f"{sub}-{uuid4().hex[:8]}",
            email=f"{sub}-{uuid4().hex[:8]}@example.com",
            name="Ada",
            locale="en",
            status=UserStatus.ACTIVE,
        )
    )
    await SqlAlchemyOnboardingRepository(factory).replace_sports(user.id, sports)
    return user


@dataclass
class _Harness:
    client: TestClient
    user: User
    conversation_id: UUID
    chat: SqlAlchemyChatRepository
    drafts: SqlAlchemySessionDraftRepository
    clarifications: SqlAlchemyClarificationRepository
    sessions: SqlAlchemyTrainingSessionRepository
    calls: SqlAlchemyLlmCallsRepository
    machines: SqlAlchemyMachineRepository
    exercises: SqlAlchemyExerciseRepository
    pending_photos: PendingPhotoStore
    model: _ScriptedModel
    jev: _FakeJev
    clock: _SteppingClock
    debug_log_dir: Path | None = None


async def _harness(
    factory: SessionFactory,
    sub: str,
    *,
    sports: list[str] | None = None,
    scripted: _ScriptedModel | None = None,
    clock: _SteppingClock | None = None,
    pick_first_exercise: bool = True,
    pick_saved_machine: bool = False,
    debug_log_dir: Path | None = None,
) -> _Harness:
    exercises_repo = SqlAlchemyExerciseRepository(factory)
    await import_catalogue(source=sample_source(), exercises=exercises_repo)
    user = await _user(factory, sub, sports=sports or ["gym"])
    active_clock = clock or _SteppingClock()
    settings = Settings(
        _env_file=None,
        database_url=PostgresDsn("postgresql+psycopg://u:p@localhost:5432/db"),
        openrouter_api_key=SecretStr("test-key"),
        eval_judge_model="test/judge-model",
        llm_call_timeout_seconds=30.0,
        decision_call_timeout_seconds=30.0,
    )
    raw_calls = SqlAlchemyLlmCallsRepository(factory)
    llm_calls = _OneWriteAtATime(raw_calls)
    registry = build_prompt_registry(_PROMPTS_ROOT, sports_with_rowing())
    sessions = SqlAlchemyTrainingSessionRepository(
        factory, stores=build_activity_stores(sports_with_rowing(), clock=active_clock)
    )
    mcp_server = build_mcp_server(
        TrainingHistory(sessions, sports_with_rowing(), sessions),
        ExerciseFinder(
            exercises_repo,
            ResolutionLimits(near_match=0.75, candidate_floor=0.25, shortlist_size=4),
            SqlAlchemyExerciseHistory(factory),
        ),
        ExerciseTrainingHistory(exercises_repo, SqlAlchemyExerciseHistory(factory)),
        knowledge=KnowledgeSearch(
            embeddings=QueryEmbeddings(),
            repository=FixedPassages([]),
            sports=sports_with_rowing(),
            embedding_model=EMBEDDING_MODEL,
            depth=3,
        ),
    )
    debug_log = LlmDebugLog(debug_log_dir, active_clock) if debug_log_dir is not None else None
    gateway = OpenRouterGateway(
        settings,
        llm_calls,
        debug_log=debug_log,
        toolset=build_toolset(mcp_server),
        citations=cited_sources,
        registry=registry,
    )
    decisions = OpenRouterDecisionGateway(
        settings,
        llm_calls,
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(_refuse)),
    )
    conversation = LlmConversation(
        registry=registry,
        gateway=gateway,
        sports=sports_with_rowing(),
        router_model=settings.router_model,
        chitchat_model=settings.chitchat_model,
        answer_model=settings.answer_model,
        extract_model=settings.extract_model,
        history_turns=settings.chat_history_turns,
    )
    machines_repo = SqlAlchemyMachineRepository(factory)
    gym_exercises = ResolveExercises(
        exercises_repo,
        JevExercisePicker(decisions, threshold=settings.exercise_pick_threshold),
        question=conversation.exercise_question,
        limits=ResolutionLimits(near_match=0.75, candidate_floor=0.25, shortlist_size=4),
        machines=machines_repo,
    )
    machine_resolver = ResolveMachine(
        machines=machines_repo,
        machine_picker=JevMachinePicker(decisions, threshold=settings.machine_pick_threshold),
        exercises=gym_exercises,
        machine_question=conversation.machine_question,
        not_a_machine_question=conversation.not_a_machine_question,
        limits=MachineResolutionLimits(match_threshold=0.25, shortlist_size=4),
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
    chat = SqlAlchemyChatRepository(factory)
    conversations = SqlAlchemyConversationRepository(factory, clock=active_clock, retention_days=14)
    all_sports = sports_with_rowing()
    drafts = SqlAlchemySessionDraftRepository(
        factory, all_sports, stores=build_activity_stores(all_sports, clock=active_clock)
    )
    clarifications = SqlAlchemyClarificationRepository(factory)
    pending_photos = PendingPhotoStore(clock=active_clock)
    replies = ReplyServices(
        chat=chat,
        conversations=conversations,
        drafts=drafts,
        clarifications=clarifications,
        sessions=sessions,
        sports=sports_with_rowing(),
        profile=SqlAlchemyOnboardingRepository(factory),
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
            sport_questions=sports_with_rowing().sure_log_questions(),
        ),
        safety_screen=JevSafetyScreen(decisions, threshold=settings.safety_screen_pain_threshold),
        question_sport=JevQuestionSport(
            decisions,
            threshold=settings.question_sport_threshold,
            plan_threshold=settings.question_plan_threshold,
            plan_floor=settings.question_plan_floor,
        ),
        clock=active_clock,
        history_turns=settings.chat_history_turns,
        merge_window=timedelta(minutes=settings.session_merge_window_min),
        max_clarification_options=settings.max_clarification_options,
        recent_sessions=settings.extract_recent_sessions,
        settlers={"gym": gym_exercises},
        pending_photos=pending_photos,
        machine_reader=machine_reader,
        machine_resolver=machine_resolver,
    )
    app = FastAPI()
    app.include_router(
        build_chat_router(
            build_templates(),
            chat=chat,
            replies=replies,
            sports=sports_with_rowing(),
            retention_days=14,
            machine_photos=MachinePhotos(
                conversations=conversations,
                profile=SqlAlchemyOnboardingRepository(factory),
                limit=MachinePhotoDailyLimit(limit=30, clock=active_clock),
                reencoder=PillowPhotoReencoder(),
                max_bytes=1_500_000,
            ),
        )
    )
    sign_in_as(app, user)
    script = scripted or _ScriptedModel()
    jev = _FakeJev(pick_first_exercise=pick_first_exercise, pick_saved_machine=pick_saved_machine)
    app.add_middleware(
        _ModelOverride,
        gateways=(gateway, decisions),
        model=FunctionModel(script.handle, stream_function=script.stream),
        jev=jev,
    )
    conv = await conversations.create(user.id, "Gym session", active_clock.now())
    return _Harness(
        client=TestClient(app),
        user=user,
        conversation_id=conv.id,
        chat=chat,
        drafts=drafts,
        clarifications=clarifications,
        sessions=sessions,
        calls=raw_calls,
        machines=machines_repo,
        exercises=exercises_repo,
        pending_photos=pending_photos,
        model=script,
        jev=jev,
        clock=active_clock,
        debug_log_dir=debug_log_dir,
    )


def _photo_file(name: str = "gps_rotated.jpg") -> dict[str, tuple[str, bytes, str]]:
    return {"photo": (name, (_PHOTOS / name).read_bytes(), "image/jpeg")}


async def _upload_and_reply(h: _Harness, text: str | None = None) -> tuple[ChatMessage, str]:
    data = {"message": text} if text is not None else {}
    post = h.client.post(f"/c/{h.conversation_id}/photos", files=_photo_file(), data=data)
    assert post.status_code == 200
    assert "hx-sse:connect=" in post.text
    messages = await h.chat.list_recent(h.user.id, h.conversation_id, 50)
    user_msg = [m for m in messages if m.role is ChatRole.USER][-1]
    sse = h.client.get(f"/messages/{user_msg.id}/reply")
    assert sse.status_code == 200
    return user_msg, sse.text


async def _send_text_and_reply(h: _Harness, text: str) -> tuple[ChatMessage, str]:
    h.clock.current += timedelta(seconds=1)
    post = h.client.post(
        "/messages",
        data={"message": text, "conversation_id": str(h.conversation_id)},
        headers=_HTMX,
    )
    assert post.status_code == 200
    messages = await h.chat.list_recent(h.user.id, h.conversation_id, 50)
    user_msg = [m for m in messages if m.role is ChatRole.USER][-1]
    sse = h.client.get(f"/messages/{user_msg.id}/reply")
    assert sse.status_code == 200
    return user_msg, sse.text


def _gym_extraction(
    *,
    name: str = "leg press",
    sets: int | None = 3,
    reps: int | None = 10,
    load_kg: float | None = 60,
) -> dict[str, Any]:
    activity: dict[str, Any] = {"name": name}
    if sets is not None:
        activity["sets"] = sets
    if reps is not None:
        activity["reps"] = reps
    if load_kg is not None:
        activity["load"] = {"original": f"{load_kg:g}", "value": load_kg, "unit": "kg"}
    return {
        "occurred_on": "2026-10-02",
        "date_source": "assumed_today",
        "activities": [activity],
    }


async def test_photo_turn_saves_text_only_and_drops_image_bytes(
    db_session_factory: SessionFactory, tmp_path: Path
) -> None:
    """AC 1: saved message and prompt history hold no image bytes; photo is dropped after read."""
    script = _ScriptedModel(
        extractions=[_gym_extraction()],
        router_intents={"thanks": [{"kind": "chitchat", "confidence": 0.95, "span": "thanks"}]},
    )
    h = await _harness(db_session_factory, "photo-ac1", scripted=script, debug_log_dir=tmp_path)

    user_msg, sse = await _upload_and_reply(h, "3x10 60")

    assert f'hx-get="/messages/{user_msg.id}/retry"' not in sse
    assert user_msg.text == f"3x10 60\n{PHOTO_MESSAGE_LABEL}"
    assert h.pending_photos.pop_photo(h.user.id, user_msg.id) is None
    assert h.pending_photos.pop_reading(h.user.id, user_msg.id) is None
    assert len(script.seen_images) == 1
    assert script.seen_images[0][0] == "image/jpeg"

    # Subsequent turn's prompt history holds text reading only, never image bytes.
    await _send_text_and_reply(h, "thanks")
    history = await h.chat.list_recent(h.user.id, h.conversation_id, 50)
    assert any("Technogym Selection 900 leg press" in m.text for m in history)
    for m in history:
        assert "base64" not in m.text
        assert "/9j/" not in m.text

    # Debug log recorded only image metadata, never bytes.
    debug_files = list(tmp_path.glob("*.jsonl"))
    assert debug_files
    debug_text = debug_files[0].read_text()
    assert "/9j/" not in debug_text
    assert "image/jpeg" in debug_text


async def test_photo_turn_with_sets_drafts_machine_and_sets(
    db_session_factory: SessionFactory,
) -> None:
    """AC 2: photo with '3x10 60' drafts sets and machine, saving machine only on confirm."""
    script = _ScriptedModel(
        extractions=[_gym_extraction(name="leg press", sets=3, reps=10, load_kg=60)]
    )
    h = await _harness(db_session_factory, "photo-ac2", scripted=script)

    _, sse = await _upload_and_reply(h, "3x10 60")

    assert "Sled" in sse or "Leg press" in sse or "leg press" in sse.lower()
    drafts = await h.drafts.list_shown(h.user.id, h.conversation_id)
    assert len(drafts) == 1
    draft = drafts[0]
    payload = GymPayload.model_validate(draft.draft.payload)
    [entry] = payload.activities
    assert entry.machine_new is not None
    assert entry.machine_new.brand == "Technogym"
    assert entry.machine_new.model == "Selection 900"
    assert len(entry.sets) == 3
    assert all(s.reps == 10 and s.load is not None and s.load.kg == 60 for s in entry.sets)
    # Invariant 6: no athlete_machines row exists before draft confirm.
    assert await h.machines.label_set(h.user.id) == frozenset()

    confirm = h.client.post(f"/drafts/{draft.id}/confirm")
    assert confirm.status_code == 200
    assert "technogym selection 900 leg press" in await h.machines.label_set(h.user.id)


async def test_photo_turn_question_streams_gym_answer_with_no_draft(
    db_session_factory: SessionFactory,
) -> None:
    """AC 3: 'How do I use this?' with a photo streams a gym.answer reply and creates no draft."""
    question = "How do I use this?"
    script = _ScriptedModel(
        router_intents={
            question: [{"kind": "ask_training_question", "confidence": 0.95, "span": question}]
        },
        answer_chunks=["Set the seat pin, ", "place feet shoulder-width."],
    )
    h = await _harness(db_session_factory, "photo-ac3", scripted=script)

    _, sse = await _upload_and_reply(h, question)

    assert "Set the seat pin," in sse
    assert "place feet shoulder-width." in sse
    assert await h.drafts.list_shown(h.user.id, h.conversation_id) == []
    assert len(script.answer_prompts) == 1
    assert question in script.answer_prompts[0]
    assert "Technogym Selection 900 leg press" in script.answer_prompts[0]
    history = await h.chat.list_recent(h.user.id, h.conversation_id, 50)
    assistant = [m for m in history if m.role is ChatRole.ASSISTANT][-1]
    assert assistant.template_id == "gym.answer"
    assert "Technogym Selection 900 leg press" in assistant.text


async def test_photo_turn_alone_then_sets_fills_single_entry(
    db_session_factory: SessionFactory,
) -> None:
    """AC 4: photo alone makes empty-sets draft; '3x10 60' fills that single entry."""
    script = _ScriptedModel(
        extractions=[_gym_extraction(name="exercise", sets=3, reps=10, load_kg=60)]
    )
    h = await _harness(db_session_factory, "photo-ac4", scripted=script)

    await _upload_and_reply(h, None)
    [initial] = await h.drafts.list_shown(h.user.id, h.conversation_id)
    initial_payload = GymPayload.model_validate(initial.draft.payload)
    assert first_given(initial_payload.activities[0].sets) is None
    assert initial_payload.activities[0].machine_new is not None
    original_exercise_id = initial_payload.activities[0].exercise_id
    original_name = initial_payload.activities[0].name_as_typed

    h.clock.current = FROZEN_NOW + timedelta(minutes=5)
    _, sse = await _send_text_and_reply(h, "3x10 60")

    assert f"hx-target=\"[data-draft-id='{initial.id}']\"" in sse
    assert 'hx-swap="outerHTML"' in sse
    assert "60" in sse
    assert "10" in sse

    drafts = await h.drafts.list_shown(h.user.id, h.conversation_id)
    assert len(drafts) == 1
    updated = drafts[0]
    assert updated.id == initial.id
    updated_payload = GymPayload.model_validate(updated.draft.payload)
    assert len(updated_payload.activities) == 1
    filled = updated_payload.activities[0]
    assert filled.exercise_id == original_exercise_id
    assert filled.name_as_typed == original_name
    assert filled.machine_new == initial_payload.activities[0].machine_new
    assert len(filled.sets) == 3
    assert all(s.reps == 10 and s.load is not None and s.load.kg == 60 for s in filled.sets)


async def test_photo_turn_alone_then_different_exercise_creates_separate_draft(
    db_session_factory: SessionFactory,
) -> None:
    """Negative AC: '3x10 60 bench' after a leg-press photo does not overwrite leg press."""
    script = _ScriptedModel(
        extractions=[_gym_extraction(name="bench", sets=3, reps=10, load_kg=60)]
    )
    h = await _harness(db_session_factory, "photo-diff", scripted=script)

    await _upload_and_reply(h, None)
    h.clock.current = FROZEN_NOW + timedelta(minutes=5)
    await _send_text_and_reply(h, "3x10 60 bench")

    drafts = await h.drafts.list_shown(h.user.id, h.conversation_id)
    assert len(drafts) == 2
    first_payload = GymPayload.model_validate(drafts[0].draft.payload)
    second_payload = GymPayload.model_validate(drafts[1].draft.payload)
    assert first_given(first_payload.activities[0].sets) is None
    assert first_payload.activities[0].machine_new is not None
    assert second_payload.activities[0].name_as_typed == "bench"
    assert len(second_payload.activities[0].sets) == 3


async def test_photo_turn_during_open_session_extends_session(
    db_session_factory: SessionFactory,
) -> None:
    """B16 open session: photo sent within merge_window of a saved gym session extends it."""
    h = await _harness(db_session_factory, "photo-b16")
    prior_time = FROZEN_NOW - timedelta(minutes=10)
    prior_msg = await h.chat.add(
        h.user.id, h.conversation_id, ChatRole.USER, "bench 3x10 60", prior_time
    )
    h.clock.current = prior_time
    earlier = await h.drafts.add(
        h.user.id,
        h.conversation_id,
        prior_msg.id,
        "gym",
        SessionDraft(
            occurred_on=prior_time.date(),
            date_source="assumed_today",
            timezone="Europe/Warsaw",
            payload={
                "sport": "gym",
                "activities": [
                    {
                        "name_as_typed": "barbell bench press",
                        "measure": "load_reps",
                        "sets": [
                            {
                                "reps": 10,
                                "load": {"original": "60", "value": 60, "unit": "kg", "kg": 60},
                            }
                        ],
                    }
                ],
            },
        ),
        payload_version=9,
        created_at=prior_time,
    )
    confirmed = await h.drafts.confirm(h.user.id, earlier.id, confirmed_at=prior_time)
    assert confirmed.session_id is not None

    h.clock.current = FROZEN_NOW
    await _upload_and_reply(h, None)

    drafts = [
        d for d in await h.drafts.list_shown(h.user.id, h.conversation_id) if d.status == "pending"
    ]
    assert len(drafts) == 1
    assert drafts[0].extends is not None
    assert drafts[0].extends.id == confirmed.session_id


async def test_photo_turn_routes_to_gym_without_asking_multi_sport_athlete(
    db_session_factory: SessionFactory,
) -> None:
    """Multi-sport athlete: photo routes straight to gym with no sport choice card."""
    script = _ScriptedModel(
        extractions=[_gym_extraction(name="leg press", sets=3, reps=10, load_kg=60)],
        router_intents={
            "3x10 60": [
                {"kind": "log_session", "sport": "climbing", "confidence": 0.6, "span": "3x10 60"}
            ]
        },
    )
    h = await _harness(
        db_session_factory,
        "photo-multisport",
        sports=["climbing", "gym", "cycling"],
        scripted=script,
    )

    await _upload_and_reply(h, "3x10 60")

    clarifications = await h.clarifications.list_shown(h.user.id, h.conversation_id)
    assert all(c.purpose != SPORT_PURPOSE for c in clarifications)
    drafts = await h.drafts.list_shown(h.user.id, h.conversation_id)
    assert len(drafts) == 1
    assert drafts[0].sport_id == "gym"


async def test_photo_turn_model_failure_shows_retry_row(
    db_session_factory: SessionFactory,
) -> None:
    """AC 5: machine_read failure shows retry row; extract failure caches reading for Retry."""
    # Part 1: machine_read failure shows retry row and drops photo.
    fail_read_script = _ScriptedModel(machine_readings=[RuntimeError("vision down")])
    h1 = await _harness(db_session_factory, "photo-ac5-read", scripted=fail_read_script)
    msg1, sse1 = await _upload_and_reply(h1, None)
    assert f'hx-get="/messages/{msg1.id}/retry"' in sse1
    assert "didn&#39;t come through" in sse1 or "didn't come through" in sse1
    assert await h1.chat.list_replies(h1.user.id, msg1) == []
    assert h1.pending_photos.pop_photo(h1.user.id, msg1.id) is None

    # Part 2: machine_read succeeds, extract fails -> Retry reuses cached reading.
    fail_extract_script = _ScriptedModel(
        machine_readings=[_LEG_PRESS_READING],
        extractions=[
            RuntimeError("extract down"),
            _gym_extraction(name="leg press", sets=3, reps=10, load_kg=60),
        ],
    )
    h2 = await _harness(db_session_factory, "photo-ac5-retry", scripted=fail_extract_script)
    msg2, first_sse = await _upload_and_reply(h2, "3x10 60")
    assert f'hx-get="/messages/{msg2.id}/retry"' in first_sse
    assert fail_extract_script.machine_read_calls == 1

    retry_placeholder = h2.client.get(f"/messages/{msg2.id}/retry", headers=_HTMX)
    assert retry_placeholder.status_code == 200
    retried_sse = h2.client.get(f"/messages/{msg2.id}/reply").text
    assert fail_extract_script.machine_read_calls == 1
    assert f'hx-get="/messages/{msg2.id}/retry"' not in retried_sse
    drafts = await h2.drafts.list_shown(h2.user.id, h2.conversation_id)
    assert len(drafts) == 1


async def test_photo_turn_missing_pending_photo_fails_without_routing_text(
    db_session_factory: SessionFactory,
) -> None:
    """Missing/expired in-memory photo yields ReplyFailed and never routes label text."""
    script = _ScriptedModel()
    h = await _harness(db_session_factory, "photo-missing", scripted=script)
    post = h.client.post(f"/c/{h.conversation_id}/photos", files=_photo_file())
    assert post.status_code == 200
    [user_msg] = await h.chat.list_recent(h.user.id, h.conversation_id, 10)

    # Advance past 60s TTL (simulates expiry, reload, or process restart).
    h.clock.current = FROZEN_NOW + timedelta(seconds=61)
    sse = h.client.get(f"/messages/{user_msg.id}/reply")

    assert sse.status_code == 200
    assert "The photo was lost. Please send it again." in sse.text
    assert f'hx-get="/messages/{user_msg.id}/retry"' not in sse.text
    assert script.router_prompts == []
    assert script.machine_read_calls == 0
    assert h.jev.calls == []
    assert await h.calls.list_for_user(h.user.id) == []


async def test_photo_turn_same_session_then_exercise_preserves_saved_machine_candidates(
    db_session_factory: SessionFactory,
) -> None:
    """When same_session is asked first on a saved machine, answering same_session runs
    ResolveExercises.next_question over that machine's logged exercises (ADR-0037 step 1)."""
    h = await _harness(
        db_session_factory,
        "photo-same-session-step1",
        pick_first_exercise=False,
        pick_saved_machine=True,
    )
    ex_a = await h.exercises.create_custom(
        h.user.id,
        sport_id="gym",
        name="Seated Press Variant A",
        default_measure=ExerciseMeasure.LOAD_REPS,
    )
    ex_b = await h.exercises.create_custom(
        h.user.id,
        sport_id="gym",
        name="Seated Press Variant B",
        default_measure=ExerciseMeasure.LOAD_REPS,
    )
    t1 = FROZEN_NOW - timedelta(hours=3)
    m1 = await h.chat.add(h.user.id, h.conversation_id, ChatRole.USER, "set a", t1)
    d1 = await h.drafts.add(
        h.user.id,
        h.conversation_id,
        m1.id,
        "gym",
        SessionDraft(
            occurred_on=t1.date(),
            date_source="assumed_today",
            timezone="Europe/Warsaw",
            payload={
                "sport": "gym",
                "activities": [
                    {
                        "exercise_id": str(ex_a.id),
                        "name_as_typed": ex_a.name,
                        "measure": "load_reps",
                        "sets": [
                            {
                                "reps": 10,
                                "load": {"original": "50", "value": 50, "unit": "kg", "kg": 50},
                            }
                        ],
                        "machine_new": {
                            "label": "Technogym Selection 900 leg press",
                            "kind": "leg press",
                            "brand": "Technogym",
                            "model": "Selection 900",
                        },
                    }
                ],
            },
        ),
        payload_version=9,
        created_at=t1,
    )
    await h.drafts.confirm(h.user.id, d1.id, confirmed_at=t1)
    [saved_machine] = await h.machines.shortlist(
        h.user.id, "Technogym Selection 900 leg press", threshold=0.1, limit=5
    )

    t2 = FROZEN_NOW - timedelta(hours=2)
    m2 = await h.chat.add(h.user.id, h.conversation_id, ChatRole.USER, "set b", t2)
    d2 = await h.drafts.add(
        h.user.id,
        h.conversation_id,
        m2.id,
        "gym",
        SessionDraft(
            occurred_on=t2.date(),
            date_source="assumed_today",
            timezone="Europe/Warsaw",
            payload={
                "sport": "gym",
                "activities": [
                    {
                        "exercise_id": str(ex_b.id),
                        "name_as_typed": ex_b.name,
                        "measure": "load_reps",
                        "sets": [
                            {
                                "reps": 12,
                                "load": {"original": "40", "value": 40, "unit": "kg", "kg": 40},
                            }
                        ],
                        "machine_id": str(saved_machine.id),
                    }
                ],
            },
        ),
        payload_version=9,
        created_at=t2,
    )
    await h.drafts.confirm(h.user.id, d2.id, confirmed_at=t2)

    h.clock.current = FROZEN_NOW
    await _upload_and_reply(h, None)

    open_same_session = [
        q
        for q in await h.clarifications.list_shown(h.user.id, h.conversation_id)
        if q.status == "open"
    ]
    assert len(open_same_session) == 1
    assert open_same_session[0].purpose == SAME_SESSION_PURPOSE

    ans = h.client.post(
        f"/clarifications/{open_same_session[0].id}/answer",
        data={"option_ids": "new"},
        headers=_HTMX,
    )
    assert ans.status_code == 200

    open_exercise = [
        q
        for q in await h.clarifications.list_shown(h.user.id, h.conversation_id)
        if q.status == "open"
    ]
    assert len(open_exercise) == 1
    assert open_exercise[0].purpose == EXERCISE_PURPOSE
    opt_ids = {opt.id for opt in open_exercise[0].clarification.options}
    assert {str(ex_a.id), str(ex_b.id)} <= opt_ids


async def test_photo_turn_partial_failure_and_retry_draft_route(
    db_session_factory: SessionFactory,
) -> None:
    """Partial photo failure (chitchat ok, extract fails) caches reading for retry-draft."""
    script = _ScriptedModel(
        router_intents={
            "hi there, 3x10 60": [
                {"kind": "chitchat", "confidence": 0.95, "span": "hi there"},
                {"kind": "log_session", "sport": "gym", "confidence": 0.95, "span": "3x10 60"},
            ]
        },
        extractions=[
            RuntimeError("extract down"),
            _gym_extraction(name="leg press", sets=3, reps=10, load_kg=60),
        ],
    )
    h = await _harness(db_session_factory, "photo-partial-retry", scripted=script)

    user_msg, sse = await _upload_and_reply(h, "hi there, 3x10 60")

    replies = await h.chat.list_replies(h.user.id, user_msg)
    assert len(replies) == 2
    failed_part = replies[1]
    assert failed_part.template_id == "draft_failed"
    assert f'hx-post="/messages/{failed_part.id}/retry-draft"' in sse
    assert script.machine_read_calls == 1

    retried = h.client.post(f"/messages/{failed_part.id}/retry-draft", headers=_HTMX)
    assert retried.status_code == 200
    assert script.machine_read_calls == 1
    assert "Technogym Selection 900 leg press" in retried.text
    assert "60" in retried.text
    drafts = await h.drafts.list_shown(h.user.id, h.conversation_id)
    assert len(drafts) == 1

    # Retrying a partial photo failure resolving to MachineChoice uses RetriedChoice cleanly.
    h2 = await _harness(
        db_session_factory,
        "photo-partial-choice",
        pick_saved_machine=False,
        scripted=_ScriptedModel(
            router_intents={
                "hi there, 3x10 60": [
                    {"kind": "chitchat", "confidence": 0.95, "span": "hi there"},
                    {"kind": "log_session", "sport": "gym", "confidence": 0.95, "span": "3x10 60"},
                ]
            },
            machine_readings=[
                MachineReading(
                    is_machine=True,
                    kind="leg press",
                    description="Unbranded seated leg press",
                    likely_exercises=["Leg press"],
                )
            ],
            extractions=[
                RuntimeError("extract down"),
                _gym_extraction(name="leg press", sets=3, reps=10, load_kg=60),
            ],
        ),
    )
    seed_msg = await h2.chat.add(h2.user.id, h2.conversation_id, ChatRole.USER, "seed", FROZEN_NOW)
    seed_draft = await h2.drafts.add(
        h2.user.id,
        h2.conversation_id,
        seed_msg.id,
        "gym",
        SessionDraft(
            occurred_on=FROZEN_NOW.date(),
            date_source="assumed_today",
            timezone="Europe/Warsaw",
            payload={
                "sport": "gym",
                "activities": [
                    {
                        "name_as_typed": "leg press",
                        "measure": "load_reps",
                        "sets": [
                            {
                                "reps": 10,
                                "load": {"original": "50", "value": 50, "unit": "kg", "kg": 50},
                            }
                        ],
                        "machine_new": {"label": "Leg press", "kind": "leg press"},
                    }
                ],
            },
        ),
        payload_version=9,
        created_at=FROZEN_NOW,
    )
    await h2.drafts.confirm(h2.user.id, seed_draft.id, confirmed_at=FROZEN_NOW)
    h2.clock.current = FROZEN_NOW + timedelta(seconds=10)
    u2, _ = await _upload_and_reply(h2, "hi there, 3x10 60")
    failed2 = (await h2.chat.list_replies(h2.user.id, u2))[1]
    choice_res = h2.client.post(f"/messages/{failed2.id}/retry-draft", headers=_HTMX)
    assert choice_res.status_code == 200
    assert "data-choice-card" in choice_res.text
    assert "Leg press" in choice_res.text
    assert "New machine" in choice_res.text
    retried_part = (await h2.chat.list_replies(h2.user.id, u2))[1]
    assert "Machine photo: leg press" in retried_part.text
