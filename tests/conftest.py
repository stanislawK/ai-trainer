import dataclasses
import os
from collections.abc import Iterator

import pytest
from opentelemetry import trace
from opentelemetry.instrumentation.httpx import HTTPX2ClientInstrumentor
from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor
from opentelemetry.util._once import Once
from pydantic_ai import Agent, models

from ai_trainer.settings import Settings
from tests.database import point_at_suite_database
from tests.server_lock import SERVER_WIDE_MODULES, server_wide_lock, server_wide_lock_dsn

# No test may reach a real model (ADR-0013 invariant 1).
models.ALLOW_MODEL_REQUESTS = False

# `Settings` refuses a blank Google sign-in key at startup (ADR-0005), and a developer's local
# `.env` may leave them blank. Set at import time, not in a fixture, so session-scoped
# fixtures that build `Settings()` see them too. Nothing here ever reaches Google.
os.environ["GOOGLE_CLIENT_ID"] = "test-client-id.apps.googleusercontent.com"
os.environ["GOOGLE_CLIENT_SECRET"] = "test-client-secret"
os.environ["SESSION_SECRET_KEY"] = "test-session-secret-key"
os.environ["CSRF_SECRET_KEY"] = "test-csrf-secret-key"
# Starlette's test client sends `Host: testserver`, which the trusted-host check admits only for
# this origin (ticket #216).
os.environ["PUBLIC_BASE_URL"] = "http://testserver"
# A developer's `.env` may turn the debug log on, which `Settings` refuses for any host but
# localhost (#278); tests never write it unless they ask.
os.environ["LLM_DEBUG_LOG"] = "false"
os.environ["ROUTER_MODEL"] = "test/router-model"
os.environ["CHITCHAT_MODEL"] = "test/chitchat-model"
os.environ["EXTRACT_MODEL"] = "test/extract-model"
# The code's own defaults, not `test/...` names: `DECISION_MODEL` must be a versioned Jev ID, and
# tests assert both defaults (#924).
os.environ["DECISION_MODEL"] = Settings.model_fields["decision_model"].default
os.environ["ANSWER_MODEL"] = Settings.model_fields["answer_model"].default
# The catalogue search is on by default since #508, and its embedding call goes over plain
# HTTP, which `ALLOW_MODEL_REQUESTS` doesn't guard. Off here, so no test can make a real call;
# a test that wants it sets it with `monkeypatch` and fakes the transport.
os.environ["EXERCISE_SEARCH_ENABLED"] = "false"

# Before anything builds `Settings()`: modules read the URL at import. The integration and
# migration conftests build the database; the e2e one restores the app's URL (#878).
point_at_suite_database()


@pytest.fixture(autouse=True)
def _no_real_telemetry(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """No test may export real telemetry, regardless of a developer's local `.env` (ADR-0018).

    `Settings()` reads `.env` by default, so a real `OTEL_ENABLED=true` with live Grafana
    credentials would otherwise instrument every agent for the whole session the moment any
    test builds `Settings`/`create_app` from the environment. This mirrors the
    `ALLOW_MODEL_REQUESTS` guard above and additionally restores `Agent`'s global
    instrumentation state so a test that deliberately enables it (with settings passed
    explicitly, which this env override doesn't affect) never leaks into the next test.
    """
    monkeypatch.setenv("OTEL_ENABLED", "false")
    original = Agent._instrument_default
    yield
    Agent._instrument_default = original
    # `create_app` with tracing on patches SQLAlchemy and httpx2 process-wide and sets the
    # global tracer provider, which OpenTelemetry allows only once per process (#271).
    instrumentors = (
        SQLAlchemyInstrumentor(),  # type: ignore[no-untyped-call]  # untyped in 0.67b1
        HTTPX2ClientInstrumentor(),  # type: ignore[no-untyped-call]  # untyped in 0.67b1
    )
    for instrumentor in instrumentors:
        if instrumentor.is_instrumented_by_opentelemetry:
            instrumentor.uninstrument()
    trace._TRACER_PROVIDER_SET_ONCE = Once()
    trace._TRACER_PROVIDER = None


@pytest.fixture(autouse=True)
def _no_jev_model_left_configured() -> Iterator[None]:
    """`JevCheck`'s model is module state that `ai-trainer-evals`' `main()` sets to a real
    `TypeSafeModel`; each test starts and ends with none, so no test inherits it (#124)."""
    from ai_trainer.llm.evals import jev_check

    jev_check._configured = None
    yield
    jev_check._configured = None


# Tests that touch what every xdist worker shares run one after another on one worker
# (ADR-0013, #328).
# - `db_schema`: migration tests share the `<db>_migrations` scratch database and copy
#   `template1`, which refuses a second concurrent copy, as `make worktree`'s database test
#   does; the probe and vector tests create tables. The rest commit real users or
#   conversations on their own engine (the scripts, the race tests, the `athlete` fixture of
#   `test_request_tracing`), which `test_auth_route`'s user counts and the real-clock purge
#   of `test_purge_conversations_cli` would see.
# - `src_tree`: the import-boundary tests write a throwaway module into `src/ai_trainer`, which
#   the wall-clock scan would list and then fail to read.
_XDIST_GROUPS = {
    "db_schema": (
        "tests/integration/migrations/",
        "tests/migrations/",
        "tests/integration/test_db_session_isolation.py",
        "tests/integration/test_vector_round_trip.py",
        "tests/integration/test_dev_session_script.py",
        "tests/integration/test_purge_conversations_cli.py",
        # Commits a listed athlete for two real connections, and enters the app's lifespan, which
        # deletes every other account's routing decisions (#812).
        "tests/integration/test_routing_decisions.py",
        "tests/integration/test_latency_scenario_script.py",
        "tests/integration/test_clarification_repository.py",
        "tests/integration/test_session_draft_repository.py",
        # Commits an athlete for two real connections (#970).
        "tests/integration/test_session_draft_gym.py",
        # Commits an athlete for two answers at once on their own connections (#981).
        "tests/integration/test_venue_question.py",
        # Commits an athlete for two confirms at once on their own connections (#1026).
        "tests/integration/test_eiger_arrival.py",
        # Commits an athlete for two confirms at once on their own connections (#1077).
        "tests/integration/test_plans_repository.py",
        "tests/integration/test_session_deleter.py",
        "tests/integration/test_request_tracing.py",
        "tests/integration/test_request_logs.py",
        "tests/integration/test_knowledge_api_wiring.py",
        # Commits an admin, a chat and a token for the app's own engine (#805).
        "tests/integration/test_field_api.py",
        "tests/integration/test_metrics_wiring.py",
        "tests/integration/test_auth_route.py",
        "tests/integration/test_google_sign_in.py",
        "tests/integration/test_intervals_oauth.py",
        "tests/integration/test_intervals_sync.py",
        "tests/integration/test_worktree_databases.py",
        # Creates databases, but takes the server-wide lock through the code it tests (#878).
        "tests/integration/test_test_database.py",
        # Creates databases under the server-wide lock, and the second holds that lock while it
        # runs the first: on one worker, no other sits blocked on it (#924).
        "tests/integration/test_admin_token_scopes.py",
        "tests/integration/test_server_lock_waiters.py",
        # One catalogue key per sample row: the CLI's tests commit them, and an open import in
        # another worker would hold up the rest.
        "tests/integration/test_exercise_import.py",
        "tests/integration/test_exercise_repository.py",
        "tests/integration/test_exercise_resolution.py",
        "tests/integration/test_machine_resolution.py",
        "tests/integration/test_mcp_exercise.py",
        "tests/integration/test_import_exercises_cli.py",
        # The replay picks a catalogue exercise by name, so it could pick the CLI test's committed
        # sample row (same name, `zz-cli-` ref) just before that test deletes it (#533 CI).
        "tests/integration/test_first_gym_session_replay.py",
        "tests/integration/test_gym_band_order.py",
        # The first commits a source and its admin; a claim in the second, which takes the oldest
        # waiting source, could take that row and hold its lock until the test rolls back.
        "tests/integration/test_ingest_worker_cli.py",
        "tests/integration/test_knowledge_ingestion.py",
        "tests/integration/test_admin_knowledge_proposals.py",
        # The catalogue's two sources are shared rows every test here queues and claims (#427).
        "tests/integration/test_catalogue_ingestion.py",
        # `REINDEX INDEX CONCURRENTLY` waits for every open transaction that touched the chunks,
        # such as an ingestion test's, which holds its transaction until teardown (#462).
        "tests/integration/test_rebuild_knowledge_index_cli.py",
        # Commits an admin and a catalogue exercise for the picture command (#533).
        "tests/integration/test_generate_exercise_picture_cli.py",
        # Uses fixed seed keys in knowledge_sources and exercises, which deadlock under parallel
        # workers (#886).
        "tests/integration/test_seed_shared.py",
        # Commits a catalogue exercise and its media rows for storing a picture (#535).
        "tests/integration/test_store_exercise_picture.py",
        # Commits catalogue exercises and media rows for the recorded wger images, whose fixed
        # bytes are one `sha256` across every test here (#552).
        "tests/integration/test_import_wger_pictures_cli.py",
        # Two writers on their own connections commit a catalogue exercise and its drawn picture
        # (#643).
        "tests/integration/test_media_repository_card_picture.py",
    ),
    # Every test creates the same `seed-*` users in its own transaction (#881, #882).
    "seed_users": (
        "tests/integration/test_seed_command.py",
        "tests/integration/test_seed_accounts.py",
        "tests/integration/test_seed_chat.py",
        "tests/integration/test_seed_fitness_stats.py",
        "tests/integration/test_seed_plans.py",
        "tests/integration/test_seed_sports.py",
        "tests/integration/test_seed_venues.py",
        "tests/integration/test_venue_directory_import.py",
    ),
    # `test_xdist_groups` runs this group in a subprocess, so it must not overlap the outer one.
    "src_tree": (
        "tests/unit/test_import_boundaries.py",
        "tests/unit/test_clock_usage.py",
        "tests/unit/test_xdist_groups.py",
    ),
}


# Modules that create databases or drop and recreate cluster-wide roles share the Postgres
# server with every other checkout's run, which `xdist_group` can't see (tests/server_lock.py).
@pytest.fixture(scope="module", autouse=True)
def _server_wide_lock(request: pytest.FixtureRequest) -> Iterator[None]:
    """An outer conftest's autouse fixtures run first, so `_scratch_database` runs under it."""
    path = request.node.path.relative_to(request.config.rootpath).as_posix()
    if not path.startswith(SERVER_WIDE_MODULES):
        yield
        return
    with server_wide_lock(server_wide_lock_dsn()):
        yield


# First, so xdist's own hook, which turns the mark into the group, sees it.
@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    for item in items:
        path = item.path.relative_to(config.rootpath).as_posix()
        for group, prefixes in _XDIST_GROUPS.items():
            if path.startswith(prefixes):
                item.add_marker(pytest.mark.xdist_group(group))


class _GroupSuffixOnStructuredIds:
    """pytest 9.2 reads a node ID from its structured `_id` (pytest #14758), while pytest-xdist
    3.8.0's worker still writes the `@<group>` suffix to the old `_nodeid`, so `loadgroup` lost
    every group (#484). Last, after xdist's own hook, this copies that suffixed ID into `_id`.
    An xdist with #1388 sends groups separately and writes no `_nodeid`, so this then does
    nothing; remove it once a pytest-xdist release carries #1388 (ADR-0013). `test_xdist_groups`
    guards the behaviour either way.
    """

    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(self, items: list[pytest.Item]) -> None:
        for item in items:
            legacy = item.__dict__.get("_nodeid")
            if legacy is not None and legacy != item.nodeid:
                # Keep the structured parts and only cache the suffixed string: `NodeId.parse`
                # would read `test[p]@group`'s params as `p]@group`.
                suffixed = dataclasses.replace(item._id)
                object.__setattr__(suffixed, "_str_cache", legacy)
                item._id = suffixed


def pytest_configure(config: pytest.Config) -> None:
    config.pluginmanager.register(_GroupSuffixOnStructuredIds(), "group-suffix-on-structured-ids")
