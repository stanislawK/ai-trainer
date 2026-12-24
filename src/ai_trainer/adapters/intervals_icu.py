"""Intervals.icu's API with an athlete's own token (ADR-0040, #855): their recent activities, and
taking the grant back on disconnect. The field names come from its OpenAPI spec
(https://intervals.icu/api/v1/docs, read 2026-12-24), which gives no units: `moving_time` is read
as seconds and `distance` as metres until a real answer confirms it. No error raised here carries
the token or the answer."""

import asyncio
import re
from collections.abc import Mapping
from datetime import date, datetime

import httpx2
from pydantic import (
    BaseModel,
    ConfigDict,
    FiniteFloat,
    JsonValue,
    SecretStr,
    TypeAdapter,
    ValidationError,
)

from ai_trainer.application.ports.cycling_platform import (
    CompletedRides,
    PlatformReconnectError,
    PlatformUnavailableError,
)
from ai_trainer.domain.external_connections import ExternalProvider
from ai_trainer.domain.sports.cycling.imports import PlatformRide

_API = "https://intervals.icu/api/v1"
# `0` is the athlete the token belongs to.
_ACTIVITIES_URL = f"{_API}/athlete/0/activities"
_REVOKE_URL = f"{_API}/disconnect-app"
_TIMEOUT_SECONDS = 10.0
# Two weeks of activities are far below this; past it the request fails rather than fill memory.
_MAX_BODY_BYTES = 10 * 1024 * 1024
# Any other type is another sport. A Strava stub has none.
_CYCLING_TYPES = frozenset(
    {
        "Ride",
        "VirtualRide",
        "GravelRide",
        "MountainBikeRide",
        "TrackRide",
        "Cyclocross",
        "EBikeRide",
        "EMountainBikeRide",
        "Handcycle",
        "Velomobile",
    }
)
_RECONNECT_STATUSES = (401, 403)
# Seconds or an HTTP date; anything else isn't passed on.
_RETRY_AFTER = re.compile(r"[A-Za-z0-9 ,:]{1,40}")
_ACTIVITIES = TypeAdapter(list[JsonValue])


class _Activity(BaseModel):
    model_config = ConfigDict(coerce_numbers_to_str=True, hide_input_in_errors=True)

    id: str
    start_date_local: datetime
    start_date: datetime | None = None
    moving_time: FiniteFloat | None = None
    distance: FiniteFloat | None = None
    icu_average_watts: FiniteFloat | None = None
    icu_weighted_avg_watts: FiniteFloat | None = None
    average_heartrate: FiniteFloat | None = None
    icu_training_load: FiniteFloat | None = None


class IntervalsIcuAdapter:
    """Implements `CyclingPlatformPort`."""

    def __init__(self, http_client: httpx2.AsyncClient) -> None:
        self._client = http_client

    async def completed_rides(self, token: SecretStr, oldest: date) -> CompletedRides:
        body = await self._send("GET", _ACTIVITIES_URL, token, {"oldest": oldest.isoformat()})
        try:
            activities = _ACTIVITIES.validate_json(body)
        except ValidationError:
            raise PlatformUnavailableError("malformed answer") from None
        rides = [ride for item in activities if (ride := _ride(item)) is not None]
        return CompletedRides(rides=rides, skipped=len(activities) - len(rides))

    async def revoke(self, token: SecretStr) -> None:
        await self._send("DELETE", _REVOKE_URL, token)

    async def _send(
        self, method: str, url: str, token: SecretStr, params: Mapping[str, str] | None = None
    ) -> bytes:
        # As bytes, so an odd token is a refused request and never an encoding error quoting it.
        headers = {b"Authorization": b"Bearer " + token.get_secret_value().encode()}
        try:
            async with (
                asyncio.timeout(_TIMEOUT_SECONDS),
                self._client.stream(
                    method, url, params=params, headers=headers, timeout=_TIMEOUT_SECONDS
                ) as response,
            ):
                _check(response)
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body += chunk
                    if len(body) > _MAX_BODY_BYTES:
                        raise PlatformUnavailableError("oversized answer")
                return bytes(body)
        except TimeoutError, httpx2.TimeoutException:
            raise PlatformUnavailableError("timeout") from None
        except httpx2.HTTPError as exc:
            raise PlatformUnavailableError(type(exc).__name__) from None


def _check(response: httpx2.Response) -> None:
    if response.status_code in _RECONNECT_STATUSES:
        raise PlatformReconnectError(f"status {response.status_code}")
    if not response.is_success:
        retry_after = response.headers.get("retry-after", "")
        raise PlatformUnavailableError(
            f"status {response.status_code}",
            retry_after=retry_after if _RETRY_AFTER.fullmatch(retry_after) else None,
        )


def _ride(item: JsonValue) -> PlatformRide | None:
    """None for another sport, a Strava stub or a record that doesn't read, so one odd activity
    never stops the sync."""
    if not isinstance(item, dict) or str(item.get("type")) not in _CYCLING_TYPES:
        return None
    try:
        activity = _Activity.model_validate(item)
        started_at = activity.start_date
        return PlatformRide(
            provider=ExternalProvider.INTERVALS_ICU.value,
            external_id=activity.id,
            occurred_on=activity.start_date_local.date(),
            # Without an offset it isn't a moment.
            started_at=started_at if started_at is not None and started_at.tzinfo else None,
            moving_time_s=activity.moving_time,
            distance_m=activity.distance,
            avg_watts=activity.icu_average_watts,
            weighted_watts=activity.icu_weighted_avg_watts,
            avg_hr=activity.average_heartrate,
            training_load=activity.icu_training_load,
        )
    except ValidationError:
        return None
