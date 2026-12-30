"""`ai-trainer import-venues` — bulk climbing gym directory import (ADR-0027)."""

import argparse
import asyncio
from collections.abc import Awaitable, Callable
from typing import TextIO

import httpx2
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.clock import UtcClock
from ai_trainer.adapters.overpass_venues import OverpassVenueDirectorySource
from ai_trainer.adapters.venue_directory_repository import SqlAlchemyVenueDirectoryRepository
from ai_trainer.application.ports.clock import ClockPort
from ai_trainer.application.ports.venue_directory import (
    VenueDirectoryRepositoryPort,
    VenueDirectorySource,
)
from ai_trainer.application.venue_directory import import_venues
from ai_trainer.domain.venue_directory import VenueDirectoryError
from ai_trainer.settings import Settings

IMPORT_VENUES = "import-venues"


def add_parser(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    parser = commands.add_parser(
        IMPORT_VENUES,
        help="Import climbing gyms for one ISO-2 country from OpenStreetMap Overpass API.",
    )
    parser.add_argument(
        "--country",
        required=True,
        help="ISO 3166-1 alpha-2 country code (for example PL).",
    )


async def run_import_venues(
    settings: Settings,
    session_factory: Callable[[], AsyncSession],
    *,
    country: str,
    output: TextIO,
    transport: httpx2.AsyncBaseTransport | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> int:
    return await import_venues_command(
        country=country,
        source=OverpassVenueDirectorySource(
            api_url=settings.overpass_api_url,
            timeout_s=settings.overpass_timeout_s,
            transport=transport,
            sleep=sleep,
        ),
        repository=SqlAlchemyVenueDirectoryRepository(session_factory),
        clock=UtcClock(),
        output=output,
    )


async def import_venues_command(
    *,
    country: str,
    source: VenueDirectorySource,
    repository: VenueDirectoryRepositoryPort,
    clock: ClockPort,
    output: TextIO,
) -> int:
    try:
        summary = await import_venues(
            country=country,
            source=source,
            repository=repository,
            clock=clock,
        )
    except VenueDirectoryError as exc:
        reason = " ".join(str(exc).split())
        output.write(f"{IMPORT_VENUES}: result=failed reason={reason}\n")
        return 1
    output.write(
        f"{IMPORT_VENUES}: result=ok country={summary.country} "
        f"fetched={summary.fetched} upserted={summary.upserted}\n"
    )
    return 0
