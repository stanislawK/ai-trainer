"""The cycling sync card in Settings (PRD 0015 F26, ADR-0040, #856), with fake ports."""

from collections.abc import Sequence
from datetime import date, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from ai_trainer.application.cycling_sync import SyncCyclingRides
from ai_trainer.application.external_connections import connect_external_account
from ai_trainer.application.ports.cycling_platform import (
    CompletedRides,
    PlatformReconnectError,
    PlatformUnavailableError,
)
from ai_trainer.application.venues import MyGyms
from ai_trainer.domain.external_connections import ExternalGrant, ExternalProvider
from ai_trainer.domain.sports.cycling.imports import PlatformRide
from ai_trainer.domain.sports.registry import default_sport_registry
from ai_trainer.domain.users import User
from ai_trainer.web.active_user_gate import ActiveUserGateMiddleware
from ai_trainer.web.auth import SESSION_COOKIE_NAME
from ai_trainer.web.integrations import build_integrations_router
from ai_trainer.web.settings import build_settings_router
from ai_trainer.web.templating import build_templates
from tests.unit.test_cycling_sync import REPLY, FakeImports
from tests.unit.test_external_connections import FakeConnections
from tests.unit.test_settings_route import (
    FakeClock,
    FakeSessionsRepository,
    FakeSports,
    FakeUsersRepository,
    NoGyms,
    NoPlans,
    _session,
    _user,
)

TOKEN = "secret-intervals-token"
HTMX = {"HX-Request": "true"}
SYNC = 'hx-post="/integrations/intervals/sync"'
DISCONNECT = 'hx-post="/integrations/intervals/disconnect"'
CONNECT = 'href="/integrations/intervals/connect"'


def _cyclist() -> User:
    # Onboarded, or the gate sends every POST to `/onboarding`.
    return _user().model_copy(update={"onboarded_at": FakeClock().now()})


class FakePlatform:
    def __init__(self, *rides: str, error: Exception | None = None) -> None:
        self.rides = rides
        self.error = error

    async def completed_rides(self, token: SecretStr, oldest: date) -> CompletedRides:
        if self.error is not None:
            raise self.error
        rides = tuple(
            PlatformRide(
                provider="intervals_icu",
                external_id=ride,
                occurred_on=date(2026, 9, 20),
                moving_time_s=3600.0,
            )
            for ride in self.rides
        )
        return CompletedRides(rides=rides, skipped=0)

    async def revoke(self, token: SecretStr) -> None:
        return None


async def _connections(user_id: UUID, athlete_id: str = "i48291") -> FakeConnections:
    connections = FakeConnections()
    await _connect(connections, user_id, athlete_id)
    return connections


async def _connect(connections: FakeConnections, user_id: UUID, athlete_id: str) -> None:
    grant = ExternalGrant(
        provider=ExternalProvider.INTERVALS_ICU,
        external_athlete_id=athlete_id,
        access_token=SecretStr(TOKEN),
        refresh_token=SecretStr(TOKEN + "-refresh"),
        scopes=("ACTIVITY:READ",),
        expires_in=timedelta(days=1),
    )
    await connect_external_account(user_id, grant, connections=connections, clock=FakeClock())


def _client(
    user: User,
    connections: FakeConnections,
    *,
    sports: Sequence[str] = ("cycling",),
    platform: FakePlatform | None = None,
    imports: FakeImports | None = None,
    retention_days: int = 14,
) -> TestClient:
    platform = platform or FakePlatform()
    session = _session(user)
    users = FakeUsersRepository(user)
    templates = build_templates()
    sync_rides = SyncCyclingRides(
        platform=platform,
        connections=connections,
        imports=imports or FakeImports(),
        clock=FakeClock(),
        reply=REPLY,
        retention_days=retention_days,
    )
    app = FastAPI()
    app.include_router(
        build_settings_router(
            templates,
            users=users,
            profile=FakeSports(*sports),
            connections=connections,
            sync_window_days=sync_rides.recent_days,
            gyms=MyGyms(NoGyms(), FakeClock()),
            plans=NoPlans(),
            sports=default_sport_registry(),
            clock=FakeClock(),
        )
    )
    app.include_router(
        build_integrations_router(
            templates,
            intervals=None,
            connections=connections,
            platform=platform,
            sync_rides=sync_rides,
            clock=FakeClock(),
            public_base_url="http://testserver",
        )
    )
    app.add_middleware(
        ActiveUserGateMiddleware,
        users=users,
        sessions=FakeSessionsRepository(session),
        clock=FakeClock(),
        templates=templates,
        admin_emails=[],
    )
    client = TestClient(app)
    client.cookies.set(SESSION_COOKIE_NAME, str(session.id))
    return client


@pytest.mark.parametrize("headers", [{}, HTMX], ids=["page", "partial"])
async def test_only_a_cycling_athlete_sees_the_disconnected_card(
    headers: dict[str, str],
) -> None:
    user = _cyclist()
    # Another athlete's connection is not this one's.
    connections = await _connections(uuid4())

    cyclist = _client(user, connections).get("/settings", headers=headers).text
    climber = _client(user, connections, sports=("climbing", "gym")).get(
        "/settings", headers=headers
    )

    assert "Connect Intervals.icu</span>" in cyclist
    assert CONNECT in cyclist
    assert SYNC not in cyclist
    assert "Intervals.icu" not in climber.text
    assert "Cycling sync" not in climber.text


async def test_connected_card_shows_status_checklist_sync_and_disconnect() -> None:
    user = _cyclist()
    connections = await _connections(user.id)
    await _connect(connections, uuid4(), "i999")

    page = _client(user, connections).get("/settings").text

    assert ">Connected</span>" in page
    assert "Athlete i48291" in page
    assert "i999" not in page
    assert "Link Auuki in 3 quick steps" in page
    assert page.count("<li", page.index("Link Auuki in 3 quick steps")) >= 3
    assert SYNC in page
    assert "Sync rides</span>" in page
    assert DISCONNECT in page
    assert CONNECT not in page


@pytest.mark.parametrize(
    ("known", "message"),
    [
        (("i1", "i2"), "All rides up to date."),
        (("i1",), "Imported 1 new ride as a draft."),
        ((), "Imported 2 new rides as drafts."),
    ],
    ids=["0", "1", "2"],
)
async def test_htmx_sync_returns_the_card_with_the_count_or_up_to_date(
    known: tuple[str, ...], message: str
) -> None:
    user = _cyclist()
    client = _client(
        user,
        await _connections(user.id),
        platform=FakePlatform("i1", "i2"),
        imports=FakeImports(*known),
    )

    response = client.post("/integrations/intervals/sync", headers=HTMX)

    assert response.status_code == 200
    assert "<html" not in response.text
    assert response.text.lstrip().startswith('<section id="cycling-sync"')
    assert message in response.text
    assert 'role="status"' in response.text
    assert "Synced just now" in response.text
    assert SYNC in response.text
    assert DISCONNECT in response.text


async def test_disconnect_returns_the_card_to_disconnected() -> None:
    user = _cyclist()
    connections = await _connections(user.id)
    client = _client(user, connections)
    assert DISCONNECT in client.get("/settings").text

    response = client.post("/integrations/intervals/disconnect", headers=HTMX)

    assert response.headers["HX-Redirect"] == "/settings"
    page = client.get("/settings").text
    assert CONNECT in page
    assert SYNC not in page


@pytest.mark.parametrize(
    ("error", "status", "action"),
    [
        (None, 409, CONNECT),
        (PlatformReconnectError(), 409, CONNECT),
        (PlatformUnavailableError("timeout", retry_after="60"), 503, SYNC),
    ],
    ids=["connect", "reconnect", "retry"],
)
async def test_htmx_sync_error_renders_an_alert_with_retry_or_reconnect(
    error: Exception | None, status: int, action: str
) -> None:
    user = _cyclist()
    connections = FakeConnections() if error is None else await _connections(user.id)
    client = _client(user, connections, platform=FakePlatform(error=error))

    response = client.post("/integrations/intervals/sync", headers=HTMX)

    assert response.status_code == status
    assert response.headers.get("Retry-After") == ("60" if status == 503 else None)
    assert response.text.lstrip().startswith('<section id="cycling-sync"')
    assert 'role="alert"' in response.text
    assert action in response.text
    assert ("Try again</span>" in response.text) is (action == SYNC)
    assert ("Reconnect Intervals.icu</span>" in response.text) is isinstance(
        error, PlatformReconnectError
    )


@pytest.mark.parametrize(
    ("flag", "connected", "message"),
    [
        ("connected", True, "Intervals.icu connected."),
        ("denied", False, "Access wasn&#39;t allowed, so nothing was connected."),
        ("failed", False, "Connecting didn&#39;t work. Try again."),
        ("unavailable", False, "Connecting Intervals.icu isn&#39;t available yet."),
        ("nonsense", False, None),
        ("connected", False, None),
    ],
    ids=["connected", "denied", "failed", "unavailable", "unknown", "forged"],
)
async def test_connect_outcome_flag_renders_its_message(
    flag: str, connected: bool, message: str | None
) -> None:
    user = _cyclist()
    connections = await _connections(user.id) if connected else FakeConnections()

    page = _client(user, connections).get(f"/settings?intervals={flag}").text

    if message is None:
        assert "data-cycling-outcome" not in page
    else:
        assert message.replace("&#39;", "'") in page.replace("&#39;", "'")
        assert "data-cycling-outcome" in page


async def test_card_never_holds_the_token() -> None:
    user = _cyclist()
    client = _client(user, await _connections(user.id), platform=FakePlatform("i1"))

    page = client.get("/settings").text
    partial = client.post("/integrations/intervals/sync", headers=HTMX).text

    assert "i48291" in page
    assert TOKEN not in page + partial


async def test_a_failed_disconnect_swaps_nothing_into_the_button() -> None:
    user = _cyclist()

    page = _client(user, await _connections(user.id)).get("/settings").text

    button = page[page.index(DISCONNECT) :].split(">", 1)[0]
    assert 'hx-status:4xx="swap:none"' in button
    assert 'hx-status:5xx="swap:none"' in button


async def test_sync_swaps_only_the_answers_the_card_renders() -> None:
    user = _cyclist()

    page = _client(user, await _connections(user.id)).get("/settings").text

    button = page[page.index(SYNC) :].split(">", 1)[0]
    assert 'hx-status:409="swap:outerHTML"' in button
    assert 'hx-status:503="swap:outerHTML"' in button
    assert 'hx-status:4xx="swap:none"' in button
    assert 'hx-status:5xx="swap:none"' in button


async def test_card_carries_a_hidden_alert_for_a_request_with_no_answer_to_show() -> None:
    user = _cyclist()

    page = _client(user, await _connections(user.id)).get("/settings").text

    alert = page[page.index("data-cycling-failed") - 200 :].split("data-cycling-failed", 1)
    assert 'role="alert"' in alert[0] + alert[1].split(">", 1)[0]
    assert "hidden" in alert[1].split(">", 1)[0]
    assert "That didn&#39;t work." in page or "That didn't work." in page
    assert "/static/js/cycling_sync.js" in page


async def test_no_card_until_onboarding_is_finished() -> None:
    # `/integrations/...` would send them to `/onboarding`, so its buttons would not work.
    user = _user()

    page = _client(user, FakeConnections()).get("/settings").text

    assert "Cycling sync" not in page


@pytest.mark.parametrize(
    ("retention_days", "window"), [(30, "14 days"), (7, "7 days"), (1, "1 day…")]
)
async def test_syncing_text_names_the_window_a_sync_really_reads(
    retention_days: int, window: str
) -> None:
    user = _cyclist()
    client = _client(user, await _connections(user.id), retention_days=retention_days)

    page = client.get("/settings").text
    partial = client.post("/integrations/intervals/sync", headers=HTMX).text

    assert f"rides from the last {window}" in page
    assert f"rides from the last {window}" in partial
