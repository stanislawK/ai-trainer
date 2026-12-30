"""Overpass API adapter for bulk climbing gym directory imports (ADR-0027)."""

import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping

import httpx2
from pydantic import ValidationError

from ai_trainer.application.venue_directory import validate_country_code
from ai_trainer.domain.venue_directory import (
    OSM_SOURCE,
    DirectoryVenueEntry,
    OsmElementType,
    VenueDirectoryError,
)

USER_AGENT = "ai-trainer/1.0 (climbing gym directory import; non-commercial)"
_RETRYABLE_STATUSES = frozenset({429, 504})
_OSM_TYPES: dict[str, OsmElementType] = {
    "node": "node",
    "way": "way",
    "relation": "relation",
}
_BOOL_TAGS: dict[str, bool] = {"yes": True, "no": False}


def build_overpass_query(country: str) -> str:
    """Build the token-safe V6 Overpass QL query for named indoor climbing gyms in a country."""
    code = validate_country_code(country)
    return (
        "[out:json][timeout:90];\n"
        f'area["ISO3166-1"="{code}"]["admin_level"="2"]->.pl;\n'
        "(\n"
        r'  nwr["leisure"~"^(sports_centre|sports_hall)$"]'
        r'["sport"~"(^|;)\\s*(climbing|bouldering)\\s*(;|$)"]'
        r'["indoor"!="no"]["name"](area.pl);' + "\n"
        ");\n"
        "out center tags;\n"
    )


def _as_float(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _extract_coords(element: Mapping[str, object]) -> tuple[float, float] | None:
    lat = _as_float(element.get("lat"))
    lon = _as_float(element.get("lon"))
    if lat is not None and lon is not None:
        return lat, lon
    center = element.get("center")
    if isinstance(center, Mapping):
        c_lat = _as_float(center.get("lat"))
        c_lon = _as_float(center.get("lon"))
        if c_lat is not None and c_lon is not None:
            return c_lat, c_lon
    return None


def _optional_text(tags: Mapping[str, object], key: str) -> str | None:
    raw = tags.get(key)
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    return cleaned or None


def _optional_bool(tags: Mapping[str, object], key: str) -> bool | None:
    raw = _optional_text(tags, key)
    if raw is None:
        return None
    return _BOOL_TAGS.get(raw.lower())


def _parse_element(raw: object, country: str) -> DirectoryVenueEntry | None:
    if not isinstance(raw, Mapping):
        return None
    osm_type = _OSM_TYPES.get(str(raw.get("type", "")))
    osm_id = raw.get("id")
    tags = raw.get("tags")
    if osm_type is None or isinstance(osm_id, bool) or not isinstance(osm_id, int) or osm_id <= 0:
        return None
    if not isinstance(tags, Mapping):
        return None
    if (_optional_text(tags, "indoor") or "").lower() == "no":
        return None
    name = _optional_text(tags, "name")
    coords = _extract_coords(raw)
    if name is None or coords is None:
        return None
    lat, lon = coords
    try:
        return DirectoryVenueEntry(
            osm_type=osm_type,
            osm_id=osm_id,
            name=name,
            city=_optional_text(tags, "addr:city"),
            country=country,
            latitude=lat,
            longitude=lon,
            climbing_boulder=_optional_bool(tags, "climbing:boulder"),
            climbing_sport=_optional_bool(tags, "climbing:sport"),
            source=OSM_SOURCE,
            source_url=f"https://www.openstreetmap.org/{osm_type}/{osm_id}",
        )
    except ValidationError:
        return None


def parse_overpass_elements(
    payload: Mapping[str, object], *, country: str
) -> tuple[DirectoryVenueEntry, ...]:
    """Parse an Overpass JSON response into validated `DirectoryVenueEntry` values."""
    code = validate_country_code(country)
    elements = payload.get("elements")
    if not isinstance(elements, list):
        raise VenueDirectoryError("Overpass response missing 'elements' list")
    remark = payload.get("remark")
    if isinstance(remark, str) and remark.strip():
        raise VenueDirectoryError(f"Overpass runtime error: {remark.strip()}")
    entries = [entry for raw in elements if (entry := _parse_element(raw, code)) is not None]
    return tuple(entries)


class OverpassVenueDirectorySource:
    """Implements `VenueDirectorySource` using the public Overpass API."""

    def __init__(
        self,
        *,
        api_url: str,
        timeout_s: float,
        transport: httpx2.AsyncBaseTransport | None = None,
        max_attempts: int = 3,
        backoff_s: float = 2.0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._api_url = api_url
        self._timeout_s = timeout_s
        self._transport = transport
        self._max_attempts = max_attempts
        self._backoff_s = backoff_s
        self._sleep = sleep

    async def fetch_country(self, country: str) -> tuple[DirectoryVenueEntry, ...]:
        code = validate_country_code(country)
        query = build_overpass_query(code)
        response = await self._post_with_retry(query)
        try:
            payload: object = json.loads(response.content)
        except ValueError as exc:
            raise VenueDirectoryError(f"Overpass returned invalid JSON: {exc}") from exc
        if not isinstance(payload, Mapping):
            raise VenueDirectoryError("Overpass returned unexpected JSON payload")
        return parse_overpass_elements(payload, country=code)

    async def _post_with_retry(self, query: str) -> httpx2.Response:
        async with httpx2.AsyncClient(transport=self._transport, timeout=self._timeout_s) as client:
            for attempt in range(self._max_attempts):
                try:
                    response = await client.post(
                        self._api_url,
                        data={"data": query},
                        headers={"User-Agent": USER_AGENT},
                    )
                except httpx2.HTTPError as exc:
                    raise VenueDirectoryError(f"Overpass request failed: {exc}") from exc
                if response.status_code in _RETRYABLE_STATUSES and attempt + 1 < self._max_attempts:
                    await self._sleep(self._backoff_s * (2**attempt))
                    continue
                if response.status_code != httpx2.codes.OK:
                    raise VenueDirectoryError(f"Overpass returned HTTP {response.status_code}")
                return response
        raise VenueDirectoryError(
            "Overpass request exhausted retries"
        )  # pragma: no cover -- unreachable after final attempt
