from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from io import StringIO

import httpx2
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer import cli
from ai_trainer.adapters.orm import VenueOrm
from ai_trainer.adapters.venue_directory_repository import SqlAlchemyVenueDirectoryRepository
from ai_trainer.application.venue_directory import import_venues
from ai_trainer.domain.venue_directory import (
    OSM_SOURCE,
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

    async def fetch_country(self, country: str) -> Sequence[DirectoryVenueEntry]:
        _ = country
        if self._error is not None:
            raise self._error
        return self._entries


def _eiger(
    *,
    name: str = "Eiger",
    city: str | None = "Wrocław",
    boulder: bool | None = None,
    sport: bool | None = None,
) -> DirectoryVenueEntry:
    return DirectoryVenueEntry(
        osm_type="node",
        osm_id=1365362489,
        name=name,
        city=city,
        country="PL",
        latitude=51.1104422,
        longitude=16.9922444,
        climbing_boulder=boulder,
        climbing_sport=sport,
        source_url="https://www.openstreetmap.org/node/1365362489",
    )


async def test_import_venues_stores_osm_identity_location_flags_url_and_clock_time(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    fetched_at = datetime(2026, 12, 30, 14, 30, tzinfo=UTC)
    repo = SqlAlchemyVenueDirectoryRepository(db_session_factory)
    source = _FakeSource(
        [
            _eiger(),
            DirectoryVenueEntry(
                osm_type="way",
                osm_id=707603532,
                name="Big Wall",
                city=None,
                country="PL",
                latitude=53.4285,
                longitude=14.5528,
                climbing_boulder=True,
                climbing_sport=False,
                source_url="https://www.openstreetmap.org/way/707603532",
            ),
        ]
    )

    summary = await import_venues(
        country="PL",
        source=source,
        repository=repo,
        clock=_FakeClock(fetched_at),
    )

    assert summary.fetched == 2
    assert summary.upserted == 2

    async with db_session_factory() as session:
        rows = (
            await session.scalars(
                select(VenueOrm).where(VenueOrm.osm_id.in_([1365362489, 707603532]))
            )
        ).all()
    by_id = {(row.osm_type, row.osm_id): row for row in rows}
    eiger = by_id[("node", 1365362489)]
    assert eiger.name == "Eiger"
    assert eiger.city == "Wrocław"
    assert eiger.country == "PL"
    assert eiger.latitude == pytest.approx(51.1104422)
    assert eiger.longitude == pytest.approx(16.9922444)
    assert eiger.climbing_boulder is None
    assert eiger.climbing_sport is None
    assert eiger.source == OSM_SOURCE
    assert eiger.source_url == "https://www.openstreetmap.org/node/1365362489"
    assert eiger.fetched_at == fetched_at

    big_wall = by_id[("way", 707603532)]
    assert big_wall.city is None
    assert big_wall.climbing_boulder is True
    assert big_wall.climbing_sport is False
    assert big_wall.fetched_at == fetched_at


async def test_repeating_import_updates_existing_rows_without_duplicates(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    first_at = datetime(2026, 12, 30, 10, 0, tzinfo=UTC)
    second_at = datetime(2026, 12, 31, 10, 0, tzinfo=UTC)
    repo = SqlAlchemyVenueDirectoryRepository(db_session_factory)

    await import_venues(
        country="PL",
        source=_FakeSource([_eiger(name="Eiger", city="Wrocław", boulder=None, sport=None)]),
        repository=repo,
        clock=_FakeClock(first_at),
    )
    async with db_session_factory() as session:
        original = await session.scalar(
            select(VenueOrm).where(VenueOrm.osm_type == "node", VenueOrm.osm_id == 1365362489)
        )
    assert original is not None
    original_id = original.id

    summary = await import_venues(
        country="PL",
        source=_FakeSource(
            [_eiger(name="Eiger Climbing Gym", city="Wroclaw", boulder=True, sport=True)]
        ),
        repository=repo,
        clock=_FakeClock(second_at),
    )

    assert summary.fetched == 1
    assert summary.upserted == 1

    async with db_session_factory() as session:
        rows = (
            await session.scalars(
                select(VenueOrm).where(VenueOrm.osm_type == "node", VenueOrm.osm_id == 1365362489)
            )
        ).all()
    assert len(rows) == 1
    updated = rows[0]
    assert updated.id == original_id
    assert updated.name == "Eiger Climbing Gym"
    assert updated.city == "Wroclaw"
    assert updated.climbing_boulder is True
    assert updated.climbing_sport is True
    assert updated.fetched_at == second_at


async def test_source_failure_preserves_existing_rows(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    initial_at = datetime(2026, 12, 30, 10, 0, tzinfo=UTC)
    later_at = datetime(2026, 12, 31, 10, 0, tzinfo=UTC)
    repo = SqlAlchemyVenueDirectoryRepository(db_session_factory)

    await import_venues(
        country="PL",
        source=_FakeSource([_eiger()]),
        repository=repo,
        clock=_FakeClock(initial_at),
    )

    with pytest.raises(VenueDirectoryError, match="timeout"):
        await import_venues(
            country="PL",
            source=_FakeSource(error=VenueDirectoryError("timeout")),
            repository=repo,
            clock=_FakeClock(later_at),
        )

    async with db_session_factory() as session:
        rows = (
            await session.scalars(
                select(VenueOrm).where(VenueOrm.osm_type == "node", VenueOrm.osm_id == 1365362489)
            )
        ).all()
    assert len(rows) == 1
    assert rows[0].name == "Eiger"
    assert rows[0].fetched_at == initial_at


async def test_upsert_many_empty_sequence_returns_zero(
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    repo = SqlAlchemyVenueDirectoryRepository(db_session_factory)
    assert await repo.upsert_many([], fetched_at=datetime(2026, 12, 30, 10, 0, tzinfo=UTC)) == 0


class _FakeCliEngine:
    async def dispose(self) -> None:
        pass


async def test_import_venues_cli_imports_country_via_overpass_transport(
    monkeypatch: pytest.MonkeyPatch,
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    monkeypatch.setattr(cli, "build_engine", lambda _: _FakeCliEngine())
    monkeypatch.setattr(cli, "build_session_factory", lambda _: db_session_factory)

    def handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            json={
                "elements": [
                    {
                        "type": "node",
                        "id": 1365362489,
                        "lat": 51.1104422,
                        "lon": 16.9922444,
                        "tags": {
                            "name": "Eiger",
                            "addr:city": "Wrocław",
                            "leisure": "sports_centre",
                            "sport": "climbing",
                        },
                    }
                ]
            },
        )

    out = StringIO()
    code = await cli.run(
        ["import-venues", "--country", "PL"],
        output=out,
        overpass_transport=httpx2.MockTransport(handler),
    )

    assert code == 0
    assert out.getvalue() == "import-venues: result=ok country=PL fetched=1 upserted=1\n"

    async with db_session_factory() as session:
        row = await session.scalar(
            select(VenueOrm).where(VenueOrm.osm_type == "node", VenueOrm.osm_id == 1365362489)
        )
    assert row is not None
    assert row.name == "Eiger"
    assert row.source == OSM_SOURCE


async def test_import_venues_cli_reports_failure_and_exits_nonzero(
    monkeypatch: pytest.MonkeyPatch,
    db_session_factory: Callable[[], AsyncSession],
) -> None:
    initial_at = datetime(2026, 12, 30, 10, 0, tzinfo=UTC)
    repo = SqlAlchemyVenueDirectoryRepository(db_session_factory)
    await import_venues(
        country="PL",
        source=_FakeSource([_eiger()]),
        repository=repo,
        clock=_FakeClock(initial_at),
    )

    monkeypatch.setattr(cli, "build_engine", lambda _: _FakeCliEngine())
    monkeypatch.setattr(cli, "build_session_factory", lambda _: db_session_factory)

    def handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(500, text="overpass down")

    out = StringIO()
    code = await cli.run(
        ["import-venues", "--country", "PL"],
        output=out,
        overpass_transport=httpx2.MockTransport(handler),
    )

    assert code == 1
    assert out.getvalue().startswith("import-venues: result=failed reason=")

    async with db_session_factory() as session:
        rows = (
            await session.scalars(
                select(VenueOrm).where(VenueOrm.osm_type == "node", VenueOrm.osm_id == 1365362489)
            )
        ).all()
    assert len(rows) == 1
    assert rows[0].fetched_at == initial_at
