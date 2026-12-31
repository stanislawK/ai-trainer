import subprocess
import sys
from datetime import timedelta
from typing import Any

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from opentelemetry import trace
from opentelemetry.instrumentation.httpx import HTTPX2ClientInstrumentor
from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import Tracer, TracerProvider
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import (
    NonRecordingSpan,
    ProxyTracerProvider,
    SpanContext,
    TraceFlags,
    set_span_in_context,
)
from pydantic import PostgresDsn, SecretStr
from pydantic_ai import Agent, InstrumentationSettings
from pydantic_ai.mcp import MCPToolset
from pydantic_ai.models.test import TestModel
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.exceptions import HTTPException as StarletteHTTPException

from ai_trainer import main as main_module
from ai_trainer.adapters.llm_calls_repository import SqlAlchemyLlmCallsRepository
from ai_trainer.adapters.media_repository import SqlAlchemyExerciseMediaRepository
from ai_trainer.application.budgeted_gateways import (
    BudgetedDecisionGateway,
    BudgetedImageGeneration,
    BudgetedLlmGateway,
)
from ai_trainer.application.exercise_card_media import ExerciseCardMedia
from ai_trainer.application.exercise_picture import RunSpend
from ai_trainer.application.exercise_simple_howto import WriteSimpleHowto
from ai_trainer.application.model_budget import ModelCallBudget
from ai_trainer.domain.sports.registry import default_sport_registry
from ai_trainer.llm.decision_gateway import OpenRouterDecisionGateway
from ai_trainer.llm.gateway import OpenRouterGateway
from ai_trainer.llm.passage_relevance import JevPassageRelevance
from ai_trainer.main import _build_tracer_provider, _traces_endpoint, app_factory, create_app
from ai_trainer.settings import Settings
from tests.picture_support import FrozenClock

DATABASE_URL = "postgresql+psycopg://ai_trainer:secret@localhost:5432/ai_trainer"
OPENROUTER_API_KEY = "sk-or-v1-test"
EVAL_JUDGE_MODEL = "test/judge-model"
UNREACHABLE_ENDPOINT = "http://127.0.0.1:1"


def _settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "_env_file": None,
        "database_url": PostgresDsn(DATABASE_URL),
        "openrouter_api_key": SecretStr(OPENROUTER_API_KEY),
        "eval_judge_model": EVAL_JUDGE_MODEL,
        **overrides,
    }
    return Settings(**values)  # type: ignore[arg-type]


def _db_and_httpx_instrumentors() -> tuple[SQLAlchemyInstrumentor, HTTPX2ClientInstrumentor]:
    """The process-wide instrumentors `create_app` applies; each class is a singleton."""
    sqlalchemy = SQLAlchemyInstrumentor()  # type: ignore[no-untyped-call]  # untyped in 0.67b1
    httpx = HTTPX2ClientInstrumentor()  # type: ignore[no-untyped-call]  # untyped in 0.67b1
    return sqlalchemy, httpx


def test_create_app_refuses_a_host_other_than_the_public_base_url_hosts() -> None:
    app = create_app(_settings(public_base_url="https://trainer.example"))
    client = TestClient(app, base_url="https://trainer.example")

    evil = client.get("/health", headers={"Host": "evil.example"})
    public = client.get("/health")

    assert evil.status_code == 400
    assert public.status_code != 400


def test_create_app_admits_the_public_base_url_host_with_its_port() -> None:
    app = create_app(_settings(public_base_url="http://localhost:8000"))
    client = TestClient(app, base_url="http://localhost:8000")

    assert client.get("/health").status_code != 400
    assert client.get("/health", headers={"Host": "127.0.0.1:8000"}).status_code == 400


def test_create_app_sends_an_anonymous_request_to_the_home_route_to_sign_in() -> None:
    """No cookie means the gate (tickets #14, #71) short-circuits before any database access,
    so this proves the wiring without needing a reachable Postgres."""
    app = create_app(_settings())
    client = TestClient(app)

    response = client.get("/", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/sign-in"


def test_create_app_refuses_an_anonymous_request_to_another_gated_route() -> None:
    app = create_app(_settings())
    client = TestClient(app)

    response = client.get("/settings", follow_redirects=False)

    assert response.status_code == 401


def test_create_app_serves_the_manifest_as_application_manifest_json() -> None:
    """AC1 (ticket #42): the PWA manifest is exempt from the auth gate (it lives under
    `/static/`) and is served with the manifest content type, not `StaticFiles`' generic
    fallback — `mimetypes.add_type` in `main.py` makes this hold regardless of the host OS's
    own `/etc/mime.types`."""
    app = create_app(_settings())
    client = TestClient(app)

    response = client.get("/static/manifest.webmanifest")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/manifest+json")
    manifest = response.json()
    assert manifest["display"] == "standalone"
    assert manifest["start_url"] == "/"
    assert manifest["theme_color"]


def test_create_app_serves_every_manifest_icon() -> None:
    """AC1 (ticket #42): every icon the manifest lists is actually reachable at 200, so a
    typo in a path never silently breaks installability."""
    app = create_app(_settings())
    client = TestClient(app)
    manifest = client.get("/static/manifest.webmanifest").json()

    assert len(manifest["icons"]) >= 2
    for icon in manifest["icons"]:
        response = client.get(icon["src"])
        assert response.status_code == 200, icon["src"]
        assert response.headers["content-type"] == icon["type"]


def test_create_app_serves_the_favicon_and_apple_touch_icon() -> None:
    """Ticket #42 requirements: an SVG favicon and a 180px apple-touch-icon, both linked from
    `layouts/base.html` and served alongside the manifest icons."""
    app = create_app(_settings())
    client = TestClient(app)

    favicon = client.get("/static/favicon.svg")
    apple_touch = client.get("/static/icons/apple-touch-icon.png")

    assert favicon.status_code == 200
    assert favicon.headers["content-type"] == "image/svg+xml"
    assert apple_touch.status_code == 200
    assert apple_touch.headers["content-type"] == "image/png"


def test_create_app_registers_the_admin_route() -> None:
    """Unlike the home-route check above, a 401 here wouldn't prove much: the gate (ticket
    #14) refuses an unauthenticated request to *any* non-exempt path, registered or not, so
    hitting `/admin` with no cookie can't tell "wired but gated" apart from "never wired"
    (ticket #40 skeptic finding). `app.openapi()` builds the schema in-process, the same way
    `scripts/generate_openapi.py` does, so it sees every registered route with no HTTP round
    trip to get gated."""
    app = create_app(_settings())

    assert "/admin" in app.openapi()["paths"]


def test_create_app_builds_the_mcp_toolset_and_mounts_no_mcp_route() -> None:
    """The in-process toolset is built for specialists, and no HTTP mount exposes the server
    (ADR-0010 defers HTTP, ticket #378)."""
    app = create_app(_settings())

    # Unfiltered since #428: `search_knowledge` and `cite_sources` reach the specialists.
    assert isinstance(app.state.mcp_toolset, MCPToolset)
    assert not [
        path for route in app.routes if "mcp" in (path := getattr(route, "path", "")).lower()
    ]


async def test_the_gateway_answers_through_the_apps_mcp_toolset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The one toolset on `app.state` is the one the specialists' gateway was given (#421)."""
    built: list[object] = []

    def recording(*args: Any, **kwargs: Any) -> OpenRouterGateway:
        built.append(kwargs.get("toolset"))
        return OpenRouterGateway(*args, **kwargs)

    monkeypatch.setattr("ai_trainer.main.OpenRouterGateway", recording)

    app = create_app(_settings())

    assert built == [app.state.mcp_toolset]


def test_create_app_exposes_the_beginner_how_to_for_the_card_route() -> None:
    """The card's how-to route runs the app's write (ADR-0031, #589, #592)."""
    app = create_app(_settings())

    assert isinstance(app.state.simple_howto, WriteSimpleHowto)
    assert "/clarifications/{clarification_id}/howto/{option_id}" in app.openapi()["paths"]


def test_build_simple_howto_checks_through_budgeted_decision_gateway(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC 5 (#591): the Jev check goes through the app's budgeted decision gateway, so it writes
    an `llm_calls` row under the athlete and counts against the same budget as the text call."""
    built: list[dict[str, Any]] = []
    real = main_module.build_simple_howto

    def recording(*args: Any, **kwargs: Any) -> WriteSimpleHowto:
        built.append(kwargs)
        return real(*args, **kwargs)

    monkeypatch.setattr(main_module, "build_simple_howto", recording)

    create_app(_settings())

    [kwargs] = built
    assert isinstance(kwargs["decisions"], BudgetedDecisionGateway)
    assert isinstance(kwargs["gateway"], BudgetedLlmGateway)


def test_create_app_serves_the_ai_onboarding_cards() -> None:
    """Tickets #255 and #256: each sport's goals, level and schedule are wired, each with its
    Skip, and so is "Add another sport?"."""
    paths = create_app(_settings()).openapi()["paths"]

    for card in ("goals", "level", "schedule"):
        assert f"/onboarding/{{sport_id}}/{card}" in paths
        assert f"/onboarding/{{sport_id}}/{card}/skip" in paths
    assert "/onboarding/more" in paths


def test_create_app_no_longer_wires_the_form_onboardings_steps() -> None:
    """AC (#256): `/onboarding/availability` returns 404. As with `/admin` above, the gate
    answers an unauthenticated request before routing, so the schema shows it isn't wired;
    `test_the_old_form_steps_are_gone` sees the 404 through a signed-in session."""
    paths = create_app(_settings()).openapi()["paths"]

    assert "/onboarding/availability" not in paths
    assert "/onboarding/timezone" not in paths


def test_create_app_wires_the_designed_404_and_500_pages() -> None:
    """`register_error_handlers` (ticket #44) is called from `create_app`. A full HTTP round
    trip can't prove this here: `ActiveUserGateMiddleware` refuses any non-exempt, unmatched
    path with 401 for an unauthenticated request before routing ever runs (same reasoning as
    `test_create_app_registers_the_admin_route` above), and building a real `active` session
    needs a database this unit-level test doesn't have. `tests/integration/test_error_pages.py`
    proves the end-to-end behavior with a real signed-in session instead."""
    app = create_app(_settings())

    assert StarletteHTTPException in app.exception_handlers
    assert Exception in app.exception_handlers


def test_create_app_registers_the_settings_route() -> None:
    """Same reasoning as the admin-route check above (ticket #41): the gate refuses an
    unauthenticated request to any non-exempt path whether or not it's registered, so this
    checks the OpenAPI schema instead of an HTTP round trip."""
    app = create_app(_settings())

    assert "/settings" in app.openapi()["paths"]


def test_create_app_registers_the_stats_route() -> None:
    """Ticket #744: `/stats` is wired into the FastAPI app."""
    app = create_app(_settings())

    assert "/stats" in app.openapi()["paths"]


def test_create_app_wires_settings_into_app() -> None:
    settings = Settings(
        _env_file=None,
        database_url=PostgresDsn(DATABASE_URL),
        openrouter_api_key=SecretStr(OPENROUTER_API_KEY),
        eval_judge_model=EVAL_JUDGE_MODEL,
    )

    app = create_app(settings)

    assert isinstance(app, FastAPI)
    assert app.state.settings is settings


async def test_create_app_disposes_its_engine_on_shutdown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A fresh SQLAlchemy engine is opened per `create_app` call for the auth repositories;
    without disposing it on shutdown, a repeatedly-constructed app (a reload worker, or any
    test building the app more than once) would leak idle pooled connections."""
    disposed: list[AsyncEngine] = []
    original_dispose = AsyncEngine.dispose

    async def spy_dispose(self: AsyncEngine) -> None:
        disposed.append(self)
        await original_dispose(self)

    monkeypatch.setattr(AsyncEngine, "dispose", spy_dispose)

    app = create_app(_settings())
    with TestClient(app):
        assert disposed == []

    assert len(disposed) == 1


def test_shutdown_closes_the_search_http_client(monkeypatch: pytest.MonkeyPatch) -> None:
    """#424 review: `search_knowledge`'s embedding client is closed with the app, as the
    engine is, so a reload worker doesn't leak its pool."""
    made: list[httpx2.AsyncClient] = []
    original = main_module.query_http_client

    def spy(settings: Settings) -> httpx2.AsyncClient:
        made.append(original(settings))
        return made[-1]

    monkeypatch.setattr(main_module, "query_http_client", spy)

    with TestClient(create_app(_settings())):
        assert [client.is_closed for client in made] == [False]

    assert [client.is_closed for client in made] == [True]


def test_shutdown_closes_the_decision_http_client(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1073 review: the gateway builds its own Jev client, which the provider no longer closes,
    so the app owns the HTTP client and closes it."""
    given: list[httpx2.AsyncClient | None] = []
    original = main_module.OpenRouterDecisionGateway

    def spy(*args: Any, **kwargs: Any) -> OpenRouterDecisionGateway:
        given.append(kwargs.get("http_client"))
        return original(*args, **kwargs)

    monkeypatch.setattr(main_module, "OpenRouterDecisionGateway", spy)

    with TestClient(create_app(_settings())):
        assert [client is not None and not client.is_closed for client in given] == [True]

    assert [client is not None and client.is_closed for client in given] == [True]


def test_app_factory_wires_settings_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
    monkeypatch.setenv("OPENROUTER_API_KEY", OPENROUTER_API_KEY)
    # The real one would reconfigure this process's loggers for every later test.
    configured: list[Settings] = []
    monkeypatch.setattr("ai_trainer.main.configure_logging", configured.append)

    app = app_factory()

    assert isinstance(app, FastAPI)
    assert str(app.state.settings.database_url) == DATABASE_URL
    assert configured == [app.state.settings]


def test_traces_endpoint_returns_none_when_unset() -> None:
    assert _traces_endpoint(None) is None


def test_traces_endpoint_appends_v1_traces_path() -> None:
    """Regression: `OTLPSpanExporter` skips its own auto-append when `endpoint=` is passed
    explicitly, so a bare Grafana Cloud host (as `.env.example` documents) must get the path
    appended here or spans get silently POSTed to the wrong URL (ADR-0018)."""
    assert (
        _traces_endpoint("https://otlp-gateway-prod-us-central-0.grafana.net/otlp")
        == "https://otlp-gateway-prod-us-central-0.grafana.net/otlp/v1/traces"
    )


def test_traces_endpoint_strips_trailing_slash_before_appending() -> None:
    assert _traces_endpoint("http://localhost:4318/") == "http://localhost:4318/v1/traces"


def test_traces_endpoint_does_not_double_append() -> None:
    already_correct = "https://collector.example.com/v1/traces"
    assert _traces_endpoint(already_correct) == already_correct


def test_build_tracer_provider_returns_none_when_otel_disabled() -> None:
    assert _build_tracer_provider(_settings(otel_enabled=False)) is None


def test_build_tracer_provider_names_the_configured_service() -> None:
    provider = _build_tracer_provider(
        _settings(
            otel_enabled=True,
            otel_exporter_otlp_endpoint=UNREACHABLE_ENDPOINT,
            otel_service_name="ai-trainer-test",
        )
    )

    assert provider is not None
    assert provider.resource.attributes["service.name"] == "ai-trainer-test"


def test_create_app_does_not_instrument_agents_when_otel_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[object] = []
    monkeypatch.setattr(Agent, "instrument_all", staticmethod(calls.append))

    create_app(_settings(otel_enabled=False))

    assert calls == []


def test_create_app_instruments_agents_with_no_content_when_otel_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[InstrumentationSettings] = []
    monkeypatch.setattr(Agent, "instrument_all", staticmethod(calls.append))

    create_app(_settings(otel_enabled=True, otel_exporter_otlp_endpoint=UNREACHABLE_ENDPOINT))

    assert len(calls) == 1
    assert calls[0].include_content is False
    # A real SDK `Tracer` (vs. `ProxyTracer`) proves a concrete `TracerProvider` was wired in,
    # not the no-op global default (ADR-0018 invariant 3).
    assert isinstance(calls[0].tracer, Tracer)


async def test_instrumented_agent_run_names_the_model_and_excludes_content() -> None:
    """An agent run through `_build_tracer_provider`'s real wiring (only the exporter transport
    swapped for an in-memory one) produces a content-free span naming the model (AC1, AC2)."""
    exporter = InMemorySpanExporter()
    provider = _build_tracer_provider(
        _settings(otel_enabled=True, otel_exporter_otlp_endpoint=UNREACHABLE_ENDPOINT),
        span_exporter=exporter,
    )
    assert provider is not None
    Agent.instrument_all(InstrumentationSettings(tracer_provider=provider, include_content=False))

    secret_prompt = "a very private training question"
    await Agent(TestModel()).run(secret_prompt)
    provider.force_flush(timeout_millis=2000)

    spans = exporter.get_finished_spans()
    assert spans, "expected at least one span from the instrumented agent run"
    assert any(span.attributes and span.attributes.get("gen_ai.request.model") for span in spans)
    for span in spans:
        serialized = repr(dict(span.attributes or {}))
        assert secret_prompt not in serialized


def test_create_app_exposes_the_default_sport_registry() -> None:
    app = create_app(_settings())

    assert [plugin.id for plugin in app.state.sport_registry.all()] == [
        "climbing",
        "gym",
        "cycling",
    ]


def test_build_tracer_provider_describes_the_release_and_the_environment() -> None:
    provider = _build_tracer_provider(
        _settings(
            otel_enabled=True,
            otel_exporter_otlp_endpoint=UNREACHABLE_ENDPOINT,
            app_version="v0.3.1",
            deployment_environment="production",
        )
    )

    assert provider is not None
    assert provider.resource.attributes["service.version"] == "v0.3.1"
    assert provider.resource.attributes["deployment.environment"] == "production"


def test_build_tracer_provider_samples_root_spans_by_the_ratio_and_follows_the_parent() -> None:
    provider = _build_tracer_provider(
        _settings(
            otel_enabled=True,
            otel_exporter_otlp_endpoint=UNREACHABLE_ENDPOINT,
            otel_traces_sampler_ratio=0.0,
        )
    )
    assert provider is not None
    tracer = provider.get_tracer(__name__)
    sampled_parent = SpanContext(
        trace_id=1, span_id=1, is_remote=True, trace_flags=TraceFlags(TraceFlags.SAMPLED)
    )

    root = tracer.start_span("root")
    child = tracer.start_span(
        "child", context=set_span_in_context(NonRecordingSpan(sampled_parent))
    )

    assert not root.is_recording()
    assert child.is_recording()


def test_create_app_builds_no_provider_and_applies_no_instrumentor_when_otel_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def exporter_must_not_be_built(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("an exporter was built while otel is off")

    monkeypatch.setattr(main_module, "_build_otlp_span_exporter", exporter_must_not_be_built)
    monkeypatch.setattr(main_module, "OTLPMetricExporter", exporter_must_not_be_built)

    app = create_app(_settings(otel_enabled=False))

    assert isinstance(trace.get_tracer_provider(), ProxyTracerProvider)
    assert not getattr(app, "_is_instrumented_by_opentelemetry", False)
    assert not any(i.is_instrumented_by_opentelemetry for i in _db_and_httpx_instrumentors())


def test_a_request_returns_normally_without_a_get_logger_type_error() -> None:
    client = TestClient(create_app(_settings(otel_enabled=False)))

    response = client.get("/health")

    assert response.status_code == 200


def test_create_app_sets_the_global_provider_and_instruments_requests_db_and_httpx() -> None:
    app = create_app(_settings(otel_enabled=True, otel_exporter_otlp_endpoint=UNREACHABLE_ENDPOINT))

    assert isinstance(trace.get_tracer_provider(), TracerProvider)
    assert getattr(app, "_is_instrumented_by_opentelemetry", False)
    assert all(i.is_instrumented_by_opentelemetry for i in _db_and_httpx_instrumentors())


def test_the_sqlalchemy_instrumentor_accepts_the_installed_version(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Outside its range the instrumentor logs an error and records no database spans (#501)."""
    create_app(_settings(otel_enabled=True, otel_exporter_otlp_endpoint=UNREACHABLE_ENDPOINT))

    assert "outside of that range" not in caplog.text


def test_importing_the_app_does_not_warn_on_legacy_otel_logs() -> None:
    # A fresh interpreter, since this one imported both long ago. FastAPI imports its telemetry
    # runtime only when the app starts, so the script imports it too.
    imported = subprocess.run(
        [
            sys.executable,
            "-W",
            "error",
            "-c",
            "import ai_trainer.main, fastapi.telemetry._runtime",
        ],
        capture_output=True,
        text=True,
        check=False,
    )

    assert imported.returncode == 0, imported.stderr


def test_health_produces_no_span_while_other_requests_do() -> None:
    exporter = InMemorySpanExporter()
    app = create_app(
        _settings(otel_enabled=True, otel_exporter_otlp_endpoint=UNREACHABLE_ENDPOINT),
        span_exporter=exporter,
        metric_reader=InMemoryMetricReader(),
    )
    client = TestClient(app)

    client.get("/health")
    _flush()
    after_health = exporter.get_finished_spans()
    client.get("/", follow_redirects=False)
    _flush()

    assert after_health == ()
    assert [
        span.attributes["http.route"]
        for span in exporter.get_finished_spans()
        if span.attributes and "http.route" in span.attributes
    ] == ["/"]


def _flush() -> None:
    provider = trace.get_tracer_provider()
    assert isinstance(provider, TracerProvider)
    provider.force_flush(timeout_millis=2000)


def test_a_user_id_in_a_request_path_reaches_no_span() -> None:
    """`/admin/users/{user_id}/status` names a user; its span keeps the route template."""
    exporter = InMemorySpanExporter()
    app = create_app(
        _settings(otel_enabled=True, otel_exporter_otlp_endpoint=UNREACHABLE_ENDPOINT),
        span_exporter=exporter,
        metric_reader=InMemoryMetricReader(),
    )
    user_id = "6f1c2a9e-0b5e-4c47-9d1a-2f3e4b5c6d7e"

    TestClient(app).get(f"/admin/users/{user_id}/status", follow_redirects=False)
    _flush()

    spans = exporter.get_finished_spans()
    assert spans
    for span in spans:
        assert user_id not in repr((span.name, dict(span.attributes or {}))), span.name


def test_only_the_health_route_itself_goes_untraced() -> None:
    exporter = InMemorySpanExporter()
    client = TestClient(
        create_app(
            _settings(otel_enabled=True, otel_exporter_otlp_endpoint=UNREACHABLE_ENDPOINT),
            span_exporter=exporter,
            metric_reader=InMemoryMetricReader(),
        )
    )

    client.get("/health/", follow_redirects=False)
    client.get("/health?probe=1")
    _flush()
    untraced = exporter.get_finished_spans()
    client.get("/foo/health", follow_redirects=False)
    _flush()

    assert untraced == ()
    assert exporter.get_finished_spans()


_STORAGE = {
    "object_storage_endpoint": "http://localhost:7070",
    "object_storage_access_key_id": SecretStr("ai_trainer_dev"),
    "object_storage_secret_access_key": SecretStr("ai_trainer_dev_secret"),
    "object_storage_uploads_bucket": "ai-trainer-uploads",
}


async def test_build_media_storage_uses_the_media_bucket() -> None:
    storage = main_module.build_media_storage(
        _settings(**_STORAGE, object_storage_media_bucket="ai-trainer-media")
    )

    assert storage is not None
    # Signing is local, so the link shows the bucket without a request.
    link = await storage.presigned_get("probe.png", expires_in=timedelta(minutes=1))
    assert link.startswith("http://localhost:7070/ai-trainer-media/probe.png?")


def test_build_media_storage_is_none_while_unset() -> None:
    assert main_module.build_media_storage(_settings(**_STORAGE)) is None
    assert main_module.build_media_storage(_settings()) is None


def _card_picture_calls(client: httpx2.AsyncClient) -> main_module.CardPictureCalls:
    settings = _settings()
    calls = SqlAlchemyLlmCallsRepository(_no_session)
    budget = ModelCallBudget(FrozenClock(), per_hour=10, in_flight=1)
    return main_module.CardPictureCalls(
        gateway=BudgetedLlmGateway(OpenRouterGateway(settings, calls), budget),
        decisions=BudgetedDecisionGateway(OpenRouterDecisionGateway(settings, calls), budget),
        budget=budget,
        calls_repository=calls,
        http_client=client,
    )


def _no_session() -> Any:
    raise AssertionError("no session is opened while wiring")


async def test_card_pictures_charge_the_image_call_to_the_budget() -> None:
    """ADR-0029, ADR-0031 *Picture on the card* (#643): the card's image call goes through the
    athlete's budget, like its brief and check."""
    settings = _settings(
        **_STORAGE,
        object_storage_media_bucket="ai-trainer-media",
        media_public_base_url="https://media.example.test",
    )
    async with httpx2.AsyncClient() as client:
        pictures = main_module.build_card_pictures(
            settings,
            _no_session,
            default_sport_registry(),
            calls=_card_picture_calls(client),
            card_media=ExerciseCardMedia(
                media=SqlAlchemyExerciseMediaRepository(_no_session), public_base_url=None
            ),
            clock=FrozenClock(),
        )

    assert pictures is not None
    assert isinstance(pictures._draw.ports.images, BudgetedImageGeneration)
    assert pictures._draw.enabled


@pytest.mark.parametrize(
    "overrides",
    [
        {"media_public_base_url": "https://media.example.test"},
        {**_STORAGE, "object_storage_media_bucket": "ai-trainer-media"},
    ],
    ids=["no_bucket", "no_public_base"],
)
async def test_card_pictures_are_off_without_a_bucket_or_public_base(
    overrides: dict[str, object],
) -> None:
    async with httpx2.AsyncClient() as client:
        pictures = main_module.build_card_pictures(
            _settings(**overrides),
            _no_session,
            default_sport_registry(),
            calls=_card_picture_calls(client),
            card_media=ExerciseCardMedia(
                media=SqlAlchemyExerciseMediaRepository(_no_session), public_base_url=None
            ),
            clock=FrozenClock(),
        )

    assert pictures is None


async def test_picture_service_check_rows_do_not_stop_the_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#642 D1: Jev's brief check writes its row to `llm_calls` directly, never through the run's
    `RunSpend`, so its NULL cost can't stop the run as `cost_unknown`. The other calls still go
    through `RunSpend`."""
    repositories: list[object] = []

    def recording(settings: Settings, calls_repository: Any, **kwargs: Any) -> Any:
        repositories.append(calls_repository)
        return OpenRouterDecisionGateway(settings, calls_repository, **kwargs)

    monkeypatch.setattr(main_module, "OpenRouterDecisionGateway", recording)

    def no_session() -> Any:
        raise AssertionError("no session is opened while wiring")

    async with httpx2.AsyncClient() as client:
        main_module.build_exercise_picture_service(
            _settings(), no_session, http_client=client, search_http_client=client
        )

    [repository] = repositories
    assert isinstance(repository, SqlAlchemyLlmCallsRepository)
    assert not isinstance(repository, RunSpend)


async def test_build_knowledge_search_wires_passage_relevance_only_with_decisions() -> None:
    settings = _settings(passage_relevance_threshold=0.72)
    calls = SqlAlchemyLlmCallsRepository(_no_session)
    decisions = OpenRouterDecisionGateway(settings, calls)
    async with httpx2.AsyncClient() as client:
        ungated = main_module.build_knowledge_search(
            settings,
            _no_session,
            default_sport_registry(),
            calls_repository=calls,
            http_client=client,
        )
        gated = main_module.build_knowledge_search(
            settings,
            _no_session,
            default_sport_registry(),
            calls_repository=calls,
            http_client=client,
            decisions=decisions,
        )

    assert ungated._relevance is None
    assert isinstance(gated._relevance, JevPassageRelevance)
    assert gated._relevance._threshold == 0.72


def test_create_app_wires_budgeted_decisions_into_app_mcp_server(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[object] = []
    real = main_module.build_app_mcp_server

    def recording(*args: Any, **kwargs: Any) -> Any:
        seen.append(kwargs.get("decisions"))
        return real(*args, **kwargs)

    monkeypatch.setattr(main_module, "build_app_mcp_server", recording)

    create_app(_settings())

    assert len(seen) == 1
    assert isinstance(seen[0], BudgetedDecisionGateway)
