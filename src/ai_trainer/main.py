"""Composition root: the only place concrete classes are wired (ADR-0003)."""

import mimetypes
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from functools import partial
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

import httpx2
from authlib.integrations.starlette_client import OAuth
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastmcp import FastMCP
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.httpx import HTTPX2ClientInstrumentor
from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import MetricReader, PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter
from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased
from opentelemetry.util.re import parse_env_headers
from pydantic_ai import Agent, InstrumentationSettings
from pydantic_ai.models import create_async_httpx2_client
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from starlette.middleware.sessions import SessionMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from ai_trainer.adapters.activity_stores import ActivityStores
from ai_trainer.adapters.admin_api_read_repository import SqlAlchemyAdminApiReadsRepository
from ai_trainer.adapters.admin_token_repository import SqlAlchemyAdminTokensRepository
from ai_trainer.adapters.card_picture_repository import SqlAlchemyCardPictureRepository
from ai_trainer.adapters.catalogue_knowledge_repository import SqlAlchemyCatalogueChunks
from ai_trainer.adapters.catalogue_match import SqlAlchemyCatalogueMatch
from ai_trainer.adapters.chat_repository import SqlAlchemyChatRepository
from ai_trainer.adapters.clarification_repository import SqlAlchemyClarificationRepository
from ai_trainer.adapters.climbing_session_reader import SqlAlchemyClimbingSessionReader
from ai_trainer.adapters.clock import UtcClock
from ai_trainer.adapters.cloudflare_cache import CloudflareCdnCache
from ai_trainer.adapters.conversation_repository import SqlAlchemyConversationRepository
from ai_trainer.adapters.cycling_activity_store import SqlAlchemyCyclingActivityStore
from ai_trainer.adapters.cycling_session_reader import SqlAlchemyRideSessionReader
from ai_trainer.adapters.db import build_engine, build_session_factory
from ai_trainer.adapters.exercise_history import SqlAlchemyExerciseHistory
from ai_trainer.adapters.exercise_repository import SqlAlchemyExerciseRepository
from ai_trainer.adapters.exercise_simple_text_repository import (
    SqlAlchemyExerciseSimpleTextRepository,
)
from ai_trainer.adapters.external_connection_repository import (
    SqlAlchemyExternalConnectionRepository,
)
from ai_trainer.adapters.feedback_repository import SqlAlchemyFeedbackEventsRepository
from ai_trainer.adapters.field_chat_repository import SqlAlchemyFieldChatRepository
from ai_trainer.adapters.google_oauth import AuthlibGoogleOAuthClient
from ai_trainer.adapters.gym_activity_store import GymActivityStore
from ai_trainer.adapters.gym_band_order import SqlAlchemyBandOrder
from ai_trainer.adapters.gym_report_reader import (
    SqlAlchemyCyclingReportReader,
    SqlAlchemyGymReportReader,
)
from ai_trainer.adapters.gym_session_reader import SqlAlchemyGymSessionReader
from ai_trainer.adapters.health import PsycopgDatabaseHealth
from ai_trainer.adapters.ingest_spans import OtelIngestSpans
from ai_trainer.adapters.intervals_icu import IntervalsIcuAdapter
from ai_trainer.adapters.intervals_oauth import (
    AUTHORIZE_URL,
    SCOPE,
    TOKEN_URL,
    AuthlibIntervalsOAuthClient,
)
from ai_trainer.adapters.knowledge_chunk_repository import SqlAlchemyKnowledgeIngestionRepository
from ai_trainer.adapters.knowledge_repository import SqlAlchemyKnowledgeSourcesRepository
from ai_trainer.adapters.knowledge_search_repository import SqlAlchemyKnowledgeSearch
from ai_trainer.adapters.llm_calls_repository import (
    SqlAlchemyLlmCallsRepository,
    SqlAlchemyPictureDaySpend,
    SqlAlchemyPlanDaySpend,
)
from ai_trainer.adapters.log_records import configure_logging
from ai_trainer.adapters.machine_repository import SqlAlchemyMachineRepository
from ai_trainer.adapters.media_repository import SqlAlchemyExerciseMediaRepository
from ai_trainer.adapters.metrics import OtelMetrics
from ai_trainer.adapters.object_storage import ObstoreObjectStorage
from ai_trainer.adapters.onboarding_repository import SqlAlchemyOnboardingRepository
from ai_trainer.adapters.ops_summary_repository import SqlAlchemyOpsSummaryRepository
from ai_trainer.adapters.picture_subject_repository import SqlAlchemyPictureSubjectsRepository
from ai_trainer.adapters.pillow_photos import PillowPhotoReencoder
from ai_trainer.adapters.plan_logging_repository import SqlAlchemyPlanLoggingRepository
from ai_trainer.adapters.plans_repository import SqlAlchemyPlansRepository
from ai_trainer.adapters.pmc import PmcCloudFiles, PmcCloudMetadata
from ai_trainer.adapters.ride_import_repository import SqlAlchemyRideImportRepository
from ai_trainer.adapters.routing_decision_repository import SqlAlchemyRoutingDecisionRepository
from ai_trainer.adapters.session_draft_repository import SqlAlchemySessionDraftRepository
from ai_trainer.adapters.sessions_repository import SqlAlchemySessionsRepository
from ai_trainer.adapters.telemetry import ScrubbingSpanExporter
from ai_trainer.adapters.training_session_editor import (
    SqlAlchemySessionDeleter,
    SqlAlchemySessionEditor,
)
from ai_trainer.adapters.training_session_repository import SqlAlchemyTrainingSessionRepository
from ai_trainer.adapters.user_status_changer import SqlAlchemyUserStatusChanger
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.adapters.venue_repository import SqlAlchemyVenueRepository
from ai_trainer.adapters.wger import HttpxWgerImages
from ai_trainer.application.active_plan import ActivePlanReader
from ai_trainer.application.admin_api_reads import AdminApiReadRecorder
from ai_trainer.application.admin_tokens import AdminTokens, TokenAuthenticator
from ai_trainer.application.background_reads import BackgroundReads
from ai_trainer.application.budgeted_gateways import (
    BudgetedDecisionGateway,
    BudgetedImageGeneration,
    BudgetedLlmGateway,
    BudgetedQueryEmbeddings,
)
from ai_trainer.application.catalogue_ingestion import CatalogueIngestion
from ai_trainer.application.cycling_report import CyclingReportService
from ai_trainer.application.cycling_stats import CyclingStatsService
from ai_trainer.application.cycling_sync import SyncCyclingRides
from ai_trainer.application.daily_limit import DailyLimit
from ai_trainer.application.exercise_candidates import (
    KnowledgeExerciseSearch,
    SearchedExerciseNames,
)
from ai_trainer.application.exercise_card_media import ExerciseCardMedia
from ai_trainer.application.exercise_card_picture import (
    CardPictureLimits,
    CardPicturePorts,
    CardPictures,
    DrawCardPicture,
)
from ai_trainer.application.exercise_card_picture_flag import CardPictureFlag
from ai_trainer.application.exercise_lookup import ExerciseFinder
from ai_trainer.application.exercise_media_review import ExerciseMediaReview
from ai_trainer.application.exercise_picture import ExercisePictureService, PicturePorts, RunSpend
from ai_trainer.application.exercise_picture_store import StoreExercisePicture
from ai_trainer.application.exercise_progress import ExerciseProgress
from ai_trainer.application.exercise_resolution import ResolutionLimits, ResolveExercises
from ai_trainer.application.exercise_simple_howto import (
    CardHowtos,
    HowtoReview,
    WriteSimpleHowto,
)
from ai_trainer.application.feedback import FeedbackRecorder
from ai_trainer.application.field_export import FieldExport
from ai_trainer.application.gym_copy import GymPastSessionCopier
from ai_trainer.application.gym_report import GymReportService
from ai_trainer.application.gym_stats import GymStatsService
from ai_trainer.application.knowledge_file_staging import FileStaging
from ai_trainer.application.knowledge_ingestion import KnowledgeIngestion
from ai_trainer.application.knowledge_search import KnowledgeSearch
from ai_trainer.application.knowledge_sources import KnowledgeSources
from ai_trainer.application.knowledge_staging import KnowledgeStaging
from ai_trainer.application.machine_photos import (
    MachinePhotoDailyLimit,
    MachinePhotos,
    PendingPhotoStore,
)
from ai_trainer.application.machine_resolution import MachineResolutionLimits, ResolveMachine
from ai_trainer.application.media_quarantine import MediaQuarantine, MediaTakedown
from ai_trainer.application.metered_calls import MeteredLlmCallsRepository
from ai_trainer.application.model_budget import ModelCallBudget
from ai_trainer.application.operator_admin import resolve_active_admin
from ai_trainer.application.ops import OpsSummaries
from ai_trainer.application.plan_creation import PlanCreation
from ai_trainer.application.plan_facts import PlanFacts
from ai_trainer.application.plan_generation import PlanGenerator
from ai_trainer.application.plan_logging import PlanLoggingService
from ai_trainer.application.plan_questions import PlanQuestions
from ai_trainer.application.plan_schedule import PlanScheduleService
from ai_trainer.application.plan_spend import PlanSpendGuard
from ai_trainer.application.pmc_source_file import PmcSourceFile
from ai_trainer.application.ports.clock import ClockPort
from ai_trainer.application.ports.conversation import ConversationModelPort, FixedReply, TemplateRef
from ai_trainer.application.ports.cycling_platform import CyclingPlatformPort
from ai_trainer.application.ports.decision_gateway import DecisionGatewayPort
from ai_trainer.application.ports.draft_settling import DecisionRef, DraftSettlerPort
from ai_trainer.application.ports.embeddings import QueryEmbeddingPort
from ai_trainer.application.ports.exercises import ExerciseNamesPort
from ai_trainer.application.ports.external_connections import ExternalConnectionsPort
from ai_trainer.application.ports.ingest_spans import NO_INGEST_SPANS, IngestSpansPort
from ai_trainer.application.ports.llm_calls import LlmCallsRepositoryPort
from ai_trainer.application.ports.llm_gateway import LlmGatewayPort
from ai_trainer.application.ports.media_generation import PictureBriefWriterPort
from ai_trainer.application.ports.metrics import NO_METRICS, MetricsPort
from ai_trainer.application.ports.object_storage import ObjectStoragePort
from ai_trainer.application.reply import ReplyServices
from ai_trainer.application.reply.shared import ReplyTurnLocks
from ai_trainer.application.routing_decisions import RoutingDecisionLog
from ai_trainer.application.session_history import (
    ClimbingSessionEdit,
    GymSessionDelete,
    GymSessionEdit,
    GymSessionHistory,
    RideSessionEdit,
    SessionEdit,
    SessionHistory,
)
from ai_trainer.application.training_history import ExerciseTrainingHistory, TrainingHistory
from ai_trainer.application.venue_settling import ClimbingVenueSettler
from ai_trainer.application.venues import MyGyms
from ai_trainer.application.wger_picture_import import ImportWgerPictures, ShortlistLimits
from ai_trainer.domain.media_generation import PictureSpendLimits
from ai_trainer.domain.pmc import PMC_JATS_MAX_BYTES
from ai_trainer.domain.sports.climbing.payload import CLIMBING_SPORT_ID
from ai_trainer.domain.sports.gym.names import GYM_SPORT_ID
from ai_trainer.domain.sports.registry import SportRegistry, default_sport_registry
from ai_trainer.domain.training import RIDES_IMPORTED_TEMPLATE_ID
from ai_trainer.knowledge.chunker import Chunker
from ai_trainer.knowledge.readers import DocumentReaders
from ai_trainer.llm.conversation import LlmConversation, build_prompt_registry
from ai_trainer.llm.debug_log import build_debug_log
from ai_trainer.llm.decision_gateway import OpenRouterDecisionGateway
from ai_trainer.llm.embeddings import OpenRouterEmbeddingGateway
from ai_trainer.llm.exercise_shortlist import JevExercisePicker
from ai_trainer.llm.fixed_replies import fixed_reply
from ai_trainer.llm.gateway import OpenRouterGateway
from ai_trainer.llm.goal_kind import GOAL_KIND_ID, GOAL_KIND_VERSION, JevGoalKind
from ai_trainer.llm.images import PICTURE_TEMPLATE_ID, OpenRouterImageGenerator
from ai_trainer.llm.machine_pick import JevMachinePicker
from ai_trainer.llm.machine_read import LlmMachineReader, MachineReadCall
from ai_trainer.llm.onboarding import LlmOnboardingReader
from ai_trainer.llm.passage_relevance import JevPassageRelevance
from ai_trainer.llm.picture_brief import PICTURE_BRIEF_TEMPLATE_ID, LlmPictureBriefWriter
from ai_trainer.llm.picture_brief_check import (
    PICTURE_BRIEF_CHECK_ID,
    BriefCheckThresholds,
    JevPictureBriefCheck,
)
from ai_trainer.llm.plan_generate import (
    PLAN_GENERATE_TEMPLATE_ID,
    LlmPlanWriter,
    PlanGenerateCall,
)
from ai_trainer.llm.question_sport import JevQuestionSport
from ai_trainer.llm.router_fast import JevFastRouter, RouterFastThresholds
from ai_trainer.llm.safety_screen import JevSafetyScreen
from ai_trainer.llm.simple_howto import LlmSimpleHowtoWriter, SimpleHowtoCall
from ai_trainer.llm.simple_howto_check import HowtoCheckThresholds, JevSimpleHowtoCheck
from ai_trainer.mcp.citations import cited_sources
from ai_trainer.mcp.server import build_mcp_server
from ai_trainer.mcp.toolset import build_toolset
from ai_trainer.settings import Settings
from ai_trainer.settings_values import image_model_source_ref
from ai_trainer.web.active_user_gate import ActiveUserGateMiddleware
from ai_trainer.web.admin import build_admin_router
from ai_trainer.web.ai_onboarding import build_ai_onboarding_router
from ai_trainer.web.api import build_api_router
from ai_trainer.web.auth import build_auth_router
from ai_trainer.web.chat import build_chat_router
from ai_trainer.web.csrf import CsrfMiddleware
from ai_trainer.web.errors import register_error_handlers
from ai_trainer.web.exercise_progress import build_exercise_progress_router
from ai_trainer.web.health import build_health_router
from ai_trainer.web.history import build_history_router
from ai_trainer.web.integrations import build_integrations_router
from ai_trainer.web.plan_detail import build_plan_detail_router
from ai_trainer.web.plans import build_plans_router
from ai_trainer.web.rate_limit import RateLimitMiddleware
from ai_trainer.web.request_log import log_every_request
from ai_trainer.web.settings import build_settings_router
from ai_trainer.web.settings_plans import build_settings_plans_router
from ai_trainer.web.sign_in import build_sign_in_router
from ai_trainer.web.stats import build_stats_router
from ai_trainer.web.templating import STATIC_DIR, build_templates
from ai_trainer.web.venues import build_gyms_router

_PROMPTS_ROOT = Path(__file__).resolve().parent / "llm" / "prompts"
_RIDES_IMPORTED_VERSION = 1

# Bounds a single export attempt (including its retries) so a request that later flushes or
# shuts down the provider is never stalled for long by an unreachable collector (ADR-0018).
_OTLP_EXPORT_TIMEOUT_SECONDS = 5.0

# Grafana Cloud bills active series per minute; a shorter interval only adds data points.
_METRIC_EXPORT_INTERVAL_MS = 60_000

# Regexes searched in each request's URL without its query (ADR-0030).
_UNTRACED_URLS = r"^https?://[^/]+/health/?$"

_GOOGLE_SERVER_METADATA_URL = "https://accounts.google.com/.well-known/openid-configuration"

# The stdlib's mimetypes registry only maps `.webmanifest` on systems whose `/etc/mime.types`
# happens to list it; registering it here makes `StaticFiles`' content-type for the PWA
# manifest correct regardless of the host OS (ticket #42, PRD-0003 G11).
mimetypes.add_type("application/manifest+json", ".webmanifest")


def build_llm_conversation(
    settings: Settings, sports: SportRegistry, gateway: LlmGatewayPort
) -> LlmConversation:
    """Each template's model, provider preferences, reasoning effort and call timeout from
    `Settings` (ADR-0026)."""
    return LlmConversation(
        registry=build_prompt_registry(_PROMPTS_ROOT, sports),
        gateway=gateway,
        sports=sports,
        router_model=settings.router_model,
        router_provider=settings.router_provider_preferences,
        router_timeout_seconds=settings.router_call_timeout_seconds,
        router_reasoning_effort=settings.router_reasoning_effort,
        chitchat_model=settings.chitchat_model,
        answer_model=settings.answer_model,
        answer_provider=settings.answer_provider_preferences,
        answer_reasoning_effort=settings.answer_reasoning_effort,
        answer_timeout_seconds=settings.answer_call_timeout_seconds,
        answer_max_requests=settings.answer_max_requests,
        extract_model=settings.extract_model,
        extract_provider=settings.extract_provider_preferences,
        extract_timeout_seconds=settings.extract_call_timeout_seconds,
        extract_reasoning_effort=settings.extract_reasoning_effort,
        history_turns=settings.chat_history_turns,
    )


def build_activity_stores(
    sports: SportRegistry, max_options: int = 5, *, clock: ClockPort | None = None
) -> ActivityStores:
    """Where each sport keeps its activities (ADR-0032): its own tables where it has them,
    otherwise the session's payload. `max_options` is `max_clarification_options`, the most
    places a band question offers at once (ticket #431); `clock` dates a machine's use
    (ADR-0037, ticket #676), the wall clock unless a test freezes it."""
    gym = GymActivityStore(max_options=max_options, clock=clock or UtcClock())
    cycling = SqlAlchemyCyclingActivityStore()
    return ActivityStores(sports, {"gym": gym, "cycling": cycling})


def build_gym_exercises(
    settings: Settings,
    session_factory: Callable[[], AsyncSession],
    conversation: ConversationModelPort,
    decisions: DecisionGatewayPort,
    *,
    sports: SportRegistry,
    calls_repository: LlmCallsRepositoryPort,
    http_client: httpx2.AsyncClient,
    clock: ClockPort,
    budget: ModelCallBudget | None,
) -> ResolveExercises:
    """The gym exercise name settler shared by `build_draft_settlers` and photo resolution
    (ADR-0031, ADR-0037)."""
    return ResolveExercises(
        build_exercise_names(
            settings,
            session_factory,
            sports,
            calls_repository=calls_repository,
            http_client=http_client,
            clock=clock,
            budget=budget,
        ),
        JevExercisePicker(decisions, threshold=settings.exercise_pick_threshold),
        question=conversation.exercise_question,
        limits=ResolutionLimits(
            near_match=settings.exercise_near_match_threshold,
            candidate_floor=settings.exercise_candidate_floor,
            shortlist_size=min(
                settings.exercise_shortlist_size, settings.max_clarification_options - 1
            ),
            machine_match_threshold=settings.machine_match_threshold,
        ),
        machines=SqlAlchemyMachineRepository(session_factory),
    )


def build_draft_settlers(
    settings: Settings,
    session_factory: Callable[[], AsyncSession],
    conversation: ConversationModelPort,
    decisions: DecisionGatewayPort,
    *,
    sports: SportRegistry,
    calls_repository: LlmCallsRepositoryPort,
    http_client: httpx2.AsyncClient,
    clock: ClockPort,
    budget: ModelCallBudget | None,
) -> Mapping[str, DraftSettlerPort]:
    """What each sport settles on its drafts: the gym's exercise names (ADR-0031, tickets #397
    and #399). "Keep my name" takes one of the card's `max_clarification_options`."""
    return {
        "gym": build_gym_exercises(
            settings,
            session_factory,
            conversation,
            decisions,
            sports=sports,
            calls_repository=calls_repository,
            http_client=http_client,
            clock=clock,
            budget=budget,
        )
    }


def build_machine_reader(
    settings: Settings, sports: SportRegistry, gateway: LlmGatewayPort
) -> LlmMachineReader:
    """`gym.machine_read` on the budgeted gateway (ADR-0037, #680, #686)."""
    return LlmMachineReader(
        registry=build_prompt_registry(_PROMPTS_ROOT, sports),
        gateway=gateway,
        call=MachineReadCall(
            model=settings.machine_read_model,
            provider=settings.machine_read_provider_preferences,
            reasoning_effort=settings.machine_read_reasoning_effort,
            timeout_seconds=settings.machine_read_call_timeout_seconds,
        ),
    )


def build_machine_resolver(
    settings: Settings,
    session_factory: Callable[[], AsyncSession],
    conversation: ConversationModelPort,
    decisions: DecisionGatewayPort,
    exercises: ResolveExercises,
) -> ResolveMachine:
    """Machine-first photo resolution on `SqlAlchemyMachineRepository` and budgeted Jev
    (ADR-0037, #681, #686)."""
    return ResolveMachine(
        machines=SqlAlchemyMachineRepository(session_factory),
        machine_picker=JevMachinePicker(decisions, threshold=settings.machine_pick_threshold),
        exercises=exercises,
        machine_question=conversation.machine_question,
        not_a_machine_question=conversation.not_a_machine_question,
        limits=MachineResolutionLimits(
            match_threshold=settings.machine_match_threshold,
            shortlist_size=min(
                settings.exercise_shortlist_size, settings.max_clarification_options - 1
            ),
        ),
    )


def build_exercise_names(
    settings: Settings,
    session_factory: Callable[[], AsyncSession],
    sports: SportRegistry,
    *,
    calls_repository: LlmCallsRepositoryPort,
    http_client: httpx2.AsyncClient,
    clock: ClockPort,
    budget: ModelCallBudget | None,
) -> ExerciseNamesPort:
    """The names the gym resolves against: the catalogue and the athlete's own exercises, with
    the catalogue's search as the shortlist's third input when `EXERCISE_SEARCH_ENABLED` is on
    (ADR-0031, #429). The app and the smoke set's live cases build it here, so they can't drift.

    The search's embedding call runs on the log path, outside any tool loop's slot, so the app
    passes its `budget` and the call is charged like a text or decision call (ADR-0029); evals
    pass none, as their gateways are not capped."""
    exercises = SqlAlchemyExerciseRepository(session_factory)
    if not settings.exercise_search_enabled:
        return exercises
    embeddings: QueryEmbeddingPort = build_query_embeddings(
        settings, calls_repository=calls_repository, http_client=http_client
    )
    if budget is not None:
        embeddings = BudgetedQueryEmbeddings(embeddings, budget)
    return SearchedExerciseNames(
        exercises,
        KnowledgeExerciseSearch(
            build_knowledge_search(
                settings,
                session_factory,
                sports,
                calls_repository=calls_repository,
                http_client=http_client,
                embeddings=embeddings,
            ),
            chunks=2 * settings.knowledge_search_depth,
        ),
        exercises,
        timeout_seconds=settings.exercise_search_timeout_seconds,
        name_match=settings.exercise_name_match_floor,
        clock=clock,
    )


def build_onboarding_reader(
    settings: Settings,
    sports: SportRegistry,
    gateway: LlmGatewayPort,
    clock: ClockPort,
    *,
    decisions: DecisionGatewayPort,
) -> LlmOnboardingReader:
    """The onboarding reads' one settings group (ADR-0028), with Jev picking each goal's kind in
    the goals read (`goal_kind`, the #618 amendment) on the budgeted decision gateway."""
    return LlmOnboardingReader(
        registry=build_prompt_registry(_PROMPTS_ROOT, sports),
        gateway=gateway,
        clock=clock,
        model=settings.onboarding_model,
        provider=settings.onboarding_provider_preferences,
        reasoning_effort=settings.onboarding_reasoning_effort,
        timeout_seconds=settings.onboarding_call_timeout_seconds,
        goal_kinds=JevGoalKind(decisions, threshold=settings.goal_kind_threshold),
    )


def build_simple_howto(
    settings: Settings,
    session_factory: Callable[[], AsyncSession],
    sports: SportRegistry,
    *,
    gateway: LlmGatewayPort,
    decisions: DecisionGatewayPort,
    clock: ClockPort,
) -> WriteSimpleHowto:
    """The beginner how-to, written the first time a card shows a catalogue exercise (ADR-0031,
    #589) and checked by Jev before it is stored (#591). The app passes its budgeted gateways, so
    both calls count against the athlete's budget (ADR-0029). The exercise card's how-to route
    runs it (#592)."""
    return WriteSimpleHowto(
        texts=SqlAlchemyExerciseSimpleTextRepository(session_factory),
        writer=LlmSimpleHowtoWriter(
            registry=build_prompt_registry(_PROMPTS_ROOT, sports),
            gateway=gateway,
            call=SimpleHowtoCall(
                model=settings.simple_howto_model,
                provider=settings.simple_howto_provider_preferences,
                reasoning_effort=settings.simple_howto_reasoning_effort,
                timeout_seconds=settings.exercise_simple_howto_timeout_seconds,
            ),
        ),
        check=JevSimpleHowtoCheck(
            decisions,
            thresholds=HowtoCheckThresholds(
                keeps_cues=settings.exercise_simple_howto_check_threshold,
                adds_nothing=settings.exercise_simple_howto_check_adds_threshold,
            ),
        ),
        clock=clock,
        max_chars=settings.exercise_simple_howto_max_chars,
    )


@dataclass(frozen=True, slots=True)
class CardPictureCalls:
    """What the exercise card's drawn picture calls through: the app's budgeted text and decision
    gateways, the shared budget the image call is charged to as well, and the client the image
    call goes out on (ADR-0029, ADR-0031 *Picture on the card*)."""

    gateway: LlmGatewayPort
    decisions: DecisionGatewayPort
    budget: ModelCallBudget
    calls_repository: LlmCallsRepositoryPort
    http_client: httpx2.AsyncClient


def build_card_pictures(
    settings: Settings,
    session_factory: Callable[[], AsyncSession],
    sports: SportRegistry,
    *,
    calls: CardPictureCalls,
    card_media: ExerciseCardMedia,
    clock: ClockPort,
) -> CardPictures | None:
    """The exercise card's missing picture, drawn once when a card shows a drawable candidate
    (ADR-0031 *Picture on the card*, #643). Its brief, check and image each count against the
    athlete's budget, and the day's picture spend against `IMAGE_GENERATION_DAILY_CAP_USD`. None
    while the media bucket or `MEDIA_PUBLIC_BASE_URL` is unset: no picture could be shown."""
    storage = build_media_storage(settings)
    if storage is None or settings.media_public_base_url is None:
        return None
    media = SqlAlchemyCardPictureRepository(session_factory)
    draw = DrawCardPicture(
        CardPicturePorts(
            media=media,
            spend=SqlAlchemyPictureDaySpend(
                session_factory,
                picture_template=PICTURE_TEMPLATE_ID,
                other_templates=(PICTURE_BRIEF_TEMPLATE_ID, PICTURE_BRIEF_CHECK_ID),
            ),
            briefs=LlmPictureBriefWriter(
                registry=build_prompt_registry(_PROMPTS_ROOT, sports),
                gateway=calls.gateway,
                model=settings.picture_brief_model,
            ),
            brief_check=JevPictureBriefCheck(
                calls.decisions,
                thresholds=BriefCheckThresholds(
                    same_movement=settings.picture_brief_check_movement_threshold,
                    keeps_rules=settings.picture_brief_check_rules_threshold,
                ),
            ),
            images=BudgetedImageGeneration(
                OpenRouterImageGenerator(
                    api_key=settings.openrouter_api_key.get_secret_value(),
                    model=settings.image_generation_model,
                    timeout_seconds=settings.image_generation_timeout_seconds,
                    calls_repository=calls.calls_repository,
                    http_client=calls.http_client,
                ),
                calls.budget,
            ),
            storage=storage,
        ),
        limits=CardPictureLimits(
            enabled=settings.exercise_card_pictures_enabled,
            daily_cap_usd=settings.image_generation_daily_cap_usd,
            price_usd=settings.image_generation_price_usd,
        ),
        clock=clock,
        model=image_model_source_ref(settings.image_generation_model),
    )
    return CardPictures(media=media, draw=draw, card_media=card_media)


def build_card_picture_flag(
    settings: Settings,
    session_factory: Callable[[], AsyncSession],
    feedback: FeedbackRecorder,
    clock: ClockPort,
) -> CardPictureFlag:
    """ "Looks wrong" on a picture drawn on the exercise card (ADR-0031 *Picture on the card*,
    #644): the admin's takedown path, quarantine and cache purge, with one `picture_flagged`
    event."""
    media = SqlAlchemyExerciseMediaRepository(session_factory)
    return CardPictureFlag(
        media=media,
        takedown=build_media_takedown(settings, media, build_media_quarantine(settings), clock),
        feedback=feedback,
    )


def build_media_quarantine(settings: Settings) -> MediaQuarantine:
    return MediaQuarantine(
        media=build_media_storage(settings), uploads=build_uploads_storage(settings)
    )


def build_media_takedown(
    settings: Settings,
    media: SqlAlchemyExerciseMediaRepository,
    quarantine: MediaQuarantine,
    clock: ClockPort,
) -> MediaTakedown:
    """The takedown path (ADR-0031 *removed*), shared by the admin's Remove and the card's
    flag: hide the link, quarantine the object, purge its public URL."""
    return MediaTakedown(
        media=media,
        quarantine=quarantine,
        clock=clock,
        public_base_url=settings.media_public_base_url,
        cdn=build_cdn_cache(settings),
    )


def build_exercise_media_review(
    settings: Settings, session_factory: Callable[[], AsyncSession], clock: ClockPort
) -> ExerciseMediaReview:
    media = SqlAlchemyExerciseMediaRepository(session_factory)
    quarantine = build_media_quarantine(settings)
    return ExerciseMediaReview(
        media=media,
        public_base_url=settings.media_public_base_url,
        quarantine=quarantine,
        takedown=build_media_takedown(settings, media, quarantine, clock),
    )


def build_uploads_storage(settings: Settings) -> ObstoreObjectStorage | None:
    """The `uploads` bucket from `OBJECT_STORAGE_*`, or None while they are unset (ADR-0033):
    the app then lists sources and refuses uploads, and the worker refuses to start."""
    return _bucket_storage(settings, settings.object_storage_uploads_bucket)


def build_media_storage(settings: Settings) -> ObstoreObjectStorage | None:
    """The `media` bucket for catalogue pictures (ADR-0031, ADR-0033), on the same service and
    keys as `uploads`, or None while `OBJECT_STORAGE_MEDIA_BUCKET` is unset."""
    return _bucket_storage(settings, settings.object_storage_media_bucket)


def build_cdn_cache(settings: Settings) -> CloudflareCdnCache | None:
    """The Cloudflare purge for a removed picture (ADR-0031, #557), or None while
    `CLOUDFLARE_ZONE_ID` and `CLOUDFLARE_PURGE_TOKEN` are unset (`make start`): Remove then
    skips the purge and logs it."""
    zone_id = settings.cloudflare_zone_id
    token = settings.cloudflare_purge_token
    if zone_id is None or token is None:
        return None
    return CloudflareCdnCache(
        zone_id=zone_id,
        token=token.get_secret_value(),
        timeout_seconds=settings.cloudflare_purge_timeout_seconds,
    )


def _bucket_storage(settings: Settings, bucket: str | None) -> ObstoreObjectStorage | None:
    endpoint = settings.object_storage_endpoint
    access_key_id = settings.object_storage_access_key_id
    secret_access_key = settings.object_storage_secret_access_key
    if endpoint is None or access_key_id is None or secret_access_key is None or bucket is None:
        return None
    return ObstoreObjectStorage(
        endpoint=endpoint,
        region=settings.object_storage_region,
        access_key_id=access_key_id.get_secret_value(),
        secret_access_key=secret_access_key.get_secret_value(),
        bucket=bucket,
        timeout_seconds=settings.object_storage_timeout_seconds,
    )


def build_query_embeddings(
    settings: Settings,
    *,
    calls_repository: LlmCallsRepositoryPort,
    http_client: httpx2.AsyncClient,
) -> OpenRouterEmbeddingGateway:
    """The embedding gateway a search query goes through, at `KNOWLEDGE_QUERY_TIMEOUT_SECONDS`
    (shorter than ingestion's)."""
    return OpenRouterEmbeddingGateway(
        api_key=settings.openrouter_api_key.get_secret_value(),
        model=settings.embedding_model,
        dimensions=settings.embedding_dim,
        provider=settings.embedding_provider_preferences,
        timeout_seconds=settings.knowledge_query_timeout_seconds,
        calls_repository=calls_repository,
        http_client=http_client,
    )


def build_knowledge_search(
    settings: Settings,
    session_factory: Callable[[], AsyncSession],
    sports: SportRegistry,
    *,
    calls_repository: LlmCallsRepositoryPort,
    http_client: httpx2.AsyncClient,
    embeddings: QueryEmbeddingPort | None = None,
    decisions: DecisionGatewayPort | None = None,
) -> KnowledgeSearch:
    """`search_knowledge`'s use case (ADR-0036, #424 amendment). Its query embedding isn't
    charged to ADR-0029's budget separately by default: it runs inside a specialist's tool loop,
    which already holds one slot. A caller outside a loop passes `embeddings` already wrapped in
    the budget (`build_exercise_names`). When `decisions` is given, candidate passages are gated
    through `JevPassageRelevance` when `gate_relevance=True` (ADR-0036 #716 amendment). The caller
    owns `http_client` and closes it (`query_http_client`)."""
    return KnowledgeSearch(
        embeddings=embeddings
        or build_query_embeddings(
            settings, calls_repository=calls_repository, http_client=http_client
        ),
        repository=SqlAlchemyKnowledgeSearch(session_factory),
        sports=sports,
        embedding_model=settings.embedding_model,
        depth=settings.knowledge_search_depth,
        relevance=(
            JevPassageRelevance(decisions, threshold=settings.passage_relevance_threshold)
            if decisions is not None
            else None
        ),
    )


def build_exercise_picture_service(
    settings: Settings,
    session_factory: Callable[[], AsyncSession],
    *,
    http_client: httpx2.AsyncClient,
    search_http_client: httpx2.AsyncClient,
    brief_writer: PictureBriefWriterPort | None = None,
    decisions: DecisionGatewayPort | None = None,
) -> ExercisePictureService:
    """One `generate-exercise-picture` run (ADR-0031 *Picture generation*, #533). Its calls go
    through `RunSpend`, built here per run, so only this run's costs count toward
    `IMAGE_GENERATION_SPEND_CAP_USD`. Jev's brief check (#642) is the exception: its row is
    written to `llm_calls` directly, outside `RunSpend`, since a decision row carries no cost and
    an unknown cost would stop every run (#642 D1). Admin-run, so no gateway is wrapped in
    ADR-0029's budget (ADR-0031, owner-directed 2026-11-08). The caller owns both clients and
    closes them: `http_client` carries the brief, the check and the image, `search_http_client`
    the search's embedding call (`query_http_client`). `brief_writer` and `decisions` are for
    tests."""
    sports = default_sport_registry()
    calls = SqlAlchemyLlmCallsRepository(session_factory)
    spend = RunSpend(calls)
    briefs = brief_writer or LlmPictureBriefWriter(
        registry=build_prompt_registry(_PROMPTS_ROOT, sports),
        gateway=OpenRouterGateway(settings, spend, http_client=http_client),
        model=settings.picture_brief_model,
    )
    ports = PicturePorts(
        admins=SqlAlchemyUsersRepository(session_factory),
        subjects=SqlAlchemyPictureSubjectsRepository(session_factory),
        search=build_knowledge_search(
            settings,
            session_factory,
            sports,
            calls_repository=spend,
            http_client=search_http_client,
        ),
        briefs=briefs,
        images=OpenRouterImageGenerator(
            api_key=settings.openrouter_api_key.get_secret_value(),
            model=settings.image_generation_model,
            timeout_seconds=settings.image_generation_timeout_seconds,
            calls_repository=spend,
            http_client=http_client,
        ),
        brief_check=JevPictureBriefCheck(
            decisions or OpenRouterDecisionGateway(settings, calls, http_client=http_client),
            thresholds=BriefCheckThresholds(
                same_movement=settings.picture_brief_check_movement_threshold,
                keeps_rules=settings.picture_brief_check_rules_threshold,
            ),
        ),
    )
    return ExercisePictureService(
        ports,
        spend=spend,
        limits=PictureSpendLimits(
            cap_usd=settings.image_generation_spend_cap_usd,
            price_usd=settings.image_generation_price_usd,
        ),
        admin_emails=settings.admin_emails,
    )


def build_exercise_picture_store(
    settings: Settings,
    session_factory: Callable[[], AsyncSession],
    *,
    storage: ObjectStoragePort,
) -> StoreExercisePicture:
    """`generate-exercise-picture --store` (ADR-0031, #535): the picture goes to the media bucket
    `storage` (from `build_media_storage`), and its asset and `suggested` link to the tables."""
    return StoreExercisePicture(
        storage=storage,
        media=SqlAlchemyExerciseMediaRepository(session_factory),
        clock=UtcClock(),
        model=image_model_source_ref(settings.image_generation_model),
    )


def build_wger_picture_import(
    settings: Settings,
    session_factory: Callable[[], AsyncSession],
    *,
    storage: ObjectStoragePort,
    http_client: httpx2.AsyncClient,
    sport_id: str = GYM_SPORT_ID,
    decisions: DecisionGatewayPort | None = None,
) -> ImportWgerPictures:
    """`import-wger-pictures` (ADR-0031's #552 and #555 amendments): wger's gym pictures,
    shortlisted against the shared catalogue at `EXERCISE_CANDIDATE_FLOOR` (at most
    `EXERCISE_SHORTLIST_SIZE`), linked only on Jev's pick at `EXERCISE_PICK_THRESHOLD`, stored in
    the media bucket `storage` as `suggested` media. Admin-run, so the decision gateway is not
    wrapped in ADR-0029's budget; `--limit` bounds its calls, each written to `llm_calls` under the
    admin. `http_client`, owned and closed by the caller, carries wger and Jev. `sport_id` and
    `decisions` are for tests."""
    gateway = decisions or OpenRouterDecisionGateway(
        settings, SqlAlchemyLlmCallsRepository(session_factory), http_client=http_client
    )
    return ImportWgerPictures(
        wger=HttpxWgerImages(
            http_client=http_client,
            base_url=settings.wger_base_url,
            timeout_seconds=settings.wger_timeout_seconds,
        ),
        catalogue=SqlAlchemyCatalogueMatch(session_factory),
        picker=JevExercisePicker(gateway, threshold=settings.exercise_pick_threshold),
        media=SqlAlchemyExerciseMediaRepository(session_factory),
        storage=storage,
        sport_id=sport_id,
        limits=ShortlistLimits(
            floor=settings.exercise_candidate_floor, size=settings.exercise_shortlist_size
        ),
    )


async def resolve_operator_admin(
    settings: Settings, session_factory: Callable[[], AsyncSession], email: str
) -> UUID | None:
    """The user ID of the admin an operator command names: listed in `ADMIN_EMAILS` and active
    (ADR-0031, #533, #555); `None` otherwise."""
    return await resolve_active_admin(
        email,
        admin_emails=settings.admin_emails,
        users=SqlAlchemyUsersRepository(session_factory),
    )


def build_app_mcp_server(
    settings: Settings,
    session_factory: Callable[[], AsyncSession],
    sports: SportRegistry,
    *,
    training_sessions: SqlAlchemyTrainingSessionRepository,
    calls_repository: LlmCallsRepositoryPort,
    http_client: httpx2.AsyncClient,
    clock: ClockPort,
    decisions: DecisionGatewayPort | None = None,
) -> FastMCP:
    """The app's MCP server with every tool (ADR-0010), for the specialists' toolset and for
    `scripts/search_knowledge.py`. `http_client` carries the search's embedding calls, from
    `query_http_client`; the caller closes it. When `decisions` is given, `search_knowledge`
    gates candidate passages through `JevPassageRelevance` (ADR-0036 #716 amendment)."""
    exercise_repository = SqlAlchemyExerciseRepository(session_factory)
    exercise_history = SqlAlchemyExerciseHistory(session_factory)
    return build_mcp_server(
        TrainingHistory(training_sessions, sports, training_sessions),
        build_exercise_finder(
            settings,
            session_factory,
            sports,
            calls_repository=calls_repository,
            http_client=http_client,
            clock=clock,
        ),
        ExerciseTrainingHistory(exercise_repository, exercise_history),
        knowledge=build_knowledge_search(
            settings,
            session_factory,
            sports,
            calls_repository=calls_repository,
            http_client=http_client,
            decisions=decisions,
        ),
        plans=ActivePlanReader(SqlAlchemyPlansRepository(session_factory), sports),
    )


def build_exercise_finder(
    settings: Settings,
    session_factory: Callable[[], AsyncSession],
    sports: SportRegistry,
    *,
    calls_repository: LlmCallsRepositoryPort,
    http_client: httpx2.AsyncClient,
    clock: ClockPort,
) -> ExerciseFinder:
    """`find_exercise`'s use case, shortlisting through the same names a log does, the catalogue
    search included while `EXERCISE_SEARCH_ENABLED` is on (#508). No budget: the tool runs inside
    a specialist's tool loop, which holds one slot (ADR-0031's #429 amendment)."""
    exercise_repository = SqlAlchemyExerciseRepository(session_factory)
    return ExerciseFinder(
        exercise_repository,
        ResolutionLimits(
            near_match=settings.exercise_near_match_threshold,
            candidate_floor=settings.exercise_candidate_floor,
            shortlist_size=settings.exercise_shortlist_size,
        ),
        SqlAlchemyExerciseHistory(session_factory),
        names=build_exercise_names(
            settings,
            session_factory,
            sports,
            calls_repository=calls_repository,
            http_client=http_client,
            clock=clock,
            budget=None,
        ),
    )


def query_http_client(
    settings: Settings, *, transport: httpx2.AsyncBaseTransport | None = None
) -> httpx2.AsyncClient:
    """The client for `search_knowledge`'s embedding calls, at `KNOWLEDGE_QUERY_TIMEOUT_SECONDS`.
    `transport` is for tests."""
    return httpx2.AsyncClient(timeout=settings.knowledge_query_timeout_seconds, transport=transport)


def build_ingest_spans(
    settings: Settings, span_exporter: SpanExporter | None = None
) -> IngestSpansPort:
    """`ai-trainer ingest-worker`'s traces, one per source, off by default (ADR-0030, #826).

    Not made global, and no SQLAlchemy, httpx or Pydantic AI instrumentation: an idle poll's
    query would be a trace of its own, and a URL or a statement isn't an ID, a count or an
    outcome. `span_exporter` is for tests, as in `_build_tracer_provider`."""
    provider = _build_tracer_provider(settings, span_exporter)
    if provider is None:
        return NO_INGEST_SPANS
    return OtelIngestSpans(
        provider.get_tracer("ai_trainer", settings.app_version), shutdown=provider.shutdown
    )


def build_knowledge_ingestion(
    settings: Settings,
    storage: ObjectStoragePort,
    session_factory: Callable[[], AsyncSession],
    *,
    sleep: Callable[[float], Awaitable[None]],
    spans: IngestSpansPort = NO_INGEST_SPANS,
    embedding_transport: httpx2.AsyncBaseTransport | None = None,
    pmc_transport: httpx2.AsyncBaseTransport | None = None,
) -> KnowledgeIngestion:
    """`ai-trainer ingest-worker`'s worker, outside the web process (ADR-0036). Its embedding
    calls are outside ADR-0029's per-user budget, bounded by its concurrency of 1; each still
    writes its `llm_calls` row. An approved PMC article's JATS is fetched from PMC's bucket by
    its PMC ID (#463)."""
    embeddings = OpenRouterEmbeddingGateway(
        api_key=settings.openrouter_api_key.get_secret_value(),
        model=settings.embedding_model,
        dimensions=settings.embedding_dim,
        provider=settings.embedding_provider_preferences,
        timeout_seconds=settings.embedding_call_timeout_seconds,
        calls_repository=SqlAlchemyLlmCallsRepository(session_factory),
        http_client=httpx2.AsyncClient(
            transport=embedding_transport, timeout=settings.embedding_call_timeout_seconds
        ),
    )
    clock = UtcClock()
    repository = SqlAlchemyKnowledgeIngestionRepository(session_factory)
    return KnowledgeIngestion(
        repository=repository,
        storage=storage,
        pmc=PmcSourceFile(
            files=PmcCloudFiles(
                metadata=PmcCloudMetadata(
                    bucket_url=settings.pmc_bucket_url,
                    timeout_seconds=settings.pmc_timeout_seconds,
                    transport=pmc_transport,
                ),
                bucket_url=settings.pmc_bucket_url,
                timeout_seconds=settings.pmc_jats_timeout_seconds,
                max_bytes=PMC_JATS_MAX_BYTES,
                transport=pmc_transport,
            ),
            storage=storage,
            repository=repository,
        ),
        readers=DocumentReaders(),
        chunker=Chunker(
            max_words=settings.knowledge_chunk_max_words,
            min_words=settings.knowledge_chunk_min_words,
        ),
        embeddings=embeddings,
        clock=clock,
        sleep=sleep,
        batch_size=settings.knowledge_embedding_batch_size,
        max_attempts=settings.knowledge_embedding_max_attempts,
        lease=timedelta(seconds=settings.knowledge_ingest_lease_seconds),
        max_takeovers=settings.knowledge_ingest_max_takeovers,
        catalogue=CatalogueIngestion(
            repository=SqlAlchemyCatalogueChunks(session_factory),
            embeddings=embeddings,
            clock=clock,
            sleep=sleep,
            batch_size=settings.knowledge_embedding_batch_size,
            max_attempts=settings.knowledge_embedding_max_attempts,
            model=settings.embedding_model,
            spans=spans,
        ),
        spans=spans,
    )


def build_knowledge_sources(
    settings: Settings,
    session_factory: Callable[[], AsyncSession],
    clock: ClockPort,
    sports: SportRegistry,
) -> KnowledgeSources:
    """The admin's knowledge uploads (ADR-0033). Without the `OBJECT_STORAGE_*` settings the
    page still lists sources and refuses an upload, so a release never waits on the keys."""
    storage = build_uploads_storage(settings)
    return KnowledgeSources(
        sources=SqlAlchemyKnowledgeSourcesRepository(session_factory),
        storage=storage,
        clock=clock,
        max_upload_bytes=settings.knowledge_max_upload_mb * 1024 * 1024,
        sports=[sport.id for sport in sports.all()],
    )


def build_intervals_oauth(
    settings: Settings, client_kwargs: Mapping[str, object] | None
) -> AuthlibIntervalsOAuthClient | None:
    """None until the client ID, its secret and the token encryption key are all set (ADR-0040),
    which leaves connecting unavailable."""
    if (
        settings.intervals_client_id is None
        or settings.intervals_client_secret is None
        or settings.external_token_encryption_key is None
    ):
        return None
    oauth = OAuth()
    oauth.register(
        "intervals",
        client_id=settings.intervals_client_id,
        client_secret=settings.intervals_client_secret.get_secret_value(),
        authorize_url=AUTHORIZE_URL,
        access_token_url=TOKEN_URL,
        client_kwargs={
            **(client_kwargs or {}),
            "scope": SCOPE,
            # Intervals.icu documents them in the form body; Authlib's default is a header.
            "token_endpoint_auth_method": "client_secret_post",
        },
    )
    return AuthlibIntervalsOAuthClient(oauth.intervals)


def build_external_connections(
    settings: Settings, session_factory: Callable[[], AsyncSession]
) -> SqlAlchemyExternalConnectionRepository:
    key = settings.external_token_encryption_key
    return SqlAlchemyExternalConnectionRepository(
        session_factory, cipher=None if key is None else Fernet(key.get_secret_value())
    )


def build_intervals_http(client_kwargs: Mapping[str, object] | None) -> httpx2.AsyncClient:
    """For the API calls; Authlib keeps its own client for the OAuth exchange. Each request sets
    its own timeout."""
    transport = (client_kwargs or {}).get("transport")
    assert transport is None or isinstance(transport, httpx2.AsyncBaseTransport)
    return httpx2.AsyncClient(transport=transport)


def build_cycling_sync(
    session_factory: Callable[[], AsyncSession],
    sports: SportRegistry,
    *,
    platform: CyclingPlatformPort,
    connections: ExternalConnectionsPort,
    clock: ClockPort,
    retention_days: int,
) -> SyncCyclingRides:
    reply = TemplateRef(RIDES_IMPORTED_TEMPLATE_ID, _RIDES_IMPORTED_VERSION)
    registry = build_prompt_registry(_PROMPTS_ROOT, sports)
    return SyncCyclingRides(
        platform=platform,
        connections=connections,
        imports=SqlAlchemyRideImportRepository(session_factory),
        clock=clock,
        reply=FixedReply(text=registry.load_fixed_reply(reply.id, reply.version), template=reply),
        retention_days=retention_days,
    )


def build_routing_decisions(
    settings: Settings, session_factory: Callable[[], AsyncSession]
) -> RoutingDecisionLog:
    """What a listed account's replies decided (ADR-0039), for the app and the daily purge."""
    return RoutingDecisionLog(
        SqlAlchemyRoutingDecisionRepository(session_factory),
        user_ids=settings.routing_decision_user_ids,
        sports=default_sport_registry(),
    )


def create_app(  # noqa: PLR0915 -- composition root: objects are built only here (ADR-0003)
    settings: Settings,
    *,
    span_exporter: SpanExporter | None = None,
    metric_reader: MetricReader | None = None,
    google_client_kwargs: Mapping[str, object] | None = None,
    intervals_client_kwargs: Mapping[str, object] | None = None,
) -> FastAPI:
    """`span_exporter` and `metric_reader` let tests keep spans and metrics in memory;
    production always exports both over OTLP. `google_client_kwargs` and
    `intervals_client_kwargs` let a test hand the Google and Intervals.icu clients an
    in-process transport; production never passes them (#383, #853)."""
    engine = build_engine(str(settings.database_url))
    resource = _build_resource(settings)
    meter_provider = _build_meter_provider(settings, resource, metric_reader)
    metrics: MetricsPort = (
        NO_METRICS
        if meter_provider is None
        else OtelMetrics(meter_provider.get_meter("ai_trainer", settings.app_version))
    )

    # The onboarding's background reads, held so none is collected mid-read (ADR-0028).
    reads = BackgroundReads()
    search_http = query_http_client(settings)
    # The exercise card's picture calls (#643).
    picture_http = httpx2.AsyncClient(timeout=settings.image_generation_timeout_seconds)
    intervals_http = build_intervals_http(intervals_client_kwargs)
    decisions_http = create_async_httpx2_client()

    session_factory = build_session_factory(engine)
    routing_decisions = build_routing_decisions(settings, session_factory)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # Deletes what is stored for an account no longer listed (ADR-0039 invariant 1); a
        # failure is logged and the daily purge tries again.
        await routing_decisions.sync_accounts()
        yield
        await routing_decisions.drain()
        # A read cut off here stays `pending`; the summary reads it again (ADR-0028).
        await reads.close()
        await search_http.aclose()
        await picture_http.aclose()
        await intervals_http.aclose()
        await decisions_http.aclose()
        # Closes the SQLAlchemy pool's connections on shutdown; a fresh engine is otherwise
        # opened by every `create_app` call, so a repeatedly-constructed app (a reload worker,
        # or a test that never uses the app as a context manager) would leak idle connections.
        await engine.dispose()

    app = FastAPI(title="ai-trainer", lifespan=lifespan)
    app.state.settings = settings
    app.state.sport_registry = default_sport_registry()
    # Signs Authlib's transient OAuth-state cookie only; distinct from the app's own
    # PostgreSQL-backed session cookie set by the auth router (ADR-0005).
    app.add_middleware(
        SessionMiddleware,
        secret_key=settings.session_secret_key.get_secret_value(),
        https_only=settings.session_cookie_secure,
    )

    users = SqlAlchemyUsersRepository(session_factory)
    sessions = SqlAlchemySessionsRepository(session_factory)
    status_changer = SqlAlchemyUserStatusChanger(session_factory)
    onboarding = SqlAlchemyOnboardingRepository(session_factory)
    chat = SqlAlchemyChatRepository(session_factory)
    clock = UtcClock()
    templates = build_templates()
    register_error_handlers(app, templates)

    # Gates every route but the exemptions it names for itself (sign-in, callback, sign-out,
    # health, static) on an `active` user, resolved fresh on every request (ADR-0005
    # invariants 2 and 7, ticket #14).
    app.add_middleware(
        ActiveUserGateMiddleware,
        users=users,
        sessions=sessions,
        clock=clock,
        templates=templates,
        admin_emails=settings.admin_emails,
    )
    # Outermost among the two: runs before the gate above, so `request.state.csrf_token` is
    # already set when the gate renders the unauthorized/status pages (ADR-0005 invariant 3,
    # ticket #15).
    app.add_middleware(
        CsrfMiddleware,
        secret_key=settings.csrf_secret_key.get_secret_value().encode(),
        templates=templates,
    )

    health_port = PsycopgDatabaseHealth(str(settings.database_url))
    app.include_router(build_health_router(health_port))
    sport_registry = app.state.sport_registry
    activity_stores = build_activity_stores(
        sport_registry, settings.max_clarification_options, clock=clock
    )
    llm_calls = MeteredLlmCallsRepository(SqlAlchemyLlmCallsRepository(session_factory), metrics)
    debug_log = build_debug_log(settings, clock)
    # One budget for text calls and decision calls (ADR-0029). Evals build their own gateways.
    budget = ModelCallBudget(
        clock,
        per_hour=settings.llm_calls_per_user_per_hour,
        in_flight=settings.llm_calls_in_flight_per_user,
        metrics=metrics,
    )
    decisions = BudgetedDecisionGateway(
        OpenRouterDecisionGateway(
            settings, llm_calls, debug_log=debug_log, http_client=decisions_http
        ),
        budget,
    )
    training_sessions = SqlAlchemyTrainingSessionRepository(session_factory, stores=activity_stores)
    # The MCP server in process, which the answer specialists read through (ADR-0010). Nothing
    # mounts it over HTTP: that waits for an amendment on how tokens are issued.
    app.state.mcp_toolset = build_toolset(
        build_app_mcp_server(
            settings,
            session_factory,
            sport_registry,
            training_sessions=training_sessions,
            calls_repository=llm_calls,
            http_client=search_http,
            clock=clock,
            decisions=decisions,
        )
    )
    prompt_registry = build_prompt_registry(_PROMPTS_ROOT, sport_registry)
    gateway = BudgetedLlmGateway(
        OpenRouterGateway(
            settings,
            llm_calls,
            debug_log=debug_log,
            toolset=app.state.mcp_toolset,
            citations=cited_sources,
            registry=prompt_registry,
        ),
        budget,
    )
    conversation = build_llm_conversation(settings, sport_registry, gateway)
    app.state.simple_howto = build_simple_howto(
        settings,
        session_factory,
        sport_registry,
        gateway=gateway,
        decisions=decisions,
        clock=clock,
    )
    # Content-free feedback events from the athlete's edits, discards, undos, taps and how-to
    # flags (ADR-0034, #593).
    feedback = FeedbackRecorder(SqlAlchemyFeedbackEventsRepository(session_factory), clock=clock)
    gym_exercises = build_gym_exercises(
        settings,
        session_factory,
        conversation,
        decisions,
        sports=sport_registry,
        calls_repository=llm_calls,
        http_client=search_http,
        clock=clock,
        budget=budget,
    )
    gym_sessions = SqlAlchemyGymSessionReader(session_factory)
    gyms = MyGyms(SqlAlchemyVenueRepository(session_factory), clock)
    replies = ReplyServices(
        chat=chat,
        conversations=SqlAlchemyConversationRepository(
            session_factory, clock=clock, retention_days=settings.conversation_retention_days
        ),
        drafts=SqlAlchemySessionDraftRepository(
            session_factory, sport_registry, stores=activity_stores
        ),
        clarifications=SqlAlchemyClarificationRepository(session_factory),
        sessions=training_sessions,
        sports=sport_registry,
        profile=onboarding,
        conversation=conversation,
        # Routes a message with one confident intent before the LLM router (ADR-0020).
        fast_router=JevFastRouter(
            decisions,
            thresholds=RouterFastThresholds(
                multi_request=settings.router_fast_multi_request_threshold,
                intent=settings.router_fast_intent_threshold,
                sport=settings.router_fast_sport_threshold,
                plausible_floor=settings.router_fast_plausible_sport_floor,
                sport_question=settings.router_fast_sport_question_threshold,
            ),
            sport_questions=sport_registry.sure_log_questions(),
        ),
        # Runs alongside the router and can only add the safety intent (ADR-0020, G3).
        safety_screen=JevSafetyScreen(
            decisions,
            threshold=settings.safety_screen_pain_threshold,
        ),
        # Names a training question's sport and whether it asks about the athlete's own plan
        # (ADR-0008 amendments at #421's and #1087's plan gates).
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
        metrics=metrics,
        feedback=feedback,
        decisions=routing_decisions,
        settlers={"gym": gym_exercises},
        band_orders={"gym": SqlAlchemyBandOrder(session_factory)},
        copiers={GYM_SPORT_ID: GymPastSessionCopier(gym_sessions)},
        pending_photos=PendingPhotoStore(clock=clock),
        machine_reader=build_machine_reader(settings, sport_registry, gateway),
        machine_resolver=build_machine_resolver(
            settings, session_factory, conversation, decisions, gym_exercises
        ),
        turn_locks=ReplyTurnLocks(),
        gyms=gyms,
        venue_settlers={CLIMBING_SPORT_ID: ClimbingVenueSettler(gyms)},
    )
    card_media = ExerciseCardMedia(
        media=SqlAlchemyExerciseMediaRepository(session_factory),
        public_base_url=settings.media_public_base_url,
    )
    plans_repository = SqlAlchemyPlansRepository(session_factory)
    plan_creation = PlanCreation(
        sports=sport_registry,
        facts=PlanFacts(
            profiles=onboarding,
            reader=build_onboarding_reader(
                settings, sport_registry, gateway, clock, decisions=decisions
            ),
        ),
        questions=PlanQuestions(
            sports=sport_registry,
            history=training_sessions,
            question_text=partial(fixed_reply, prompt_registry),
        ),
        generator=PlanGenerator(
            sports=sport_registry,
            exercises=build_exercise_names(
                settings,
                session_factory,
                sport_registry,
                calls_repository=llm_calls,
                http_client=search_http,
                clock=clock,
                budget=budget,
            ),
            candidate_floor=settings.exercise_candidate_floor,
            knowledge=build_knowledge_search(
                settings,
                session_factory,
                sport_registry,
                calls_repository=llm_calls,
                http_client=search_http,
                decisions=decisions,
            ),
            writer=LlmPlanWriter(
                registry=prompt_registry,
                gateway=gateway,
                call=PlanGenerateCall(
                    model=settings.plan_generate_model,
                    provider=settings.plan_generate_provider_preferences,
                    reasoning_effort=settings.plan_generate_reasoning_effort,
                    timeout_seconds=settings.plan_generate_timeout_seconds,
                ),
            ),
            guard=PlanSpendGuard(
                spend=SqlAlchemyPlanDaySpend(
                    session_factory, templates=(PLAN_GENERATE_TEMPLATE_ID,)
                ),
                clock=clock,
                daily_cap_usd=settings.plan_generation_daily_cap_usd,
                athlete_limit=DailyLimit(
                    limit=settings.plan_generation_daily_user_limit, clock=clock
                ),
            ),
            clock=clock,
        ),
        plans=plans_repository,
        clock=clock,
    )
    app.include_router(
        build_chat_router(
            templates,
            gyms=gyms,
            chat=chat,
            replies=replies,
            sports=app.state.sport_registry,
            retention_days=settings.conversation_retention_days,
            card_media=card_media,
            card_howtos=CardHowtos(
                texts=SqlAlchemyExerciseSimpleTextRepository(session_factory),
                write=app.state.simple_howto,
                feedback=feedback,
                clock=clock,
            ),
            card_pictures=build_card_pictures(
                settings,
                session_factory,
                sport_registry,
                calls=CardPictureCalls(
                    gateway=gateway,
                    decisions=decisions,
                    budget=budget,
                    calls_repository=llm_calls,
                    http_client=picture_http,
                ),
                card_media=card_media,
                clock=clock,
            ),
            card_picture_flag=build_card_picture_flag(settings, session_factory, feedback, clock),
            # The one daily photo count for the process (ADR-0037 *Limits*).
            machine_photos=MachinePhotos(
                conversations=replies.conversations,
                profile=onboarding,
                limit=MachinePhotoDailyLimit(limit=settings.machine_photo_daily_limit, clock=clock),
                reencoder=PillowPhotoReencoder(),
                max_bytes=settings.machine_photo_max_bytes,
            ),
            machines=SqlAlchemyMachineRepository(session_factory),
            machine_context=SqlAlchemyMachineRepository(session_factory),
            plans=plans_repository,
            plan_creation=plan_creation,
        )
    )
    knowledge = build_knowledge_sources(settings, session_factory, clock, sport_registry)
    admin_tokens = SqlAlchemyAdminTokensRepository(session_factory)
    admin_api_reads = SqlAlchemyAdminApiReadsRepository(session_factory)
    app.include_router(
        build_admin_router(
            templates=templates,
            users=users,
            sessions=sessions,
            status_changer=status_changer,
            knowledge=knowledge,
            tokens=AdminTokens(tokens=admin_tokens, clock=clock, reads=admin_api_reads),
            exercise_media=build_exercise_media_review(settings, session_factory, clock),
            exercise_howtos=HowtoReview(
                texts=SqlAlchemyExerciseSimpleTextRepository(session_factory),
                clock=clock,
                max_chars=settings.exercise_simple_howto_max_chars,
            ),
            sports=sport_registry,
            max_upload_mb=settings.knowledge_max_upload_mb,
        )
    )
    # The token routes (ADR-0036): bearer only, outside the session gate and CSRF.
    app.include_router(
        build_api_router(
            authenticator=TokenAuthenticator(
                tokens=admin_tokens,
                users=users,
                clock=clock,
                admin_emails=settings.admin_emails,
            ),
            knowledge=knowledge,
            staging=KnowledgeStaging(
                sources=SqlAlchemyKnowledgeSourcesRepository(session_factory),
                pmc=PmcCloudMetadata(
                    bucket_url=settings.pmc_bucket_url,
                    timeout_seconds=settings.pmc_timeout_seconds,
                ),
                clock=clock,
                sports=[sport.id for sport in sport_registry.all()],
            ),
            files=FileStaging(
                sources=SqlAlchemyKnowledgeSourcesRepository(session_factory),
                storage=build_uploads_storage(settings),
                clock=clock,
                max_upload_bytes=settings.knowledge_max_upload_mb * 1024 * 1024,
                sports=[sport.id for sport in sport_registry.all()],
            ),
            read_audit=AdminApiReadRecorder(reads=admin_api_reads, clock=clock),
            ops=OpsSummaries(
                ops=SqlAlchemyOpsSummaryRepository(session_factory),
                clock=clock,
                app_version=settings.app_version,
            ),
            field_export=FieldExport(
                chats=SqlAlchemyFieldChatRepository(session_factory),
                decisions=SqlAlchemyRoutingDecisionRepository(session_factory),
                users=users,
                clock=clock,
                retention_days=settings.conversation_retention_days,
                allowed_user_ids=settings.field_export_user_ids,
                decision_user_ids=settings.routing_decision_user_ids,
            ),
        )
    )
    ride_sessions = SqlAlchemyRideSessionReader(session_factory)
    climbing_sessions = SqlAlchemyClimbingSessionReader(session_factory)
    session_editor = SqlAlchemySessionEditor(session_factory, stores=activity_stores, clock=clock)
    session_history = GymSessionHistory(gym_sessions)
    app.include_router(
        build_plans_router(
            templates,
            plans=plans_repository,
            schedule=PlanScheduleService(plans_repository, sport_registry, clock),
            sports=sport_registry,
            clock=clock,
        )
    )
    app.include_router(
        build_plan_detail_router(
            templates,
            logging=PlanLoggingService(
                plan_logging=SqlAlchemyPlanLoggingRepository(session_factory),
                drafts=replies.drafts,
                conversations=replies.conversations,
                chat=chat,
                clock=clock,
                sports=sport_registry,
                card_media=card_media,
                simple_texts=SqlAlchemyExerciseSimpleTextRepository(session_factory),
                exercises=SqlAlchemyExerciseRepository(session_factory),
            ),
            sports=sport_registry,
            clock=clock,
        )
    )
    app.include_router(
        build_history_router(
            templates,
            sports=sport_registry,
            history=SessionHistory(session_history, ride_sessions, climbing_sessions),
            editing=SessionEdit(
                GymSessionEdit(gym_sessions, session_editor),
                RideSessionEdit(ride_sessions, session_editor),
                ClimbingSessionEdit(climbing_sessions, session_editor),
            ),
            deleting=GymSessionDelete(SqlAlchemySessionDeleter(session_factory, clock=clock)),
        )
    )
    app.include_router(
        build_exercise_progress_router(
            templates,
            progress=ExerciseProgress(
                session_history,
                ExerciseTrainingHistory(
                    SqlAlchemyExerciseRepository(session_factory),
                    SqlAlchemyExerciseHistory(session_factory),
                ),
                SqlAlchemyBandOrder(session_factory),
            ),
        )
    )
    app.include_router(
        build_stats_router(
            templates,
            stats=GymStatsService(gym_sessions, clock),
            cycling_stats=CyclingStatsService(ride_sessions, clock),
            report=GymReportService(
                gym_sessions, SqlAlchemyGymReportReader(session_factory), clock
            ),
            cycling_report=CyclingReportService(
                ride_sessions, SqlAlchemyCyclingReportReader(session_factory), clock
            ),
            clock=clock,
        )
    )
    app.include_router(
        build_ai_onboarding_router(
            templates,
            registry=sport_registry,
            answers=onboarding,
            reads=reads,
            reader=build_onboarding_reader(
                settings, sport_registry, gateway, clock, decisions=decisions
            ),
            clock=clock,
            gyms=gyms,
            feedback=feedback,
            goal_kind_decision=DecisionRef(GOAL_KIND_ID, GOAL_KIND_VERSION, ("kind",)),
        )
    )
    app.include_router(
        build_sign_in_router(templates=templates, users=users, sessions=sessions, clock=clock)
    )
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    oauth = OAuth()
    oauth.register(
        "google",
        client_id=settings.google_client_id,
        client_secret=settings.google_client_secret.get_secret_value(),
        server_metadata_url=_GOOGLE_SERVER_METADATA_URL,
        client_kwargs={**(google_client_kwargs or {}), "scope": "openid email profile"},
    )
    app.include_router(
        build_auth_router(
            oauth_client=AuthlibGoogleOAuthClient(oauth.google),
            users=users,
            sessions=sessions,
            status_changer=status_changer,
            clock=clock,
            admin_emails=settings.admin_emails,
            session_ttl=timedelta(days=settings.session_ttl_days),
            cookie_secure=settings.session_cookie_secure,
            public_base_url=settings.public_base_url,
        )
    )

    connections = build_external_connections(settings, session_factory)
    intervals_icu = IntervalsIcuAdapter(intervals_http)
    sync_rides = build_cycling_sync(
        session_factory,
        sport_registry,
        platform=intervals_icu,
        connections=connections,
        clock=clock,
        retention_days=settings.conversation_retention_days,
    )
    app.include_router(build_gyms_router(templates, gyms=gyms))
    app.include_router(
        build_settings_router(
            templates,
            users=users,
            profile=onboarding,
            connections=connections,
            sync_window_days=sync_rides.recent_days,
            gyms=gyms,
            plans=plans_repository,
            sports=sport_registry,
            clock=clock,
        )
    )
    app.include_router(
        build_settings_plans_router(
            templates,
            profile=onboarding,
            plans=plans_repository,
            creation=plan_creation,
            sports=sport_registry,
            clock=clock,
        )
    )
    app.include_router(
        build_integrations_router(
            templates,
            intervals=build_intervals_oauth(settings, intervals_client_kwargs),
            connections=connections,
            platform=intervals_icu,
            sync_rides=sync_rides,
            clock=clock,
            public_base_url=settings.public_base_url,
        )
    )

    # Inside the host check, outside CSRF and the sign-in gate (ADR-0029). Added before
    # TrustedHostMiddleware, which is added last and so stays the outermost.
    app.add_middleware(
        RateLimitMiddleware,
        clock=clock,
        templates=templates,
        auth_per_minute=settings.auth_requests_per_minute,
        session_per_minute=settings.session_requests_per_minute,
        token_per_minute=settings.token_requests_per_minute,
        token_failures_per_address_per_minute=settings.token_failures_per_address_per_minute,
        metrics=metrics,
    )
    # A request whose Host is not the public origin's is refused with 400 before the session,
    # CSRF or sign-in gate sees it (ADR-0023). The port is not compared, so the host alone is
    # allowed.
    public_host = urlsplit(settings.public_base_url).hostname
    assert public_host is not None  # `Settings` only accepts an origin with a host
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=[public_host])
    # Around Starlette's error middleware too, so a refused or failed request also gets a
    # `request_id` and an access line (ADR-0030).
    log_every_request(app, metrics)

    tracer_provider = _build_tracer_provider(settings, span_exporter, resource)
    if tracer_provider is not None:
        _trace_every_request(app, engine, tracer_provider)

    return app


def app_factory() -> FastAPI:
    """Entry point for `uvicorn ai_trainer.main:app_factory --factory`.

    Logging is configured here, not in `create_app`, so tests building apps keep pytest's.
    """
    settings = Settings()
    configure_logging(settings)
    return create_app(settings)


def _build_resource(settings: Settings) -> Resource:
    """What every span and metric says it came from (ADR-0030)."""
    return Resource.create(
        {
            "service.name": settings.otel_service_name,
            "service.version": settings.app_version,
            "deployment.environment": settings.deployment_environment,
        }
    )


def _build_tracer_provider(
    settings: Settings,
    span_exporter: SpanExporter | None = None,
    resource: Resource | None = None,
) -> TracerProvider | None:
    """Builds the OTLP tracer provider from `Settings`, off by default (ADR-0018).

    An unreachable or failing OTLP endpoint never raises here or later: `BatchSpanProcessor`
    exports on a background thread and swallows export failures, so a request that triggers
    an instrumented agent run always completes regardless of the collector's reachability.

    `span_exporter` lets tests substitute an in-memory exporter to observe what this exact
    wiring produces; `create_app` never passes it, so production always gets the real OTLP
    HTTP exporter built from `settings`.
    """
    if not settings.otel_enabled:
        return None
    provider = TracerProvider(
        resource=resource or _build_resource(settings),
        sampler=ParentBased(TraceIdRatioBased(settings.otel_traces_sampler_ratio)),
    )
    exporter = span_exporter if span_exporter is not None else _build_otlp_span_exporter(settings)
    provider.add_span_processor(BatchSpanProcessor(ScrubbingSpanExporter(exporter)))
    return provider


def _build_meter_provider(
    settings: Settings, resource: Resource, metric_reader: MetricReader | None = None
) -> MeterProvider | None:
    """The app's own metrics over OTLP, off with tracing (ADR-0030 invariant 5).

    It is not made global, so the FastAPI, httpx and SQLAlchemy instrumentors record no
    metrics of their own: theirs can carry a raw path or a host, and these are the only series
    the dashboard reads (invariant 4). The periodic reader exports on its own thread and logs a
    failed export, so neither an unreachable Alloy nor a failing exporter reaches a request.
    """
    if not settings.otel_enabled:
        return None
    reader = metric_reader or PeriodicExportingMetricReader(
        OTLPMetricExporter(
            endpoint=_metrics_endpoint(settings.otel_exporter_otlp_endpoint),
            headers=dict(
                parse_env_headers(settings.otel_exporter_otlp_headers or "", liberal=True)
            ),
            timeout=_OTLP_EXPORT_TIMEOUT_SECONDS,
        ),
        export_interval_millis=_METRIC_EXPORT_INTERVAL_MS,
    )
    return MeterProvider(resource=resource, metric_readers=[reader])


def _trace_every_request(app: FastAPI, engine: AsyncEngine, provider: TracerProvider) -> None:
    """Request, database, outbound HTTP and agent spans share one global provider, so a
    request's queries and model calls land in its trace (ADR-0030)."""
    trace.set_tracer_provider(provider)
    FastAPIInstrumentor.instrument_app(
        app,
        tracer_provider=provider,
        # The container probe calls it every few seconds (ADR-0023).
        excluded_urls=_UNTRACED_URLS,
        # One span per ASGI message would bury the request's real work.
        exclude_spans=["receive", "send"],
    )
    # The engine is async; SQLAlchemy's events fire on the sync engine inside it.
    SQLAlchemyInstrumentor().instrument(  # type: ignore[no-untyped-call]  # untyped in 0.67b1
        engine=engine.sync_engine, tracer_provider=provider
    )
    # OpenRouter, Jev and the external lookups all go through httpx2.
    HTTPX2ClientInstrumentor().instrument(  # type: ignore[no-untyped-call]  # untyped in 0.67b1
        tracer_provider=provider
    )
    Agent.instrument_all(InstrumentationSettings(tracer_provider=provider, include_content=False))


_TRACES_EXPORT_PATH = "v1/traces"


def _build_otlp_span_exporter(settings: Settings) -> OTLPSpanExporter:
    return OTLPSpanExporter(
        endpoint=_traces_endpoint(settings.otel_exporter_otlp_endpoint),
        headers=dict(parse_env_headers(settings.otel_exporter_otlp_headers or "", liberal=True)),
        timeout=_OTLP_EXPORT_TIMEOUT_SECONDS,
    )


_METRICS_EXPORT_PATH = "v1/metrics"


def _metrics_endpoint(base_endpoint: str | None) -> str | None:
    return _signal_endpoint(base_endpoint, _METRICS_EXPORT_PATH)


def _traces_endpoint(base_endpoint: str | None) -> str | None:
    return _signal_endpoint(base_endpoint, _TRACES_EXPORT_PATH)


def _signal_endpoint(base_endpoint: str | None, path: str) -> str | None:
    """Appends a signal's OTLP HTTP path to a configured base endpoint.

    The OTLP exporters only append it themselves when they fall back to reading
    `OTEL_EXPORTER_OTLP_ENDPOINT` from the environment directly; passing `endpoint=`
    explicitly — required to source it from `Settings` rather than read the environment
    outside it — bypasses that. Without this, a bare Grafana Cloud host as documented in
    `.env.example` would get spans and metrics POSTed to the wrong path, failing silently since
    both exporters' background threads swallow export errors (ADR-0018).
    """
    if not base_endpoint:
        return None
    if base_endpoint.rstrip("/").endswith(path):
        return base_endpoint
    return f"{base_endpoint.rstrip('/')}/{path}"
