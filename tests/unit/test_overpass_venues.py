from collections.abc import Sequence

import httpx2
import pytest

from ai_trainer.adapters.overpass_venues import (
    OverpassVenueDirectorySource,
    parse_overpass_elements,
)
from ai_trainer.domain.venue_directory import OSM_SOURCE, VenueDirectoryError

_EIGER_ELEMENT: dict[str, object] = {
    "type": "node",
    "id": 1365362489,
    "lat": 51.1104422,
    "lon": 16.9922444,
    "tags": {
        "addr:city": "Wrocław",
        "addr:housenumber": "10",
        "addr:postcode": "53-609",
        "addr:street": "Fabryczna",
        "contact:phone": "+48 71 35 650 35",
        "contact:website": "http://www.eiger.pl/",
        "leisure": "sports_centre",
        "name": "Eiger",
        "opening_hours": "Mo-Fr 08:00-22:00; Sa,Su 10:00-22:00",
        "sport": "climbing",
    },
}


def _sample_payload() -> dict[str, object]:
    return {
        "elements": [
            _EIGER_ELEMENT,
            {
                "type": "way",
                "id": 707603532,
                "center": {"lat": 53.4285, "lon": 14.5528},
                "tags": {
                    "leisure": "sports_centre",
                    "name": "  Big Wall  ",
                    "sport": "climbing",
                    "climbing:boulder": "yes",
                    "climbing:sport": "no",
                },
            },
            {
                "type": "relation",
                "id": 99001,
                "center": {"lat": 52.2297, "lon": 21.0122},
                "tags": {
                    "leisure": "sports_hall",
                    "name": "Example Hall",
                    "addr:city": "Warszawa",
                    "sport": "bouldering;climbing",
                    "climbing:boulder": "maybe",
                    "climbing:sport": "yes",
                },
            },
            {
                "type": "node",
                "id": 1,
                "lat": 51.0,
                "lon": 17.0,
                "tags": {"name": "Outdoor Wall", "indoor": "no", "sport": "climbing"},
            },
            {
                "type": "node",
                "id": 2,
                "lat": 51.0,
                "lon": 17.0,
                "tags": {"name": "   ", "sport": "climbing"},
            },
            {
                "type": "way",
                "id": 3,
                "tags": {"name": "No Coords", "sport": "climbing"},
            },
            {
                "type": "area",
                "id": 4,
                "lat": 51.0,
                "lon": 17.0,
                "tags": {"name": "Wrong Type", "sport": "climbing"},
            },
            {
                "type": "node",
                "id": 0,
                "lat": 51.0,
                "lon": 17.0,
                "tags": {"name": "Zero ID", "sport": "climbing"},
            },
            {
                "type": "node",
                "id": 5,
                "lat": 51.0,
                "lon": 17.0,
                "tags": "not-a-dict",
            },
            "not-an-object",
        ]
    }


def test_parse_overpass_elements_maps_osm_fields_and_nullable_tags() -> None:
    entries = parse_overpass_elements(_sample_payload(), country="PL")

    assert len(entries) == 3

    eiger, big_wall, hall = entries
    assert eiger.osm_type == "node"
    assert eiger.osm_id == 1365362489
    assert eiger.name == "Eiger"
    assert eiger.city == "Wrocław"
    assert eiger.country == "PL"
    assert eiger.latitude == pytest.approx(51.1104422)
    assert eiger.longitude == pytest.approx(16.9922444)
    assert eiger.climbing_boulder is None
    assert eiger.climbing_sport is None
    assert eiger.source == OSM_SOURCE
    assert eiger.source_url == "https://www.openstreetmap.org/node/1365362489"

    assert big_wall.osm_type == "way"
    assert big_wall.osm_id == 707603532
    assert big_wall.name == "Big Wall"
    assert big_wall.city is None
    assert big_wall.latitude == pytest.approx(53.4285)
    assert big_wall.longitude == pytest.approx(14.5528)
    assert big_wall.climbing_boulder is True
    assert big_wall.climbing_sport is False
    assert big_wall.source_url == "https://www.openstreetmap.org/way/707603532"

    assert hall.osm_type == "relation"
    assert hall.osm_id == 99001
    assert hall.city == "Warszawa"
    assert hall.climbing_boulder is None
    assert hall.climbing_sport is True
    assert hall.source_url == "https://www.openstreetmap.org/relation/99001"


def test_parse_overpass_elements_rejects_missing_elements_list() -> None:
    with pytest.raises(VenueDirectoryError, match="elements"):
        parse_overpass_elements({"remark": "runtime error"}, country="PL")


def test_parse_overpass_elements_skips_bad_coordinates_and_overlong_name() -> None:
    payload: dict[str, object] = {
        "elements": [
            {
                "type": "node",
                "id": 10,
                "lat": 95.0,
                "lon": 17.0,
                "tags": {"name": "Bad Lat"},
            },
            {
                "type": "node",
                "id": 11,
                "lat": "bad",
                "lon": 17.0,
                "tags": {"name": "String Lat"},
            },
            {
                "type": "node",
                "id": 12,
                "lat": True,
                "lon": 17.0,
                "tags": {"name": "Bool Lat"},
            },
            {
                "type": "node",
                "id": 13,
                "lat": 51.0,
                "lon": 17.0,
                "tags": {"name": "A" * 201},
            },
        ]
    }
    assert parse_overpass_elements(payload, country="PL") == ()


async def test_overpass_request_sends_only_country_query_with_no_user_data() -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json={"elements": [_EIGER_ELEMENT]})

    source = OverpassVenueDirectorySource(
        api_url="https://overpass-api.de/api/interpreter",
        timeout_s=30.0,
        transport=httpx2.MockTransport(handler),
    )

    entries = await source.fetch_country("pl")

    assert len(entries) == 1
    assert entries[0].osm_id == 1365362489
    assert len(seen) == 1
    req = seen[0]
    assert req.method == "POST"
    assert str(req.url) == "https://overpass-api.de/api/interpreter"
    assert "ai-trainer" in req.headers["user-agent"]
    from urllib.parse import parse_qs

    body = req.content.decode("utf-8")
    parsed_form = parse_qs(body)
    assert set(parsed_form) == {"data"}
    assert len(parsed_form["data"]) == 1
    assert parsed_form["data"][0] == (
        "[out:json][timeout:90];\n"
        'area["ISO3166-1"="PL"]["admin_level"="2"]->.pl;\n'
        "(\n"
        r'  nwr["leisure"~"^(sports_centre|sports_hall)$"]'
        r'["sport"~"(^|;)\\s*(climbing|bouldering)\\s*(;|$)"]'
        r'["indoor"!="no"]["name"](area.pl);' + "\n"
        ");\n"
        "out center tags;\n"
    )
    assert "user_id" not in body.lower()
    assert "email" not in body.lower()


def test_parse_overpass_elements_rejects_remark_runtime_error() -> None:
    with pytest.raises(VenueDirectoryError, match="Query timed out"):
        parse_overpass_elements(
            {"elements": [], "remark": "runtime error: Query timed out"},
            country="PL",
        )


def test_parse_overpass_elements_excludes_indoor_no_case_insensitively() -> None:
    payload = {
        "elements": [
            {
                "type": "way",
                "id": 999999,
                "center": {"lat": 51.1, "lon": 17.0},
                "tags": {
                    "name": "Outdoor Wall",
                    "leisure": "sports_centre",
                    "sport": "climbing",
                    "indoor": "No",
                },
            }
        ]
    }
    assert parse_overpass_elements(payload, country="PL") == ()


@pytest.mark.parametrize("retry_status", [429, 504], ids=["rate_limited", "gateway_timeout"])
async def test_overpass_retries_on_429_and_504_then_succeeds(retry_status: int) -> None:
    statuses: list[int] = [retry_status, 200]
    calls = 0

    def handler(_request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        status = statuses[calls]
        calls += 1
        if status != 200:
            return httpx2.Response(status, text="busy")
        return httpx2.Response(200, json={"elements": [_EIGER_ELEMENT]})

    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    source = OverpassVenueDirectorySource(
        api_url="https://overpass-api.de/api/interpreter",
        timeout_s=30.0,
        transport=httpx2.MockTransport(handler),
        max_attempts=3,
        backoff_s=0.1,
        sleep=fake_sleep,
    )

    entries: Sequence[object] = await source.fetch_country("PL")

    assert len(entries) == 1
    assert calls == 2
    assert len(sleeps) == 1


async def test_overpass_raises_on_exhausted_retries() -> None:
    calls = 0

    def handler(_request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        return httpx2.Response(429, text="rate limited")

    async def no_sleep(_delay: float) -> None:
        return None

    source = OverpassVenueDirectorySource(
        api_url="https://overpass-api.de/api/interpreter",
        timeout_s=30.0,
        transport=httpx2.MockTransport(handler),
        max_attempts=2,
        backoff_s=0.01,
        sleep=no_sleep,
    )

    with pytest.raises(VenueDirectoryError, match="429"):
        await source.fetch_country("PL")
    assert calls == 2


async def test_overpass_raises_on_non_retryable_http_status() -> None:
    def handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(500, text="server error")

    source = OverpassVenueDirectorySource(
        api_url="https://overpass-api.de/api/interpreter",
        timeout_s=30.0,
        transport=httpx2.MockTransport(handler),
    )

    with pytest.raises(VenueDirectoryError, match="500"):
        await source.fetch_country("PL")


async def test_overpass_raises_on_transport_error() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("boom", request=request)

    source = OverpassVenueDirectorySource(
        api_url="https://overpass-api.de/api/interpreter",
        timeout_s=30.0,
        transport=httpx2.MockTransport(handler),
    )

    with pytest.raises(VenueDirectoryError, match="boom"):
        await source.fetch_country("PL")


async def test_overpass_raises_on_invalid_json() -> None:
    def handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, text="<html>not json</html>")

    source = OverpassVenueDirectorySource(
        api_url="https://overpass-api.de/api/interpreter",
        timeout_s=30.0,
        transport=httpx2.MockTransport(handler),
    )

    with pytest.raises(VenueDirectoryError, match="JSON"):
        await source.fetch_country("PL")


async def test_overpass_raises_on_non_object_json() -> None:
    def handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json=["unexpected"])

    source = OverpassVenueDirectorySource(
        api_url="https://overpass-api.de/api/interpreter",
        timeout_s=30.0,
        transport=httpx2.MockTransport(handler),
    )

    with pytest.raises(VenueDirectoryError, match="unexpected JSON"):
        await source.fetch_country("PL")
