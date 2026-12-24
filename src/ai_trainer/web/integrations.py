import logging
from typing import Literal, Protocol

from authlib.integrations.base_client import OAuthError
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel
from starlette.templating import Jinja2Templates

from ai_trainer.application.cycling_sync import NotConnectedError, SyncCyclingRides
from ai_trainer.application.external_connections import (
    connect_external_account,
    disconnect_external_account,
)
from ai_trainer.application.ports.clock import ClockPort
from ai_trainer.application.ports.cycling_platform import (
    CyclingPlatformPort,
    PlatformReconnectError,
    PlatformUnavailableError,
)
from ai_trainer.application.ports.external_connections import ExternalConnectionsPort
from ai_trainer.domain.external_connections import ExternalGrant, ExternalProvider
from ai_trainer.domain.users import User
from ai_trainer.web.cycling_card import CYCLING_CARD_TEMPLATE, CyclingCard, connected_athlete_id

logger = logging.getLogger(__name__)

# In the signed OAuth-state cookie, next to Authlib's own state: who started the flow.
_STARTED_BY = "intervals_connect_user_id"
_SETTINGS_PATH = "/settings"


class IntervalsOAuthClient(Protocol):
    """The web layer's view of the Intervals.icu OAuth client (ADR-0040 invariant 3): request and
    response types are inherent to the redirect dance, so this stays local to `web/`."""

    async def authorize_redirect(self, request: Request, redirect_uri: str) -> RedirectResponse: ...

    async def fetch_grant(self, request: Request) -> ExternalGrant: ...


class RideSyncCounts(BaseModel):
    """What a sync did with every activity Intervals.icu listed."""

    imported: int
    already_imported: int
    skipped: int


def _back_to_settings(
    outcome: Literal["connected", "denied", "failed", "unavailable"],
) -> RedirectResponse:
    # A fixed flag, never the provider's text; Settings renders the message (#856).
    return RedirectResponse(url=f"{_SETTINGS_PATH}?intervals={outcome}", status_code=303)


_SyncCode = Literal["connect", "reconnect", "retry"]


class _SyncFailedError(HTTPException):
    """A sync that wrote nothing; `code` is the `detail`, typed."""

    def __init__(
        self, status_code: int, code: _SyncCode, headers: dict[str, str] | None = None
    ) -> None:
        super().__init__(status_code=status_code, detail=code, headers=headers)
        self.code = code


def _add_sync(
    router: APIRouter,
    templates: Jinja2Templates,
    *,
    sync_rides: SyncCyclingRides,
    connections: ExternalConnectionsPort,
) -> None:
    async def card(
        request: Request, *, failure: _SyncFailedError | None, imported: int
    ) -> Response:
        user: User = request.state.user
        athlete_id = await connected_athlete_id(user.id, connections=connections)
        window = sync_rides.recent_days
        state = (
            CyclingCard(athlete_id=athlete_id, sync_window_days=window, imported=imported)
            if failure is None
            else CyclingCard(athlete_id=athlete_id, sync_window_days=window, error=failure.code)
        )
        return templates.TemplateResponse(
            request,
            CYCLING_CARD_TEMPLATE,
            {"cycling": state},
            status_code=200 if failure is None else failure.status_code,
            headers=None if failure is None else failure.headers,
        )

    @router.post("/sync", response_model=RideSyncCounts)
    async def intervals_sync(request: Request) -> RideSyncCounts | Response:
        """Imports recent rides as pending drafts (B52). A failure writes nothing and names what
        the athlete can do as a code, `connect`, `reconnect` or `retry`. An htmx request gets the
        Settings card back instead, with the same status (#856)."""
        user: User = request.state.user
        is_htmx = request.headers.get("HX-Request") == "true"
        try:
            counts = await _sync(sync_rides, user)
        except _SyncFailedError as failure:
            if is_htmx:
                return await card(request, failure=failure, imported=0)
            raise
        if is_htmx:
            return await card(request, failure=None, imported=counts.imported)
        return counts


async def _sync(sync_rides: SyncCyclingRides, user: User) -> RideSyncCounts:
    try:
        result = await sync_rides(user.id, timezone=user.timezone)
    except NotConnectedError:
        raise _SyncFailedError(409, "connect") from None
    except PlatformReconnectError as exc:
        logger.warning("intervals.icu sync refused: %s", exc)
        raise _SyncFailedError(409, "reconnect") from None
    except PlatformUnavailableError as exc:
        logger.warning("intervals.icu sync failed: %s", exc)
        headers = None if exc.retry_after is None else {"Retry-After": exc.retry_after}
        raise _SyncFailedError(503, "retry", headers) from None
    return RideSyncCounts(
        imported=result.imported,
        already_imported=result.already_imported,
        skipped=result.skipped,
    )


def build_integrations_router(
    templates: Jinja2Templates,
    *,
    intervals: IntervalsOAuthClient | None,
    connections: ExternalConnectionsPort,
    platform: CyclingPlatformPort,
    sync_rides: SyncCyclingRides,
    clock: ClockPort,
    public_base_url: str,
) -> APIRouter:
    """Wires connect, callback, sync and disconnect for Intervals.icu (ADR-0040, #853, #855).
    `intervals` is None while its settings are incomplete. The active-user gate answers 403 here,
    not 200, to a pending or disabled user."""
    router = APIRouter(prefix="/integrations/intervals")
    _add_sync(router, templates, sync_rides=sync_rides, connections=connections)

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
            user.id,
            ExternalProvider.INTERVALS_ICU,
            connections=connections,
            platform=platform,
        )
        # htmx ignores headers on a 3xx, hence `HX-Redirect` on a 200.
        if request.headers.get("HX-Request") == "true":
            return Response(status_code=200, headers={"HX-Redirect": _SETTINGS_PATH})
        return RedirectResponse(url=_SETTINGS_PATH, status_code=303)

    return router
