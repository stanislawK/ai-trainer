import re
from datetime import timedelta
from typing import Annotated

from authlib.integrations.base_client import OAuthError
from fastapi import Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints

from ai_trainer.adapters.google_oauth import StarletteOAuth2AppLike
from ai_trainer.domain.external_connections import ExternalGrant, ExternalProvider

AUTHORIZE_URL = "https://intervals.icu/oauth/authorize"
TOKEN_URL = "https://intervals.icu/api/oauth/token"
# All a ride import needs (ADR-0040 decision 1); `CALENDAR:WRITE` comes with the workout push.
SCOPE = "ACTIVITY:READ"

_Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class _Athlete(BaseModel):
    model_config = ConfigDict(coerce_numbers_to_str=True, hide_input_in_errors=True)

    id: _Text


class _TokenResponse(BaseModel):
    """The documented answer has `token_type`, `access_token`, `scope` and `athlete`. The other
    two are read if they ever come (ADR-0040 amendment)."""

    model_config = ConfigDict(hide_input_in_errors=True)

    access_token: SecretStr = Field(min_length=1)
    scope: _Text
    athlete: _Athlete
    refresh_token: SecretStr | None = None
    # Capped at about 30 years, so no answer can overflow a date.
    expires_in: int | None = Field(default=None, ge=0, le=1_000_000_000)


class AuthlibIntervalsOAuthClient:
    """Wraps Authlib's Starlette client for Intervals.icu (ADR-0040), validating its answer at
    the boundary, so no raw token dict leaves this adapter."""

    def __init__(self, app: StarletteOAuth2AppLike) -> None:
        self._app = app

    async def authorize_redirect(self, request: Request, redirect_uri: str) -> RedirectResponse:
        return await self._app.authorize_redirect(request, redirect_uri)

    async def fetch_grant(self, request: Request) -> ExternalGrant:
        """Raises `OAuthError` for every way the exchange can fail: a refusal, a bad state, a
        network error, a 5xx or an unusable answer. Its text never holds the answer itself."""
        try:
            token = _TokenResponse.model_validate(await self._app.authorize_access_token(request))
        except OAuthError:
            raise
        except Exception as exc:
            raise OAuthError(error=type(exc).__name__) from exc
        return ExternalGrant(
            provider=ExternalProvider.INTERVALS_ICU,
            external_athlete_id=token.athlete.id,
            access_token=token.access_token,
            refresh_token=token.refresh_token,
            # Intervals.icu separates scopes with commas, OAuth 2.0 itself with spaces.
            scopes=tuple(re.findall(r"[^,\s]+", token.scope)),
            expires_in=None if token.expires_in is None else timedelta(seconds=token.expires_in),
        )
