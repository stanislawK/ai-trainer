from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse
from fastapi.testclient import TestClient

from ai_trainer.domain.sessions import NewSession, Session
from ai_trainer.domain.users import NewUser, User, UserStatus
from ai_trainer.web.active_user_gate import ActiveUserGateMiddleware
from ai_trainer.web.auth import SESSION_COOKIE_NAME
from ai_trainer.web.templating import build_templates

FROZEN_NOW = datetime(2026, 9, 22, 12, 0, tzinfo=UTC)


class FakeClock:
    def now(self) -> datetime:
        return FROZEN_NOW


class FakeUsersRepository:
    def __init__(self, *users: User) -> None:
        self._users = {user.id: user for user in users}

    async def get_by_sub(self, sub: str) -> User | None:
        raise NotImplementedError

    async def get(self, user_id: UUID) -> User | None:
        return self._users.get(user_id)

    async def create(self, new_user: NewUser) -> User:
        raise NotImplementedError

    async def list_all(self) -> list[User]:
        raise NotImplementedError

    async def delete(self, user_id: UUID) -> None:
        raise NotImplementedError


class FakeSessionsRepository:
    def __init__(self, *sessions: Session) -> None:
        self._sessions = {session.id: session for session in sessions}

    async def create(self, new_session: NewSession) -> Session:
        raise NotImplementedError

    async def get(self, session_id: UUID) -> Session | None:
        return self._sessions.get(session_id)

    async def delete(self, session_id: UUID) -> None:
        raise NotImplementedError

    async def delete_for_user(self, user_id: UUID) -> None:
        raise NotImplementedError


def _user(status: UserStatus, *, onboarded: bool = True) -> User:
    return User(
        id=uuid4(),
        sub="google-sub-1",
        email="athlete@example.com",
        name="Athlete",
        locale="en",
        status=status,
        created_at=FROZEN_NOW,
        onboarded_at=FROZEN_NOW if onboarded else None,
    )


def _session(user: User, *, expires_at: datetime | None = None) -> Session:
    return Session(
        id=uuid4(),
        user_id=user.id,
        expires_at=expires_at or FROZEN_NOW + timedelta(days=1),
        created_at=FROZEN_NOW,
    )


def _client(
    *,
    users: FakeUsersRepository,
    sessions: FakeSessionsRepository,
    admin_emails: list[str] | None = None,
) -> TestClient:
    app = FastAPI()

    @app.get("/protected")
    async def protected() -> PlainTextResponse:
        return PlainTextResponse("feature content")

    @app.get("/health")
    async def health() -> PlainTextResponse:
        return PlainTextResponse("ok")

    @app.get("/")
    async def home() -> PlainTextResponse:
        return PlainTextResponse("home")

    @app.get("/settings")
    async def settings_probe() -> PlainTextResponse:
        return PlainTextResponse("settings")

    @app.post("/settings/delete-account")
    async def delete_probe() -> PlainTextResponse:
        return PlainTextResponse("deleted")

    @app.get("/admin")
    async def admin_probe() -> PlainTextResponse:
        return PlainTextResponse("admin")

    @app.get("/admin/users")
    async def admin_users_probe() -> PlainTextResponse:
        return PlainTextResponse("admin users")

    @app.post("/auth/logout")
    async def logout_probe() -> PlainTextResponse:
        return PlainTextResponse("logged out")

    @app.get("/onboarding")
    async def onboarding_probe() -> PlainTextResponse:
        return PlainTextResponse("onboarding")

    @app.get("/api/admin/knowledge/sources")
    async def api_probe() -> PlainTextResponse:
        return PlainTextResponse("api")

    @app.get("/api/admin/ops/version")
    async def ops_api_probe() -> PlainTextResponse:
        return PlainTextResponse("ops")

    @app.get("/api/admin/opsx")
    async def ops_look_alike_probe() -> PlainTextResponse:
        return PlainTextResponse("ops look-alike")

    @app.get("/api/admin/field/chats")
    async def field_api_probe() -> PlainTextResponse:
        return PlainTextResponse("field")

    @app.get("/api/admin/fieldx")
    async def field_look_alike_probe() -> PlainTextResponse:
        return PlainTextResponse("field look-alike")

    @app.get("/api/admin/knowledgex")
    async def look_alike_probe() -> PlainTextResponse:
        return PlainTextResponse("look-alike")

    @app.get("/integrations/intervals/connect")
    async def integrations_probe() -> PlainTextResponse:
        return PlainTextResponse("feature content")

    @app.get("/integrationsx")
    async def integrations_look_alike_probe() -> PlainTextResponse:
        return PlainTextResponse("feature content")

    @app.get("/is-admin")
    async def is_admin_probe(request: Request) -> PlainTextResponse:
        return PlainTextResponse(str(request.state.is_admin))

    app.add_middleware(
        ActiveUserGateMiddleware,
        users=users,
        sessions=sessions,
        clock=FakeClock(),
        templates=build_templates(),
        admin_emails=admin_emails or [],
    )
    return TestClient(app)


def test_exempt_route_is_reachable_with_no_cookie_at_all() -> None:
    client = _client(users=FakeUsersRepository(), sessions=FakeSessionsRepository())

    response = client.get("/health")

    assert response.status_code == 200
    assert response.text == "ok"


def test_exempt_route_with_a_trailing_slash_is_still_reachable() -> None:
    """FastAPI's own router redirects `/health/` to `/health` (307) once routing is reached —
    downstream of this middleware. Regression: the gate used to compare the raw path against
    the exempt set with no normalization, so this trailing-slash request never got the chance
    to reach that redirect and was refused (401) instead."""
    client = _client(users=FakeUsersRepository(), sessions=FakeSessionsRepository())

    redirect = client.get("/health/", follow_redirects=False)
    assert redirect.status_code == 307

    response = client.get("/health/")

    assert response.status_code == 200
    assert response.text == "ok"


def test_feature_route_with_no_cookie_is_refused() -> None:
    client = _client(users=FakeUsersRepository(), sessions=FakeSessionsRepository())

    response = client.get("/protected")

    assert response.status_code == 401
    assert "sign in" in response.text.lower()


def test_feature_route_with_no_cookie_is_refused_with_a_link_to_sign_in() -> None:
    client = _client(users=FakeUsersRepository(), sessions=FakeSessionsRepository())

    response = client.get("/protected")

    assert 'href="/sign-in"' in response.text


def test_unauthorized_response_is_an_htmx_partial_for_an_hx_request() -> None:
    client = _client(users=FakeUsersRepository(), sessions=FakeSessionsRepository())

    response = client.get("/protected", headers={"HX-Request": "true"})

    assert response.status_code == 401
    assert "<html" not in response.text


def test_feature_route_with_a_malformed_cookie_is_refused() -> None:
    client = _client(users=FakeUsersRepository(), sessions=FakeSessionsRepository())
    client.cookies.set(SESSION_COOKIE_NAME, "not-a-uuid")

    response = client.get("/protected")

    assert response.status_code == 401


def test_feature_route_with_an_unknown_session_is_refused() -> None:
    client = _client(users=FakeUsersRepository(), sessions=FakeSessionsRepository())
    client.cookies.set(SESSION_COOKIE_NAME, str(uuid4()))

    response = client.get("/protected")

    assert response.status_code == 401


def test_feature_route_with_an_expired_session_is_refused() -> None:
    user = _user(UserStatus.ACTIVE)
    session = _session(user, expires_at=FROZEN_NOW - timedelta(seconds=1))
    client = _client(users=FakeUsersRepository(user), sessions=FakeSessionsRepository(session))
    client.cookies.set(SESSION_COOKIE_NAME, str(session.id))

    response = client.get("/protected")

    assert response.status_code == 401


def test_active_user_reaches_the_feature_route() -> None:
    user = _user(UserStatus.ACTIVE)
    session = _session(user)
    client = _client(users=FakeUsersRepository(user), sessions=FakeSessionsRepository(session))
    client.cookies.set(SESSION_COOKIE_NAME, str(session.id))

    response = client.get("/protected")

    assert response.status_code == 200
    assert response.text == "feature content"


def test_pending_user_gets_the_status_screen_instead_of_the_feature_route() -> None:
    user = _user(UserStatus.PENDING)
    session = _session(user)
    client = _client(users=FakeUsersRepository(user), sessions=FakeSessionsRepository(session))
    client.cookies.set(SESSION_COOKIE_NAME, str(session.id))

    response = client.get("/protected")

    assert response.status_code == 200
    assert "feature content" not in response.text
    assert "on the list" in response.text


def test_disabled_user_gets_the_status_screen_instead_of_the_feature_route() -> None:
    user = _user(UserStatus.DISABLED)
    session = _session(user)
    client = _client(users=FakeUsersRepository(user), sessions=FakeSessionsRepository(session))
    client.cookies.set(SESSION_COOKIE_NAME, str(session.id))

    response = client.get("/protected")

    assert response.status_code == 200
    assert "feature content" not in response.text
    assert "This account is paused" in response.text


@pytest.mark.parametrize("status", [UserStatus.PENDING, UserStatus.DISABLED])
@pytest.mark.parametrize(
    ("path", "expected"), [("/integrations/intervals/connect", 403), ("/integrationsx", 200)]
)
def test_the_status_screen_is_a_403_under_integrations_only(
    status: UserStatus, path: str, expected: int
) -> None:
    user = _user(status)
    session = _session(user)
    client = _client(users=FakeUsersRepository(user), sessions=FakeSessionsRepository(session))
    client.cookies.set(SESSION_COOKIE_NAME, str(session.id))

    response = client.get(path)

    assert response.status_code == expected
    assert "feature content" not in response.text
    assert 'hx-post="/auth/logout"' in response.text


def test_pending_user_status_screen_shows_their_own_email_as_signed_in() -> None:
    """The designed status card shows a "Signed in as ..." badge (ADR-0019, ticket #44) —
    that's the user's own account, not "another account" in F8's sense."""
    user = _user(UserStatus.PENDING)
    session = _session(user)
    client = _client(users=FakeUsersRepository(user), sessions=FakeSessionsRepository(session))
    client.cookies.set(SESSION_COOKIE_NAME, str(session.id))

    response = client.get("/protected")

    assert f"Signed in as {user.email}" in response.text


def test_pending_user_status_screen_offers_only_sign_out() -> None:
    user = _user(UserStatus.PENDING)
    session = _session(user)
    client = _client(users=FakeUsersRepository(user), sessions=FakeSessionsRepository(session))
    client.cookies.set(SESSION_COOKIE_NAME, str(session.id))

    response = client.get("/protected")

    assert 'hx-post="/auth/logout"' in response.text


def test_pending_user_status_screen_names_no_other_account() -> None:
    """The designed copy names "an admin" generically (ADR-0019, ticket #44) without giving
    contact details — F8's guarantee is about not identifying *other accounts*, checked here
    against a second user who isn't the one signed in."""
    user = _user(UserStatus.PENDING)
    other = User(
        id=uuid4(),
        sub="google-sub-2",
        email="other-athlete@example.com",
        name="Other Athlete",
        locale="en",
        status=UserStatus.ACTIVE,
        created_at=FROZEN_NOW,
    )
    session = _session(user)
    client = _client(
        users=FakeUsersRepository(user, other), sessions=FakeSessionsRepository(session)
    )
    client.cookies.set(SESSION_COOKIE_NAME, str(session.id))

    response = client.get("/protected")

    assert other.email not in response.text


def test_active_user_whose_email_is_not_an_admin_email_has_is_admin_false() -> None:
    user = _user(UserStatus.ACTIVE)
    session = _session(user)
    client = _client(
        users=FakeUsersRepository(user), sessions=FakeSessionsRepository(session), admin_emails=[]
    )
    client.cookies.set(SESSION_COOKIE_NAME, str(session.id))

    response = client.get("/is-admin")

    assert response.text == "False"


def test_active_user_whose_email_is_an_admin_email_has_is_admin_true() -> None:
    user = _user(UserStatus.ACTIVE)
    session = _session(user)
    client = _client(
        users=FakeUsersRepository(user),
        sessions=FakeSessionsRepository(session),
        admin_emails=[user.email],
    )
    client.cookies.set(SESSION_COOKIE_NAME, str(session.id))

    response = client.get("/is-admin")

    assert response.text == "True"


def test_admin_email_match_is_case_insensitive_on_the_gate() -> None:
    user = _user(UserStatus.ACTIVE)
    session = _session(user)
    client = _client(
        users=FakeUsersRepository(user),
        sessions=FakeSessionsRepository(session),
        admin_emails=[user.email.upper()],
    )
    client.cookies.set(SESSION_COOKIE_NAME, str(session.id))

    response = client.get("/is-admin")

    assert response.text == "True"


def test_pending_user_status_screen_is_an_htmx_partial_for_an_hx_request() -> None:
    user = _user(UserStatus.PENDING)
    session = _session(user)
    client = _client(users=FakeUsersRepository(user), sessions=FakeSessionsRepository(session))
    client.cookies.set(SESSION_COOKIE_NAME, str(session.id))

    response = client.get("/protected", headers={"HX-Request": "true"})

    assert response.status_code == 200
    assert "<html" not in response.text


def _not_onboarded_client() -> TestClient:
    user = _user(UserStatus.ACTIVE, onboarded=False)
    session = _session(user)
    client = _client(users=FakeUsersRepository(user), sessions=FakeSessionsRepository(session))
    client.cookies.set(SESSION_COOKIE_NAME, str(session.id))
    return client


def test_active_user_without_onboarded_at_opening_home_lands_on_onboarding() -> None:
    client = _not_onboarded_client()

    response = client.get("/", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/onboarding"


def test_active_user_without_onboarded_at_is_redirected_from_a_feature_route() -> None:
    client = _not_onboarded_client()

    response = client.get("/protected", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == "/onboarding"


def test_not_onboarded_htmx_request_is_redirected_with_hx_redirect() -> None:
    client = _not_onboarded_client()

    response = client.get("/protected", headers={"HX-Request": "true"})

    assert response.status_code == 200
    assert response.headers["HX-Redirect"] == "/onboarding"


def test_onboarded_user_is_not_redirected_to_onboarding() -> None:
    user = _user(UserStatus.ACTIVE)
    session = _session(user)
    client = _client(users=FakeUsersRepository(user), sessions=FakeSessionsRepository(session))
    client.cookies.set(SESSION_COOKIE_NAME, str(session.id))

    response = client.get("/", follow_redirects=False)

    assert response.status_code == 200
    assert response.text == "home"


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/settings"),
        ("POST", "/settings/delete-account"),
        ("GET", "/admin"),
        ("GET", "/admin/users"),
        ("POST", "/auth/logout"),
        ("GET", "/onboarding"),
        ("GET", "/health"),
    ],
)
def test_not_onboarded_user_still_reaches_settings_admin_sign_out_and_onboarding(
    method: str, path: str
) -> None:
    client = _not_onboarded_client()

    response = client.request(method, path, follow_redirects=False)

    assert response.status_code == 200


def test_pending_user_still_sees_the_status_screen_not_the_onboarding_redirect() -> None:
    user = _user(UserStatus.PENDING, onboarded=False)
    session = _session(user)
    client = _client(users=FakeUsersRepository(user), sessions=FakeSessionsRepository(session))
    client.cookies.set(SESSION_COOKIE_NAME, str(session.id))

    response = client.get("/", follow_redirects=False)

    assert response.status_code == 200
    assert "on the list" in response.text.lower()


def test_the_token_routes_are_left_to_their_own_authentication() -> None:
    """ADR-0036, ADR-0038: the token APIs authenticate by token, so the session gate stands
    aside; look-alike paths are still gated."""
    client = _client(users=FakeUsersRepository(), sessions=FakeSessionsRepository())

    assert client.get("/api/admin/knowledge/sources").text == "api"
    assert client.get("/api/admin/knowledgex").status_code == 401
    assert client.get("/api/admin/ops/version").text == "ops"
    assert client.get("/api/admin/opsx").status_code == 401
    assert client.get("/api/admin/field/chats").text == "field"
    assert client.get("/api/admin/fieldx").status_code == 401
