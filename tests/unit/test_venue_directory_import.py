from collections.abc import Sequence
from datetime import UTC, datetime, timedelta, timezone
from io import StringIO
from uuid import uuid4

import pytest
from pydantic import ValidationError

from ai_trainer.application.venue_directory import import_venues, validate_country_code
from ai_trainer.cli_venues import import_venues_command
from ai_trainer.domain.venue_directory import (
    DirectoryVenue,
    DirectoryVenueEntry,
    VenueDirectoryError,
)


class _FakeClock:
    def __init__(self, now: datetime) -> None:
        self._now = now

    def now(self) -> datetime:
        return self._now


class _FakeSource:
    def __init__(
        self,
        entries: Sequence[DirectoryVenueEntry] = (),
        *,
        error: Exception | None = None,
    ) -> None:
        self._entries = entries
        self._error = error
        self.requested: list[str] = []

    async def fetch_country(self, country: str) -> Sequence[DirectoryVenueEntry]:
        self.requested.append(country)
        if self._error is not None:
            raise self._error
        return self._entries


class _FakeRepository:
    def __init__(self) -> None:
        self.calls: list[tuple[Sequence[DirectoryVenueEntry], datetime]] = []

    async def upsert_many(
        self, entries: Sequence[DirectoryVenueEntry], *, fetched_at: datetime
    ) -> int:
        self.calls.append((entries, fetched_at))
        return len(entries)


def _entry(
    *,
    osm_id: int = 1365362489,
    name: str = "Eiger",
    city: str | None = "Wrocław",
) -> DirectoryVenueEntry:
    return DirectoryVenueEntry(
        osm_type="node",
        osm_id=osm_id,
        name=name,
        city=city,
        country="PL",
        latitude=51.1104422,
        longitude=16.9922444,
        climbing_boulder=None,
        climbing_sport=None,
        source_url=f"https://www.openstreetmap.org/node/{osm_id}",
    )


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("pl", "PL"), ("  de ", "DE"), ("FR", "FR")],
    ids=["lower", "trimmed", "upper"],
)
def test_validate_country_code_normalizes(raw: str, expected: str) -> None:
    assert validate_country_code(raw) == expected


@pytest.mark.parametrize(
    "raw",
    ["", "   ", "POL", "P", "12", "P1"],
    ids=["empty", "spaces", "three_letter", "one_letter", "digits", "alnum"],
)
def test_validate_country_code_rejects_invalid(raw: str) -> None:
    with pytest.raises(VenueDirectoryError, match="country"):
        validate_country_code(raw)


async def test_import_venues_fetches_deduplicates_and_upserts_with_clock_time() -> None:
    fetched_at = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)
    first = _entry(osm_id=1365362489, name="Eiger Old")
    duplicate_updated = _entry(osm_id=1365362489, name="Eiger")
    other = _entry(osm_id=4216846912, name="Murall Annopol", city="Warszawa")

    source = _FakeSource([first, other, duplicate_updated])
    repository = _FakeRepository()
    clock = _FakeClock(fetched_at)

    summary = await import_venues(
        country=" pl ",
        source=source,
        repository=repository,
        clock=clock,
    )

    assert source.requested == ["PL"]
    assert summary.country == "PL"
    assert summary.fetched == 3
    assert summary.upserted == 2
    assert len(repository.calls) == 1
    stored_entries, stored_at = repository.calls[0]
    assert stored_at == fetched_at
    assert [entry.name for entry in stored_entries] == ["Eiger", "Murall Annopol"]


async def test_source_failure_leaves_repository_untouched() -> None:
    source = _FakeSource(error=VenueDirectoryError("overpass unavailable"))
    repository = _FakeRepository()
    clock = _FakeClock(datetime(2026, 12, 30, 12, 0, tzinfo=UTC))

    with pytest.raises(VenueDirectoryError, match="overpass unavailable"):
        await import_venues(country="PL", source=source, repository=repository, clock=clock)

    assert repository.calls == []


def test_directory_venue_model_requires_utc_aware_fetched_at() -> None:
    base = _entry().model_dump()
    with pytest.raises(ValidationError):
        DirectoryVenue(id=uuid4(), fetched_at=datetime(2026, 12, 30, 12, 0), **base)

    non_utc = datetime(2026, 12, 30, 13, 0, tzinfo=timezone(timedelta(hours=1)))
    venue = DirectoryVenue(id=uuid4(), fetched_at=non_utc, **base)
    assert venue.fetched_at.tzinfo is not None
    assert venue.fetched_at.utcoffset() == timedelta(0)


async def test_import_venues_cli_reports_ok_and_exits_zero() -> None:
    out = StringIO()
    source = _FakeSource([_entry()])
    repository = _FakeRepository()
    clock = _FakeClock(datetime(2026, 12, 30, 12, 0, tzinfo=UTC))

    code = await import_venues_command(
        country="pl",
        source=source,
        repository=repository,
        clock=clock,
        output=out,
    )

    assert code == 0
    assert out.getvalue() == "import-venues: result=ok country=PL fetched=1 upserted=1\n"


async def test_import_venues_cli_reports_failure_and_exits_nonzero() -> None:
    out = StringIO()
    source = _FakeSource(error=VenueDirectoryError("overpass HTTP 504"))
    repository = _FakeRepository()
    clock = _FakeClock(datetime(2026, 12, 30, 12, 0, tzinfo=UTC))

    code = await import_venues_command(
        country="PL",
        source=source,
        repository=repository,
        clock=clock,
        output=out,
    )

    assert code == 1
    assert out.getvalue() == "import-venues: result=failed reason=overpass HTTP 504\n"
    assert repository.calls == []


def test_integration_settings_validates_overpass_url_and_timeout() -> None:
    from pydantic import ValidationError

    from ai_trainer.settings_integrations import IntegrationSettings

    ok = IntegrationSettings(
        overpass_api_url="  https://overpass-api.de/api/interpreter  ",
        overpass_timeout_s=60.0,
    )
    assert ok.overpass_api_url == "https://overpass-api.de/api/interpreter"
    with pytest.raises(ValidationError, match="http\\(s\\) URL"):
        IntegrationSettings(overpass_api_url="ftp://example.com/api")
    with pytest.raises(ValidationError, match="credentials"):
        IntegrationSettings(overpass_api_url="https://user:pass@example.com/api")
    with pytest.raises(ValidationError):
        IntegrationSettings(overpass_timeout_s=0)
    with pytest.raises(ValidationError):
        IntegrationSettings(overpass_timeout_s=301)
