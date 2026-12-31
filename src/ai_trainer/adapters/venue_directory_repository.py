from collections.abc import Callable, Sequence
from datetime import datetime
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.orm import VenueOrm
from ai_trainer.domain.venue_directory import DirectoryVenue, DirectoryVenueEntry

_UPSERT_COLUMNS = (
    "name",
    "city",
    "country",
    "latitude",
    "longitude",
    "climbing_boulder",
    "climbing_sport",
    "source",
    "source_url",
    "fetched_at",
)


class SqlAlchemyVenueDirectoryRepository:
    """Implements `VenueDirectoryRepositoryPort` and `VenueDirectoryLookupPort` (ADR-0027)."""

    def __init__(self, session_factory: Callable[[], AsyncSession]) -> None:
        self._session_factory = session_factory

    async def upsert_many(
        self, entries: Sequence[DirectoryVenueEntry], *, fetched_at: datetime
    ) -> int:
        if not entries:
            return 0
        values = [
            {
                "id": uuid4(),
                "osm_type": entry.osm_type,
                "osm_id": entry.osm_id,
                "name": entry.name,
                "city": entry.city,
                "country": entry.country,
                "latitude": entry.latitude,
                "longitude": entry.longitude,
                "climbing_boulder": entry.climbing_boulder,
                "climbing_sport": entry.climbing_sport,
                "source": entry.source,
                "source_url": entry.source_url,
                "fetched_at": fetched_at,
            }
            for entry in entries
        ]
        statement = insert(VenueOrm).values(values)
        upsert = statement.on_conflict_do_update(
            constraint="venues_osm_type_osm_id_key",
            set_={column: statement.excluded[column] for column in _UPSERT_COLUMNS},
        )
        async with self._session_factory() as session:
            await session.execute(upsert)
            await session.commit()
        return len(values)

    async def list_all(self) -> Sequence[DirectoryVenue]:
        columns = [getattr(VenueOrm, field) for field in DirectoryVenue.model_fields]
        async with self._session_factory() as session:
            rows = await session.execute(
                select(*columns).order_by(func.lower(VenueOrm.name), VenueOrm.city, VenueOrm.id)
            )
            return [DirectoryVenue.model_validate(dict(row)) for row in rows.mappings()]
