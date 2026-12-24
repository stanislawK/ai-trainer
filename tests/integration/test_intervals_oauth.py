"""Connecting an athlete's Intervals.icu account (ADR-0040, #853) through `create_app` and the
real Authlib client, against an in-process fake of Intervals.icu, so no socket opens. What the
real one answers stays unproven until the OAuth app is approved."""

import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import httpx2
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from opentelemetry import trace
from opentelemetry.instrumentation.httpx import AsyncOpenTelemetryTransportHttpx2
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncEngine

from ai_trainer.adapters.db import build_engine, build_session_factory
from ai_trainer.adapters.sessions_repository import SqlAlchemySessionsRepository
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.application.csrf import generate_csrf_token
from ai_trainer.domain.sessions import NewSession
from ai_trainer.domain.users import NewUser, UserStatus
from ai_trainer.main import create_app
from ai_trainer.settings import Settings
from ai_trainer.web.auth import SESSION_COOKIE_NAME
from ai_trainer.web.csrf import CSRF_HEADER_NAME

PUBLIC_BASE_URL = "http://localhost:8000"
AUTHORIZE_URL = "https://intervals.icu/oauth/authorize"
TOKEN_URL = "https://intervals.icu/api/oauth/token"
CLIENT_ID = "42"
CLIENT_SECRET = "fake-intervals-client-secret"
ENCRYPTION_KEY = Fernet.generate_key().decode()
ACCESS_TOKEN = "fake-intervals-access-token"
CSRF_SECRET = "fake-csrf-secret"
CONNECT = "/integrations/intervals/connect"
CALLBACK = "/integrations/intervals/callback"
DISCONNECT = "/integrations/intervals/disconnect"
SYNC = "/integrations/intervals/sync"
ACTIVITIES_URL = "https://intervals.icu/api/v1/athlete/0/activities"
REVOKE_URL = "https://intervals.icu/api/v1/disconnect-app"
TOKEN_RESPONSE: dict[str, Any] = {
    "token_type": "Bearer",
    "access_token": ACCESS_TOKEN,
    "scope": "ACTIVITY:READ",
    "athlete": {"id": "i2049151", "name": "Ada Intervals"},
}


@dataclass
class FakeIntervals:
    """Intervals.icu's three endpoints the app may call: the token exchange, the activity list
    (#855) and the revoke (#855)."""

    answer: Callable[[], httpx2.Response] = field(
        default=lambda: httpx2.Response(200, json=TOKEN_RESPONSE)
    )
    activities: Callable[[httpx2.Request], httpx2.Response] = field(
        default=lambda _: httpx2.Response(200, json=[])
    )
    revoke: Callable[[], httpx2.Response] = field(default=lambda: httpx2.Response(200))
    requests: list[httpx2.Request] = field(default_factory=list)

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        match request.method, str(request.url.copy_with(query=None)):
            case "POST", url if url == TOKEN_URL:
                return self.answer()
            case "GET", url if url == ACTIVITIES_URL:
                return self.activities(request)
            case "DELETE", url if url == REVOKE_URL:
                return self.revoke()
        raise AssertionError(f"unexpected call: {request.method} {request.url}")


@dataclass(frozen=True)
class Athlete:
    user_id: UUID
    session_id: UUID


type AddAthlete = Callable[..., Awaitable[Athlete]]


@pytest.fixture
async def engine() -> AsyncIterator[AsyncEngine]:
    engine = build_engine(str(Settings().database_url))
    yield engine
    await engine.dispose()


@pytest.fixture
async def add_athlete(engine: AsyncEngine) -> AsyncIterator[AddAthlete]:
    """Onboarded users with a live session, committed because `create_app` opens its own engine
    and deleted at teardown, cascading to their connections."""
    session_factory = build_session_factory(engine)
    users = SqlAlchemyUsersRepository(session_factory)
    sessions = SqlAlchemySessionsRepository(session_factory)
    added: list[UUID] = []

    async def add(status: UserStatus = UserStatus.ACTIVE) -> Athlete:
        sub = f"intervals-{uuid4()}"
        user = await users.create(
            NewUser(sub=sub, email=f"{sub}@example.com", name="Ada", locale="en", status=status)
        )
        added.append(user.id)
        async with engine.begin() as connection:
            await connection.execute(
                text("UPDATE users SET onboarded_at = created_at WHERE id = :id"), {"id": user.id}
            )
        session = await sessions.create(
            NewSession(user_id=user.id, expires_at=datetime(2100, 1, 1, tzinfo=UTC))
        )
        return Athlete(user_id=user.id, session_id=session.id)

    yield add
    for user_id in added:
        await users.delete(user_id)


@contextmanager
def _browser(
    intervals: FakeIntervals,
    athlete: Athlete | None,
    *,
    exporter: InMemorySpanExporter | None = None,
    **overrides: Any,
) -> Iterator[TestClient]:
    """One browser on the app, signed in as `athlete`. Entered, so the app's engine is disposed."""
    values: dict[str, Any] = {
        "public_base_url": PUBLIC_BASE_URL,
        "session_cookie_secure": False,
        "csrf_secret_key": CSRF_SECRET,
        "intervals_client_id": CLIENT_ID,
        "intervals_client_secret": CLIENT_SECRET,
        "external_token_encryption_key": ENCRYPTION_KEY,
        "otel_enabled": exporter is not None,
        "otel_exporter_otlp_endpoint": "http://127.0.0.1:1",
    }
    app = create_app(
        Settings(**(values | overrides)),
        span_exporter=exporter,
        metric_reader=InMemoryMetricReader(),
        # The instrumentor traces only the real transport; this records the same span on the fake.
        intervals_client_kwargs={
            "transport": AsyncOpenTelemetryTransportHttpx2(httpx2.MockTransport(intervals.handle))
        },
    )
    with TestClient(app, base_url=PUBLIC_BASE_URL, follow_redirects=False) as client:
        if athlete is not None:
            _sign_in(client, athlete)
        yield client


def _sign_in(client: TestClient, athlete: Athlete) -> None:
    client.cookies.set(SESSION_COOKIE_NAME, str(athlete.session_id))


def _start(client: TestClient) -> dict[str, str]:
    """`connect`, up to the consent screen; the query sent to it."""
    response = client.get(CONNECT)
    assert response.status_code == 302
    url = urlsplit(response.headers["location"])
    assert f"{url.scheme}://{url.netloc}{url.path}" == AUTHORIZE_URL
    return {name: values[0] for name, values in parse_qs(url.query).items()}


def _finish(client: TestClient, state: str) -> httpx2.Response:
    return client.get(CALLBACK, params={"code": "fake-code", "state": state})


def _connect(client: TestClient) -> None:
    response = _finish(client, _start(client)["state"])
    assert _outcome(response) == "connected"


def _outcome(response: httpx2.Response) -> str:
    assert response.status_code == 303
    location = response.headers["location"]
    assert location.startswith("/settings?intervals="), location
    return str(location.removeprefix("/settings?intervals="))


def _post(client: TestClient, path: str, athlete: Athlete, **headers: str) -> httpx2.Response:
    token = generate_csrf_token(athlete.session_id, CSRF_SECRET.encode())
    return client.post(path, headers={CSRF_HEADER_NAME: token, **headers})


async def _rows(engine: AsyncEngine, *athletes: Athlete) -> Sequence[RowMapping]:
    async with engine.connect() as connection:
        result = await connection.execute(
            text("SELECT * FROM external_connections WHERE user_id = ANY(:ids) ORDER BY id"),
            {"ids": [athlete.user_id for athlete in athletes]},
        )
        return result.mappings().all()


# AC1


async def test_an_active_user_connects_and_the_row_is_stored_under_their_user_id(
    add_athlete: AddAthlete, engine: AsyncEngine
) -> None:
    athlete, bystander = await add_athlete(), await add_athlete()
    intervals = FakeIntervals()

    with _browser(intervals, athlete) as client:
        query = _start(client)
        response = _finish(client, query["state"])

    assert query["client_id"] == CLIENT_ID
    assert query["response_type"] == "code"
    assert query["scope"] == "ACTIVITY:READ"
    assert query["redirect_uri"] == PUBLIC_BASE_URL + CALLBACK
    assert _outcome(response) == "connected"
    (exchange,) = intervals.requests
    form = {name: values[0] for name, values in parse_qs(exchange.read().decode()).items()}
    assert form["code"] == "fake-code"
    assert form["grant_type"] == "authorization_code"
    assert (form["client_id"], form["client_secret"]) == (CLIENT_ID, CLIENT_SECRET)
    assert "authorization" not in exchange.headers
    (row,) = await _rows(engine, athlete, bystander)
    assert row["user_id"] == athlete.user_id
    assert row["provider"] == "intervals_icu"
    assert row["external_athlete_id"] == "i2049151"
    assert row["scopes"] == ["ACTIVITY:READ"]
    assert (row["refresh_token"], row["expires_at"]) == (None, None)


async def test_reconnecting_replaces_the_row_instead_of_adding_one(
    add_athlete: AddAthlete, engine: AsyncEngine
) -> None:
    athlete = await add_athlete()
    intervals = FakeIntervals()

    with _browser(intervals, athlete) as client:
        _connect(client)
        (first,) = await _rows(engine, athlete)
        intervals.answer = lambda: httpx2.Response(
            200,
            json=TOKEN_RESPONSE | {"access_token": "second-token", "athlete": {"id": "i7"}},
        )
        _connect(client)

    (row,) = await _rows(engine, athlete)
    assert row["external_athlete_id"] == "i7"
    assert Fernet(ENCRYPTION_KEY).decrypt(row["access_token"]) == b"second-token"
    assert row["created_at"] == first["created_at"]
    assert row["updated_at"] > first["updated_at"]


# AC2


async def test_the_stored_token_is_ciphertext_that_only_the_key_opens(
    add_athlete: AddAthlete, engine: AsyncEngine
) -> None:
    athlete = await add_athlete()
    refresh_token = "fake-intervals-refresh-token"
    intervals = FakeIntervals(
        lambda: httpx2.Response(200, json=TOKEN_RESPONSE | {"refresh_token": refresh_token})
    )

    with _browser(intervals, athlete) as client:
        _connect(client)

    (row,) = await _rows(engine, athlete)
    for column, token in (("access_token", ACCESS_TOKEN), ("refresh_token", refresh_token)):
        assert token not in row[column]
        assert Fernet(ENCRYPTION_KEY).decrypt(row[column]) == token.encode()


async def test_no_token_reaches_logs_or_spans(
    add_athlete: AddAthlete, caplog: pytest.LogCaptureFixture
) -> None:
    """Over a connect that works, one whose answer is refused with the token in it, a sync that
    works, one whose answer repeats the token, and a disconnect whose revoke is refused."""
    athlete = await add_athlete()
    exporter = InMemorySpanExporter()
    refresh_token = "fake-intervals-refresh-token"
    tokens = {"access_token": ACCESS_TOKEN, "refresh_token": refresh_token}
    intervals = FakeIntervals(lambda: httpx2.Response(200, json=TOKEN_RESPONSE | tokens))

    with (
        caplog.at_level(logging.DEBUG),
        _browser(intervals, athlete, exporter=exporter) as client,
    ):
        _connect(client)
        intervals.answer = lambda: httpx2.Response(200, json=tokens)
        assert _outcome(_finish(client, _start(client)["state"])) == "failed"
        assert _post(client, SYNC, athlete).status_code == 200
        intervals.activities = lambda _: httpx2.Response(500, json=tokens)
        assert _post(client, SYNC, athlete).status_code == 503
        intervals.revoke = lambda: httpx2.Response(401, json=tokens)
        assert _post(client, DISCONNECT, athlete).status_code == 303
        provider = trace.get_tracer_provider()
        assert isinstance(provider, TracerProvider)
        provider.force_flush(timeout_millis=2000)

    spans = "\n".join(span.to_json() for span in exporter.get_finished_spans())
    for url in (TOKEN_URL, ACTIVITIES_URL, REVOKE_URL):
        assert url in spans
    assert "intervals.icu connection failed" in caplog.text
    for secret in (ACCESS_TOKEN, refresh_token, CLIENT_SECRET, ENCRYPTION_KEY):
        assert secret not in caplog.text
        assert secret not in spans


# AC3


@pytest.mark.parametrize("htmx", [False, True], ids=["plain", "htmx"])
async def test_disconnect_removes_only_the_callers_row(
    add_athlete: AddAthlete, engine: AsyncEngine, htmx: bool
) -> None:
    leaving, staying = await add_athlete(), await add_athlete()
    intervals = FakeIntervals()

    with _browser(intervals, staying) as client:
        _connect(client)
        _sign_in(client, leaving)
        _connect(client)
        response = _post(client, DISCONNECT, leaving, **({"HX-Request": "true"} if htmx else {}))

    if htmx:
        assert (response.status_code, response.headers["HX-Redirect"]) == (200, "/settings")
    else:
        assert (response.status_code, response.headers["location"]) == (303, "/settings")
    assert [row["user_id"] for row in await _rows(engine, leaving, staying)] == [staying.user_id]


async def test_disconnect_works_once_the_config_is_removed(
    add_athlete: AddAthlete, engine: AsyncEngine
) -> None:
    athlete = await add_athlete()
    intervals = FakeIntervals()
    with _browser(intervals, athlete) as client:
        _connect(client)

    with _browser(intervals, athlete, external_token_encryption_key=None) as client:
        response = _post(client, DISCONNECT, athlete)

    assert response.status_code == 303
    assert await _rows(engine, athlete) == []


async def test_deleting_the_account_removes_the_connection(
    add_athlete: AddAthlete, engine: AsyncEngine
) -> None:
    leaving, staying = await add_athlete(), await add_athlete()
    intervals = FakeIntervals()

    with _browser(intervals, staying) as client:
        _connect(client)
        _sign_in(client, leaving)
        _connect(client)
        assert _post(client, "/settings/delete-account", leaving).status_code == 303

    assert [row["user_id"] for row in await _rows(engine, leaving, staying)] == [staying.user_id]


# AC4


async def _insert_row(engine: AsyncEngine, athlete: Athlete) -> None:
    async with engine.begin() as connection:
        await connection.execute(
            text(
                "INSERT INTO external_connections (id, user_id, provider, external_athlete_id,"
                " access_token, scopes, created_at, updated_at) VALUES (:id, :user_id,"
                " 'intervals_icu', 'i1', 'ciphertext', '{ACTIVITY:READ}', :at, :at)"
            ),
            {"id": uuid4(), "user_id": athlete.user_id, "at": datetime(2026, 12, 1, tzinfo=UTC)},
        )


@pytest.mark.parametrize("path", [CONNECT, CALLBACK, DISCONNECT, SYNC])
@pytest.mark.parametrize("status", [UserStatus.PENDING, UserStatus.DISABLED, None])
async def test_a_user_who_is_not_active_is_refused_on_every_integration_route(
    add_athlete: AddAthlete, engine: AsyncEngine, status: UserStatus | None, path: str
) -> None:
    """`None` is a browser with no session. A pending or disabled user still sees the status
    screen, now with a 403 (ADR-0040 amendment)."""
    athlete = await add_athlete(status or UserStatus.ACTIVE)
    await _insert_row(engine, athlete)
    before = await _rows(engine, athlete)
    intervals = FakeIntervals()

    with _browser(intervals, athlete if status else None) as client:
        if path in (DISCONNECT, SYNC):
            response = _post(client, path, athlete)
        else:
            response = client.get(path, params={"code": "fake-code", "state": "fake-state"})

    if status is None:
        assert response.status_code in (401, 403)
    else:
        assert response.status_code == 403
        assert "Sign out" in response.text
    assert intervals.requests == []
    assert await _rows(engine, athlete) == before


@pytest.mark.parametrize(("path", "done"), [(DISCONNECT, 303), (SYNC, 200)])
async def test_a_post_without_a_csrf_token_is_refused(
    add_athlete: AddAthlete, engine: AsyncEngine, path: str, done: int
) -> None:
    athlete = await add_athlete()
    intervals = FakeIntervals()

    with _browser(intervals, athlete) as client:
        _connect(client)
        calls = len(intervals.requests)
        assert client.post(path).status_code == 403
        assert len(await _rows(engine, athlete)) == 1
        assert len(intervals.requests) == calls
        # The same request with the token goes through, so the token is what was missing.
        assert _post(client, path, athlete).status_code == done


# AC5


async def test_a_mismatched_state_stores_nothing(
    add_athlete: AddAthlete, engine: AsyncEngine
) -> None:
    athlete = await add_athlete()
    intervals = FakeIntervals()

    with _browser(intervals, athlete) as client:
        _start(client)
        response = _finish(client, "forged-state")

    assert _outcome(response) == "failed"
    assert intervals.requests == []
    assert await _rows(engine, athlete) == []


async def test_a_stray_callback_leaves_the_flow_in_progress_working(
    add_athlete: AddAthlete, engine: AsyncEngine
) -> None:
    """Another site can send this browser to the callback while the consent screen is open."""
    athlete = await add_athlete()

    with _browser(FakeIntervals(), athlete) as client:
        state = _start(client)["state"]
        assert _outcome(_finish(client, "forged-state")) == "failed"
        response = _finish(client, state)

    assert _outcome(response) == "connected"
    assert [row["user_id"] for row in await _rows(engine, athlete)] == [athlete.user_id]


async def test_a_callback_nobody_started_stores_nothing(
    add_athlete: AddAthlete, engine: AsyncEngine
) -> None:
    athlete = await add_athlete()
    intervals = FakeIntervals()

    with _browser(intervals, athlete) as client:
        response = _finish(client, "any-state")

    assert _outcome(response) == "failed"
    assert intervals.requests == []
    assert await _rows(engine, athlete) == []


async def test_denied_consent_stores_nothing(add_athlete: AddAthlete, engine: AsyncEngine) -> None:
    athlete = await add_athlete()
    intervals = FakeIntervals()

    with _browser(intervals, athlete) as client:
        state = _start(client)["state"]
        response = client.get(CALLBACK, params={"error": "access_denied", "state": state})

    assert _outcome(response) == "denied"
    assert intervals.requests == []
    assert await _rows(engine, athlete) == []


@pytest.mark.parametrize("path", [CONNECT, CALLBACK])
@pytest.mark.parametrize(
    "missing", ["intervals_client_id", "intervals_client_secret", "external_token_encryption_key"]
)
async def test_missing_config_redirects_and_stores_nothing(
    add_athlete: AddAthlete, engine: AsyncEngine, missing: str, path: str
) -> None:
    athlete = await add_athlete()
    intervals = FakeIntervals()

    with _browser(intervals, athlete, **{missing: None}) as client:
        response = client.get(path, params={"code": "fake-code", "state": "fake-state"})

    assert _outcome(response) == "unavailable"
    assert intervals.requests == []
    assert await _rows(engine, athlete) == []


def _times_out() -> httpx2.Response:
    raise httpx2.ConnectTimeout("no answer")


@pytest.mark.parametrize(
    "answer",
    [
        lambda: httpx2.Response(500, text="oops"),
        lambda: httpx2.Response(400, json={"error": "invalid_grant"}),
        lambda: httpx2.Response(200, text="<html>not json</html>"),
        lambda: httpx2.Response(200, json=TOKEN_RESPONSE | {"access_token": ""}),
        lambda: httpx2.Response(200, json=TOKEN_RESPONSE | {"athlete": {"id": " "}}),
        lambda: httpx2.Response(200, json={"access_token": ACCESS_TOKEN, "token_type": "Bearer"}),
        _times_out,
    ],
    ids=["5xx", "invalid-grant", "not-json", "blank-token", "blank-athlete", "bare", "timeout"],
)
async def test_a_failed_or_malformed_token_response_stores_nothing(
    add_athlete: AddAthlete, engine: AsyncEngine, answer: Callable[[], httpx2.Response]
) -> None:
    athlete = await add_athlete()
    intervals = FakeIntervals(answer)

    with _browser(intervals, athlete) as client:
        response = _finish(client, _start(client)["state"])

    assert _outcome(response) == "failed"
    assert len(intervals.requests) == 1
    assert await _rows(engine, athlete) == []


async def test_a_callback_for_a_flow_another_user_started_stores_nothing(
    add_athlete: AddAthlete, engine: AsyncEngine
) -> None:
    """A signs out and B signs in, in one browser, while A's consent screen is open: A's
    Intervals.icu account must not land under B."""
    first, second = await add_athlete(), await add_athlete()
    intervals = FakeIntervals()

    with _browser(intervals, first) as client:
        state = _start(client)["state"]
        _sign_in(client, second)
        response = _finish(client, state)
        # The flow is spent, for the one who started it too.
        _sign_in(client, first)
        replayed = _finish(client, state)

    assert (_outcome(response), _outcome(replayed)) == ("failed", "failed")
    assert intervals.requests == []
    assert await _rows(engine, first, second) == []
