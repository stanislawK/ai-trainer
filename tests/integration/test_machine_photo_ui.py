"""Web UI for machine photos and athlete machines (PRD 0014 B47-B50, F25, ADR-0019, ADR-0037,
#687): camera button gated to gym athletes, photo line in thread, editable machine chip + last
time on draft cards, rename-on-confirm to `athlete_machines`, machine/not-a-machine choice cards,
and 413/415/429 HTML error cards."""

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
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
from sqlalchemy import select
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
from ai_trainer.adapters.orm import AthleteMachineOrm, ExerciseOrm
from ai_trainer.adapters.pillow_photos import PillowPhotoReencoder
from ai_trainer.adapters.session_draft_repository import SqlAlchemySessionDraftRepository
from ai_trainer.adapters.training_session_repository import SqlAlchemyTrainingSessionRepository
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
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
from ai_trainer.domain.chat import ChatRole
from ai_trainer.domain.clarification import MACHINE_PURPOSE, NOT_A_MACHINE_PURPOSE
from ai_trainer.domain.sports.gym.machines import MachineReading
from ai_trainer.domain.sports.gym.names import GYM_SPORT_ID
from ai_trainer.domain.sports.gym.payload import (
    Exercise,
    GymPayload,
    GymSet,
    Load,
    MachineNew,
)
from ai_trainer.domain.training import SessionDraft
from ai_trainer.domain.users import NewUser, User, UserStatus
from ai_trainer.llm.conversation import LlmConversation, build_prompt_registry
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
    max_choice_options = 255
    max_score_levels = 10

    def __init__(self, *, pick_saved_machine: bool = False, ask_machine: bool = False) -> None:
        super().__init__()
        self.pick_saved_machine = pick_saved_machine
        self.ask_machine = ask_machine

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
        elif "machine" in request.questions:
            q = request.questions["machine"]
            assert isinstance(q, ChoiceQuestion)
            opts = list(q.criteria)
            if self.ask_machine:
                pick = opts[0]
                answers["machine"] = ChoiceAnswer(
                    choice=pick,
                    confidence=0.4,
                    probabilities={o: 1.0 / len(opts) for o in opts},
                )
            else:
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
            rest = 0.05 / max(len(opts) - 1, 1)
            answers["exercise"] = ChoiceAnswer(
                choice=pick,
                confidence=0.95,
                probabilities={o: 0.95 if o == pick else rest for o in opts},
            )
        return DecisionResponse(
            answers=answers, model_name=_JEV_SNAPSHOT, usage=RequestUsage(input_tokens=100)
        )


@pytest.fixture(autouse=True)
def _allow_fake_decision_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(decision_models, "check_allow_model_requests", lambda: None)


def _refuse(request: httpx2.Request) -> httpx2.Response:
    raise AssertionError(f"test reached network: {request.url}")


class _ScriptedModel:
    def __init__(self, reading: MachineReading = _LEG_PRESS_READING) -> None:
        self.reading = reading

    def handle(self, messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        request = messages[-1]
        assert isinstance(request, ModelRequest)
        part = request.parts[-1]
        assert isinstance(part, UserPromptPart)
        if not isinstance(part.content, str):
            for item in part.content:
                assert isinstance(item, BinaryContent)
            tool = next(t.name for t in info.output_tools)
            return ModelResponse(
                parts=[ToolCallPart(tool, self.reading.model_dump(mode="json"))],
                provider_details={"cost": 0.0001},
            )
        text_prompt = part.content
        intents = [{"kind": "log_session", "sport": "gym", "confidence": 0.95, "span": text_prompt}]
        return ModelResponse(
            parts=[TextPart(json.dumps({"intents": intents}))],
            provider_details={"cost": 0.0001},
        )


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


@dataclass
class _Harness:
    client: TestClient
    user: User
    conversation_id: UUID
    factory: SessionFactory
    drafts: SqlAlchemySessionDraftRepository
    clarifications: SqlAlchemyClarificationRepository
    sessions: SqlAlchemyTrainingSessionRepository
    machines: SqlAlchemyMachineRepository
    exercises: SqlAlchemyExerciseRepository
    chat: SqlAlchemyChatRepository
    clock: _SteppingClock


async def _harness(
    factory: SessionFactory,
    sub: str,
    *,
    sports: list[str] | None = None,
    reading: MachineReading = _LEG_PRESS_READING,
    daily_limit: int = 30,
    pick_saved_machine: bool = False,
    ask_machine: bool = False,
) -> _Harness:
    exercises_repo = SqlAlchemyExerciseRepository(factory)
    await import_catalogue(source=sample_source(), exercises=exercises_repo)
    user = await SqlAlchemyUsersRepository(factory).create(
        NewUser(
            sub=f"{sub}-{uuid4().hex[:8]}",
            email=f"{sub}-{uuid4().hex[:8]}@example.com",
            name="Ada",
            locale="en",
            status=UserStatus.ACTIVE,
        )
    )
    onboarding = SqlAlchemyOnboardingRepository(factory)
    await onboarding.replace_sports(user.id, sports if sports is not None else [GYM_SPORT_ID])
    active_clock = _SteppingClock()
    settings = Settings(
        _env_file=None,
        database_url=PostgresDsn("postgresql+psycopg://u:p@localhost:5432/db"),
        openrouter_api_key=SecretStr("test-key"),
        eval_judge_model="test/judge-model",
        llm_call_timeout_seconds=30.0,
        decision_call_timeout_seconds=30.0,
    )
    llm_calls = SqlAlchemyLlmCallsRepository(factory)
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
    gateway = OpenRouterGateway(
        settings,
        llm_calls,
        toolset=build_toolset(mcp_server),
        citations=cited_sources,
        registry=registry,
    )
    decisions = OpenRouterDecisionGateway(settings, llm_calls)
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
    machines = SqlAlchemyMachineRepository(factory)
    gym_exercises = ResolveExercises(
        exercises_repo,
        JevExercisePicker(decisions, threshold=0.8),
        question=conversation.exercise_question,
        limits=ResolutionLimits(near_match=0.75, candidate_floor=0.25, shortlist_size=4),
        machines=machines,
    )
    chat = SqlAlchemyChatRepository(factory)
    conversations = SqlAlchemyConversationRepository(factory, clock=active_clock, retention_days=14)
    drafts = SqlAlchemySessionDraftRepository(
        factory,
        sports_with_rowing(),
        stores=build_activity_stores(sports_with_rowing(), clock=active_clock),
    )
    clarifications = SqlAlchemyClarificationRepository(factory)
    replies = ReplyServices(
        chat=chat,
        conversations=conversations,
        drafts=drafts,
        clarifications=clarifications,
        sessions=sessions,
        sports=sports_with_rowing(),
        profile=onboarding,
        conversation=conversation,
        fast_router=JevFastRouter(
            decisions,
            thresholds=RouterFastThresholds(
                multi_request=0.85,
                intent=0.85,
                sport=0.85,
                plausible_floor=0.25,
                sport_question=0.8,
            ),
            sport_questions=sports_with_rowing().sure_log_questions(),
        ),
        safety_screen=JevSafetyScreen(decisions, threshold=0.85),
        question_sport=JevQuestionSport(
            decisions, threshold=0.85, plan_threshold=0.7, plan_floor=0.2
        ),
        clock=active_clock,
        history_turns=10,
        merge_window=timedelta(minutes=settings.session_merge_window_min),
        max_clarification_options=5,
        recent_sessions=10,
        settlers={"gym": gym_exercises},
        pending_photos=PendingPhotoStore(clock=active_clock),
        machine_reader=LlmMachineReader(
            registry=registry,
            gateway=gateway,
            call=MachineReadCall(
                model=settings.machine_read_model,
                provider=settings.machine_read_provider_preferences,
                reasoning_effort=settings.machine_read_reasoning_effort,
                timeout_seconds=settings.machine_read_call_timeout_seconds,
            ),
        ),
        machine_resolver=ResolveMachine(
            machines=machines,
            machine_picker=JevMachinePicker(decisions, threshold=0.8),
            exercises=gym_exercises,
            machine_question=conversation.machine_question,
            not_a_machine_question=conversation.not_a_machine_question,
            limits=MachineResolutionLimits(match_threshold=0.3, shortlist_size=4),
        ),
    )
    app = FastAPI()
    sign_in_as(app, user)
    router = build_chat_router(
        build_templates(),
        chat=chat,
        replies=replies,
        sports=sports_with_rowing(),
        retention_days=14,
        machine_photos=MachinePhotos(
            conversations=conversations,
            profile=onboarding,
            limit=MachinePhotoDailyLimit(limit=daily_limit, clock=active_clock),
            reencoder=PillowPhotoReencoder(),
            max_bytes=1_500_000,
        ),
        machines=machines,
        machine_context=machines,
    )
    app.include_router(router)
    scripted = _ScriptedModel(reading=reading)
    jev = _FakeJev(pick_saved_machine=pick_saved_machine, ask_machine=ask_machine)
    wrapped = _ModelOverride(
        app,
        gateways=(gateway, decisions),
        model=FunctionModel(scripted.handle),
        jev=jev,
    )
    conv = await conversations.create(user.id, "Leg day", FROZEN_NOW)
    return _Harness(
        client=TestClient(wrapped),
        user=user,
        conversation_id=conv.id,
        factory=factory,
        drafts=drafts,
        clarifications=clarifications,
        sessions=sessions,
        machines=machines,
        exercises=exercises_repo,
        chat=chat,
        clock=active_clock,
    )


def _photo(name: str, content_type: str = "image/jpeg") -> dict[str, tuple[str, bytes, str]]:
    return {"photo": (name, (_PHOTOS / name).read_bytes(), content_type)}


# AC 1
async def test_gym_composer_has_camera_button_and_photo_turn_streams_draft_with_machine_chip(
    db_session_factory: SessionFactory,
) -> None:
    h = await _harness(db_session_factory, "ac1-gym", pick_saved_machine=True)

    # Composer on /c/new has camera trigger and phone capture file input.
    new_page = h.client.get("/c/new")
    assert new_page.status_code == 200
    assert "data-photo-trigger" in new_page.text
    assert 'aria-label="Photo of a machine"' in new_page.text
    assert 'accept="image/*"' in new_page.text
    assert 'capture="environment"' in new_page.text

    # Seed an earlier session on a saved machine to check "Last time on this machine".
    saved_machine = await _seed_machine_with_entry(h)

    # Post photo to /c/new/photos (creates conversation) and stream SSE reply.
    posted = h.client.post("/c/new/photos", files=_photo("photo.png", "image/png"), headers=_HTMX)
    assert posted.status_code == 200
    assert "Photo of a machine" in posted.text
    assert "data-photo-trigger" in posted.text
    match = re.search(r'hx-sse:connect="/messages/([0-9a-f-]+)/reply"', posted.text)
    assert match is not None
    message_id = match.group(1)

    # Stream reply -> produces draft card with editable Machine field and Last time line.
    streamed = h.client.get(f"/messages/{message_id}/reply")
    assert streamed.status_code == 200
    assert "data-machine-label" in streamed.text
    assert f'value="{saved_machine.label}"' in streamed.text
    assert "Last time on this machine:" in streamed.text
    assert "10" in streamed.text
    assert "60 kg" in streamed.text


async def _catalogue_exercises(h: _Harness) -> list[ExerciseOrm]:
    async with h.factory() as session:
        return list((await session.scalars(select(ExerciseOrm))).all())


async def _seed_machine_with_entry(
    h: _Harness, *, label: str = "Technogym Selection 900 leg press"
) -> AthleteMachineOrm:
    """Seeds one saved Technogym leg press machine and a prior logged entry on it."""
    [ex] = [e for e in await _catalogue_exercises(h) if "sled 45" in e.name.lower()]
    payload = GymPayload(
        activities=[
            Exercise(
                exercise_id=ex.id,
                name_as_typed=ex.name,
                measure="load_reps",
                sets=[
                    GymSet(
                        reps=10,
                        load=Load(original="60 kg", value=60.0, unit="kg", kg=60.0),
                    )
                    for _ in range(3)
                ],
                machine_new=MachineNew(
                    label=label,
                    kind="leg press",
                    brand="Technogym",
                    model="Selection 900",
                ),
            )
        ]
    )
    msg = await h.chat.add(h.user.id, h.conversation_id, ChatRole.USER, "Leg press", FROZEN_NOW)
    draft = await h.drafts.add(
        h.user.id,
        h.conversation_id,
        msg.id,
        GYM_SPORT_ID,
        SessionDraft(
            occurred_on=date(2026, 9, 25),
            date_source="stated",
            timezone="Europe/Warsaw",
            payload=payload.model_dump(mode="json"),
        ),
        payload_version=10,
        created_at=FROZEN_NOW,
    )
    await h.drafts.confirm(h.user.id, draft.id, confirmed_at=FROZEN_NOW)
    async with h.factory() as session:
        row = await session.scalar(
            select(AthleteMachineOrm).where(
                AthleteMachineOrm.user_id == h.user.id, AthleteMachineOrm.label == label
            )
        )
        assert row is not None
        return row


# AC 2a
async def test_renaming_new_machine_chip_and_confirming_saves_new_label(
    db_session_factory: SessionFactory,
) -> None:
    h = await _harness(db_session_factory, "ac2-new")
    ex = (await _catalogue_exercises(h))[0]
    payload = GymPayload(
        activities=[
            Exercise(
                exercise_id=ex.id,
                name_as_typed=ex.name,
                measure="load_reps",
                sets=[GymSet(reps=10, load=Load(original="50 kg", value=50, unit="kg", kg=50))],
                machine_new=MachineNew(label="Leg press", kind="leg press"),
            )
        ]
    )
    msg = await h.chat.add(
        h.user.id, h.conversation_id, ChatRole.USER, "Photo of a machine", FROZEN_NOW
    )
    draft = await h.drafts.add(
        h.user.id,
        h.conversation_id,
        msg.id,
        GYM_SPORT_ID,
        SessionDraft(
            occurred_on=FROZEN_NOW.date(),
            date_source="assumed_today",
            timezone="Europe/Warsaw",
            payload=payload.model_dump(mode="json"),
        ),
        payload_version=10,
        created_at=FROZEN_NOW,
    )

    # Blank label returns 422 and keeps the card pending without saving.
    blank = h.client.post(
        f"/drafts/{draft.id}/confirm", data={"machine_label.0": "   "}, headers=_HTMX
    )
    assert blank.status_code == 422
    assert 'aria-invalid="true"' in blank.text
    assert (await h.drafts.get(h.user.id, draft.id)).status == "pending"

    # Valid rename saves the renamed label to athlete_machines on confirm.
    confirmed = h.client.post(
        f"/drafts/{draft.id}/confirm",
        data={"machine_label.0": "Fitness Park cable tower (left)"},
        headers=_HTMX,
    )
    assert confirmed.status_code == 200
    assert "data-confirmed-draft" in confirmed.text
    async with h.factory() as session:
        rows = (
            await session.scalars(
                select(AthleteMachineOrm).where(AthleteMachineOrm.user_id == h.user.id)
            )
        ).all()
        assert [r.label for r in rows] == ["Fitness Park cable tower (left)"]


# AC 2b
async def test_renaming_existing_machine_chip_and_confirming_updates_saved_label(
    db_session_factory: SessionFactory,
) -> None:
    h = await _harness(db_session_factory, "ac2-existing")
    saved = await _seed_machine_with_entry(h)
    ex = (await _catalogue_exercises(h))[0]

    # Second saved machine to verify duplicate label rejection.
    second_payload = GymPayload(
        activities=[
            Exercise(
                exercise_id=ex.id,
                name_as_typed=ex.name,
                measure="reps",
                sets=[GymSet(reps=10)],
                machine_new=MachineNew(label="Other Machine", kind="cable"),
            )
        ]
    )
    m2 = await h.chat.add(h.user.id, h.conversation_id, ChatRole.USER, "Other", FROZEN_NOW)
    d2 = await h.drafts.add(
        h.user.id,
        h.conversation_id,
        m2.id,
        GYM_SPORT_ID,
        SessionDraft(
            occurred_on=date(2026, 9, 26),
            date_source="stated",
            timezone="Europe/Warsaw",
            payload=second_payload.model_dump(mode="json"),
        ),
        payload_version=10,
        created_at=FROZEN_NOW,
    )
    await h.drafts.confirm(h.user.id, d2.id, confirmed_at=FROZEN_NOW)

    # New pending draft referencing the first saved machine.
    msg = await h.chat.add(
        h.user.id, h.conversation_id, ChatRole.USER, "Photo of a machine", FROZEN_NOW
    )
    draft = await h.drafts.add(
        h.user.id,
        h.conversation_id,
        msg.id,
        GYM_SPORT_ID,
        SessionDraft(
            occurred_on=FROZEN_NOW.date(),
            date_source="assumed_today",
            timezone="Europe/Warsaw",
            payload=GymPayload(
                activities=[
                    Exercise(
                        exercise_id=ex.id,
                        name_as_typed=ex.name,
                        measure="load_reps",
                        sets=[
                            GymSet(
                                reps=8,
                                load=Load(original="70 kg", value=70, unit="kg", kg=70),
                            )
                        ],
                        machine_id=saved.id,
                    )
                ]
            ).model_dump(mode="json"),
        ),
        payload_version=10,
        created_at=FROZEN_NOW,
    )

    # Duplicate label (case-insensitive) returns 422 without confirming or renaming.
    dup = h.client.post(
        f"/drafts/{draft.id}/confirm", data={"machine_label.0": "other machine"}, headers=_HTMX
    )
    assert dup.status_code == 422
    assert 'aria-invalid="true"' in dup.text
    assert (await h.drafts.get(h.user.id, draft.id)).status == "pending"

    # Valid rename updates athlete_machines row and confirms draft.
    ok = h.client.post(
        f"/drafts/{draft.id}/confirm",
        data={"machine_label.0": "Technogym Leg Press (Window)"},
        headers=_HTMX,
    )
    assert ok.status_code == 200
    assert "data-confirmed-draft" in ok.text
    async with h.factory() as session:
        updated = await session.scalar(
            select(AthleteMachineOrm).where(AthleteMachineOrm.id == saved.id)
        )
        assert updated is not None
        assert updated.label == "Technogym Leg Press (Window)"
        assert "window" in updated.match_text


# AC 3
async def test_non_gym_athlete_composer_hides_camera_button(
    db_session_factory: SessionFactory,
) -> None:
    h = await _harness(db_session_factory, "ac3-nogym", sports=["climbing", "cycling"])

    for path in ("/", "/c/new", f"/c/{h.conversation_id}"):
        page = h.client.get(path)
        assert page.status_code == 200
        assert "data-photo-trigger" not in page.text
        assert "data-photo-input" not in page.text
        assert "pl-4" in page.text

    sent = h.client.post("/messages", data={"message": "Climbed 6A"}, headers=_HTMX)
    assert sent.status_code == 200
    assert "data-photo-trigger" not in sent.text
    assert "data-photo-input" not in sent.text


# AC 5a
async def test_refused_photo_413_415_429_returns_mock_error_cards(
    db_session_factory: SessionFactory,
) -> None:
    h = await _harness(db_session_factory, "ac5-errors", daily_limit=1)
    url = f"/c/{h.conversation_id}/photos"

    too_large = h.client.post(url, files=_photo("big_1_6mb.jpg"), headers=_HTMX)
    assert too_large.status_code == 413
    assert 'role="alert"' in too_large.text
    assert "Photo too large" in too_large.text
    assert "Try another photo" in too_large.text
    assert "Type the exercise" in too_large.text

    wrong_type = h.client.post(url, files=_photo("not_an_image.txt", "image/jpeg"), headers=_HTMX)
    assert wrong_type.status_code == 415
    assert 'role="alert"' in wrong_type.text
    assert "Wrong file type" in wrong_type.text
    assert "Try another photo" in wrong_type.text
    assert "Type the exercise" in wrong_type.text

    ok_first = h.client.post(url, files=_photo("photo.png", "image/png"), headers=_HTMX)
    assert ok_first.status_code == 200
    limited = h.client.post(url, files=_photo("photo.png", "image/png"), headers=_HTMX)
    assert limited.status_code == 429
    assert 'role="alert"' in limited.text
    assert "Daily photo limit reached" in limited.text
    assert "Type the exercise" in limited.text
    assert "Try another photo" not in limited.text


# AC 5b
async def test_machine_and_not_a_machine_choice_cards_render_and_answer(
    db_session_factory: SessionFactory,
) -> None:
    # 1) Machine choice card (two similar machines -> asks, then answer picks one or New machine).
    h_machine = await _harness(db_session_factory, "ac5-machine", ask_machine=True)
    saved = await _seed_machine_with_entry(h_machine)
    posted = h_machine.client.post(
        f"/c/{h_machine.conversation_id}/photos",
        files=_photo("photo.png", "image/png"),
        headers=_HTMX,
    )
    msg_id = re.search(r'hx-sse:connect="/messages/([0-9a-f-]+)/reply"', posted.text)
    assert msg_id is not None
    streamed = h_machine.client.get(f"/messages/{msg_id.group(1)}/reply")
    assert streamed.status_code == 200
    assert saved.label in streamed.text
    assert "Last used" in streamed.text
    assert "New machine" in streamed.text
    assert "Name it yourself" in streamed.text
    [q_machine] = await h_machine.clarifications.list_shown(
        h_machine.user.id, h_machine.conversation_id
    )
    assert q_machine.purpose == MACHINE_PURPOSE

    answered = h_machine.client.post(
        f"/clarifications/{q_machine.id}/answer",
        data={"option_ids": [str(saved.id)]},
        headers=_HTMX,
    )
    assert answered.status_code == 200
    assert "data-machine-label" in answered.text
    assert f'value="{saved.label}"' in answered.text
    assert "Last time on this machine:" in answered.text

    # 2) Not-a-machine choice card -> renders Type the exercise & Try another photo and answers.
    h_not = await _harness(
        db_session_factory,
        "ac5-notmachine",
        reading=MachineReading(is_machine=False),
    )
    posted_not = h_not.client.post(
        f"/c/{h_not.conversation_id}/photos", files=_photo("photo.png", "image/png"), headers=_HTMX
    )
    msg_not_id = re.search(r'hx-sse:connect="/messages/([0-9a-f-]+)/reply"', posted_not.text)
    assert msg_not_id is not None
    streamed_not = h_not.client.get(f"/messages/{msg_not_id.group(1)}/reply")
    assert streamed_not.status_code == 200
    assert "Type the exercise" in streamed_not.text
    assert "Try another photo" in streamed_not.text
    [q_not] = await h_not.clarifications.list_shown(h_not.user.id, h_not.conversation_id)
    assert q_not.purpose == NOT_A_MACHINE_PURPOSE

    answered_not = h_not.client.post(
        f"/clarifications/{q_not.id}/answer",
        data={"option_ids": ["type_exercise"]},
        headers=_HTMX,
    )
    assert answered_not.status_code == 200
    assert 'role="status"' in answered_not.text
    assert "Type the exercise" in answered_not.text


async def test_machine_label_over_limit_and_colliding_id_renames_fail_cleanly(
    db_session_factory: SessionFactory,
) -> None:
    h = await _harness(db_session_factory, "ac2-edge-labels")
    saved_a = await _seed_machine_with_entry(h, label="Leg press A")
    saved_b = await _seed_machine_with_entry(h, label="Leg press B")

    # 1) Label > 100 chars rejected with 422 before confirm.
    posted = h.client.post(
        f"/c/{h.conversation_id}/photos", files=_photo("photo.png", "image/png"), headers=_HTMX
    )
    msg_id = re.search(r'hx-sse:connect="/messages/([0-9a-f-]+)/reply"', posted.text)
    assert msg_id is not None
    h.client.get(f"/messages/{msg_id.group(1)}/reply")
    [draft] = [
        d for d in await h.drafts.list_shown(h.user.id, h.conversation_id) if d.status == "pending"
    ]
    too_long = h.client.post(
        f"/drafts/{draft.id}/confirm",
        data={"machine_label.0": "x" * 101},
        headers=_HTMX,
    )
    assert too_long.status_code == 422
    assert "Keep the machine name under 100 characters." in too_long.text
    assert (await h.drafts.get(h.user.id, draft.id)).status == "pending"

    # 2) Two exercises renaming two saved machines to the same label fail before any write.
    payload = GymPayload.model_validate(draft.draft.payload)
    base_ex = payload.activities[0]
    two_ex = payload.model_copy(
        update={
            "activities": [
                base_ex.model_copy(update={"machine_id": saved_a.id, "machine_new": None}),
                base_ex.model_copy(update={"machine_id": saved_b.id, "machine_new": None}),
            ]
        }
    )
    await h.drafts.update(
        h.user.id,
        draft.id,
        draft.draft.model_copy(update={"payload": two_ex.model_dump(mode="json")}),
        payload_version=draft.payload_version,
    )
    clash = h.client.post(
        f"/drafts/{draft.id}/confirm",
        data={"machine_label.0": "Shared Name", "machine_label.1": "shared name"},
        headers=_HTMX,
    )
    assert clash.status_code == 422
    assert "You already have a machine with that name." in clash.text
    assert (await h.drafts.get(h.user.id, draft.id)).status == "pending"
    assert (await h.machines.get(h.user.id, saved_a.id)).label == "Leg press A"  # type: ignore[union-attr]
    assert (await h.machines.get(h.user.id, saved_b.id)).label == "Leg press B"  # type: ignore[union-attr]
