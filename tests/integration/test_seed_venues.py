"""Climbing seed scenario writes attributed public directory venues (ADR-0013, ADR-0027)."""

from collections.abc import Callable

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.orm import VenueOrm
from ai_trainer.domain.venue_directory import OSM_SOURCE
from scripts.seed import __main__ as cli
from tests.chat_support import FROZEN_NOW, FixedClock

type Factory = Callable[[], AsyncSession]

_EXPECTED_OSM_KEYS = {
    ("node", 1365362489),  # Eiger
    ("node", 4216846912),  # Murall Annopol
    ("node", 9718263054),  # Murall Krakowska
    ("node", 13923403985),  # Murall Górczewska
    ("node", 3992530690),  # AVATAR Centrala Ruchu
    ("node", 4222629925),  # Crux Boulder
    ("node", 4335081311),  # Elewator
    ("node", 1084218707),  # Climbing Spot
}


class _FakeEngine:
    async def dispose(self) -> None:
        pass


async def _run_seed(
    monkeypatch: pytest.MonkeyPatch,
    factory: Factory,
    argv: list[str],
) -> int:
    monkeypatch.setattr(cli, "local_checkout", lambda _settings, *, allow_main=True: True)
    monkeypatch.setattr(cli, "build_session_factory", lambda _: factory)
    monkeypatch.setattr(cli, "build_engine", lambda _: _FakeEngine())
    monkeypatch.setattr(cli, "UtcClock", FixedClock)
    return await cli.main(argv)


async def test_climbing_seed_writes_attributed_directory_venues_without_user_data(
    monkeypatch: pytest.MonkeyPatch,
    db_session_factory: Factory,
    capsys: pytest.CaptureFixture[str],
) -> None:
    first_code = await _run_seed(monkeypatch, db_session_factory, ["climbing"])
    assert first_code == 0
    assert "Seeded venues: 8 venues" in capsys.readouterr().out

    # Re-running is idempotent and preserves row IDs.
    async with db_session_factory() as db:
        first_rows = (
            await db.scalars(
                select(VenueOrm).where(
                    VenueOrm.osm_id.in_([osm_id for _, osm_id in _EXPECTED_OSM_KEYS])
                )
            )
        ).all()
    assert {(row.osm_type, row.osm_id) for row in first_rows} == _EXPECTED_OSM_KEYS
    first_ids = {(row.osm_type, row.osm_id): row.id for row in first_rows}

    second_code = await _run_seed(monkeypatch, db_session_factory, ["climbing"])
    assert second_code == 0

    async with db_session_factory() as db:
        rows = (
            await db.scalars(
                select(VenueOrm).where(
                    VenueOrm.osm_id.in_([osm_id for _, osm_id in _EXPECTED_OSM_KEYS])
                )
            )
        ).all()

    assert len(rows) == len(_EXPECTED_OSM_KEYS)
    assert not hasattr(VenueOrm, "user_id")
    by_key = {(row.osm_type, row.osm_id): row for row in rows}
    for key, row in by_key.items():
        assert row.id == first_ids[key]
        assert row.country == "PL"
        assert row.source == OSM_SOURCE
        assert row.source_url == f"https://www.openstreetmap.org/{key[0]}/{key[1]}"
        assert row.fetched_at == FROZEN_NOW

    eiger = by_key[("node", 1365362489)]
    assert eiger.name == "Eiger"
    assert eiger.city == "Wrocław"
    assert eiger.latitude == pytest.approx(51.1104422)
    assert eiger.longitude == pytest.approx(16.9922444)
    assert eiger.climbing_boulder is None
    assert eiger.climbing_sport is None
