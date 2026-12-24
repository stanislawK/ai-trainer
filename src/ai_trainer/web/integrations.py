import logging
from typing import Literal, Protocol

from authlib.integrations.base_client import OAuthError
from fastapi import APIRouter, Request, Response
from fastapi.responses import RedirectResponse

from ai_trainer.application.external_connections import (
    connect_external_account,
    disconnect_external_account,
)
from ai_trainer.application.ports.clock import ClockPort
from ai_trainer.application.ports.external_connections import ExternalConnectionsPort
from ai_trainer.domain.external_connections import ExternalGrant, ExternalProvider
from ai_trainer.domain.users import User

logger = logging.getLogger(__name__)

# In the signed OAuth-state cookie, next to Authlib's own state: who started the flow.
_STARTED_BY = "intervals_connect_user_id"
_SETTINGS_PATH = "/settings"


class IntervalsOAuthClient(Protocol):
    """The web layer's view of the Intervals.icu OAuth client (ADR-0040 invariant 3): request and
    response types are inherent to the redirect dance, so this stays local to `web/`."""

    async def authorize_redirect(self, request: Request, redirect_uri: str) -> RedirectResponse: ...

    async def fetch_grant(self, request: Request) -> ExternalGrant: ...


def _back_to_settings(
    outcome: Literal["connected", "denied", "failed", "unavailable"],
) -> RedirectResponse:
    # A fixed flag, never the provider's text; Settings renders the message (#856).
    return RedirectResponse(url=f"{_SETTINGS_PATH}?intervals={outcome}", status_code=303)


def build_integrations_router(
    *,
    intervals: IntervalsOAuthClient | None,
    connections: ExternalConnectionsPort,
    clock: ClockPort,
    public_base_url: str,
) -> APIRouter:
    """Wires connect, callback and disconnect for Intervals.icu (ADR-0040, #853). `intervals` is
    None while its settings are incomplete. The active-user gate answers 403 here, not 200, to a
    pending or disabled user."""
    router = APIRouter(prefix="/integrations/intervals")

    @router.get("/connect")
    async def intervals_connect(request: Request) -> RedirectResponse:
        if intervals is None:
            return _back_to_settings("unavailable")
        user: User = request.state.user
        request.session[_STARTED_BY] = str(user.id)
        redirect_uri = public_base_url + request.app.url_path_for("intervals_callback")
        return await intervals.authorize_redirect(request, redirect_uri)

    @router.get("/callback", name="intervals_callback")
    async def intervals_callback(request: Request) -> RedirectResponse:
        if intervals is None:
            return _back_to_settings("unavailable")
        user: User = request.state.user
        # Authlib's state proves the same browser started the flow, not the same user: after a
        # sign-out and sign-in in between, one athlete's account would land under another.
        if request.session.get(_STARTED_BY) != str(user.id):
            request.session.pop(_STARTED_BY, None)
            logger.warning("intervals.icu connection failed: not started by this user")
            return _back_to_settings("failed")
        try:
            grant = await intervals.fetch_grant(request)
        except OAuthError as exc:
            # The code only, escaped and capped: on a GET callback it comes from the URL.
            logger.warning("intervals.icu connection failed: %.80r", exc.error)
            return _back_to_settings("denied" if exc.error == "access_denied" else "failed")
        # A failed exchange doesn't spend it: another site can send the browser here with a junk
        # state while the athlete is still on the consent screen.
        request.session.pop(_STARTED_BY, None)
        await connect_external_account(user.id, grant, connections=connections, clock=clock)
        return _back_to_settings("connected")

    @router.post("/disconnect")
    async def intervals_disconnect(request: Request) -> Response:
        user: User = request.state.user
        await disconnect_external_account(
            user.id, ExternalProvider.INTERVALS_ICU, connections=connections
        )
        # htmx ignores headers on a 3xx, hence `HX-Redirect` on a 200.
        if request.headers.get("HX-Request") == "true":
            return Response(status_code=200, headers={"HX-Redirect": _SETTINGS_PATH})
        return RedirectResponse(url=_SETTINGS_PATH, status_code=303)

    return router
