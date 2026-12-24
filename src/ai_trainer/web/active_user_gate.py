from collections.abc import Sequence

from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import RedirectResponse, Response
from starlette.templating import Jinja2Templates
from starlette.types import ASGIApp

from ai_trainer.adapters.log_records import bind_user_id
from ai_trainer.application.auth import resolve_authenticated_user
from ai_trainer.application.ports.clock import ClockPort
from ai_trainer.application.ports.sessions import SessionsRepositoryPort
from ai_trainer.application.ports.users import UsersRepositoryPort
from ai_trainer.domain.users import UserStatus, is_admin_email
from ai_trainer.web.api.paths import is_token_api
from ai_trainer.web.auth import SESSION_COOKIE_NAME, parse_session_id

# Every route except sign-in, the callback, sign-out, health and static assets requires an
# `active` user (ADR-0005 invariants 2 and 7). The status screen itself needs no exemption:
# it is rendered in place of the requested route, never at a route of its own. `/sign-in`
# resolves its own session and decides for itself whether to redirect (ticket #43).
_EXEMPT_PATHS = frozenset({"/auth/login", "/auth/callback", "/auth/logout", "/health", "/sign-in"})
_EXEMPT_PREFIXES = ("/static/",)


def _is_exempt(path: str) -> bool:
    # FastAPI's own router redirects a trailing-slash request (e.g. a health probe hitting
    # `/health/`) to its canonical path, but that redirect only happens once routing is
    # reached — downstream of this middleware. Comparing the un-trailed path here keeps a
    # trailing slash on an otherwise-exempt route from being refused before it ever gets
    # that chance.
    canonical = path.rstrip("/") or "/"
    # The token routes authenticate by bearer token alone, so a session cookie never does
    # (ADR-0036, ADR-0005 as amended).
    return (
        canonical in _EXEMPT_PATHS or path.startswith(_EXEMPT_PREFIXES) or is_token_api(canonical)
    )


_SIGN_IN_PATH = "/sign-in"
_ONBOARDING_PATH = "/onboarding"

# An `active` user who hasn't finished onboarding (`onboarded_at` is null) is sent to
# onboarding, which resumes at their next card (ADR-0028), from every app page except these:
# onboarding itself, Settings (account deletion works before onboarding), Admin, and the routes
# already exempt above, which never reach this check (ADR-0006, ticket #74).
_ONBOARDING_EXEMPT_ROOTS = ("/onboarding", "/settings", "/admin")


def _is_onboarding_exempt(path: str) -> bool:
    canonical = path.rstrip("/") or "/"
    return any(
        canonical == root or canonical.startswith(f"{root}/") for root in _ONBOARDING_EXEMPT_ROOTS
    )


# Here a `pending` or `disabled` user gets the same status screen with a 403, so a refused
# connect or disconnect never reads as done (ADR-0040 amendment, #853). Elsewhere it is a 200.
_FORBIDDEN_ROOT = "/integrations/"


def _status_screen_code(path: str) -> int:
    return 403 if path.startswith(_FORBIDDEN_ROOT) else 200


def _is_home(path: str) -> bool:
    return (path.rstrip("/") or "/") == "/"


class ActiveUserGateMiddleware(BaseHTTPMiddleware):
    """Resolves the session and its user fresh on every request (ticket #14).

    An unauthenticated request to a non-exempt route is refused outright. A `pending` or
    `disabled` user gets the neutral status screen rendered in place of the requested route,
    so a status change in the database takes effect on that user's next request with no new
    sign-in and no separate URL to redirect through.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        users: UsersRepositoryPort,
        sessions: SessionsRepositoryPort,
        clock: ClockPort,
        templates: Jinja2Templates,
        admin_emails: Sequence[str],
    ) -> None:
        super().__init__(app)
        self._users = users
        self._sessions = sessions
        self._clock = clock
        self._templates = templates
        self._admin_emails = admin_emails

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        if _is_exempt(request.url.path):
            return await call_next(request)

        raw_session_id = request.cookies.get(SESSION_COOKIE_NAME)
        is_htmx = request.headers.get("HX-Request") == "true"
        if not raw_session_id and _is_home(request.url.path):
            # A first visit has no cookie and nothing to explain, so it goes to sign-in (F11).
            # A cookie that no longer resolves still gets the 401 page below, so the athlete
            # learns why. htmx ignores headers on a 3xx, hence `HX-Redirect` on a 200.
            if is_htmx:
                return Response(status_code=200, headers={"HX-Redirect": _SIGN_IN_PATH})
            return RedirectResponse(url=_SIGN_IN_PATH, status_code=303)

        session_id = parse_session_id(raw_session_id)
        user = (
            None
            if session_id is None
            else await resolve_authenticated_user(
                session_id, sessions=self._sessions, users=self._users, clock=self._clock
            )
        )
        if user is None:
            template_name = "partials/errors/401.html" if is_htmx else "pages/errors/401.html"
            return self._templates.TemplateResponse(request, template_name, status_code=401)

        if user.status is not UserStatus.ACTIVE:
            template_name = "partials/auth/status.html" if is_htmx else "pages/auth/status.html"
            return self._templates.TemplateResponse(
                request,
                template_name,
                {"status": user.status.value, "email": user.email},
                status_code=_status_screen_code(request.url.path),
            )

        request.state.user = user
        bind_user_id(user.id)
        request.state.is_admin = is_admin_email(user.email, self._admin_emails)
        if user.onboarded_at is None and not _is_onboarding_exempt(request.url.path):
            if is_htmx:
                return Response(status_code=200, headers={"HX-Redirect": _ONBOARDING_PATH})
            return RedirectResponse(url=_ONBOARDING_PATH, status_code=303)
        return await call_next(request)
