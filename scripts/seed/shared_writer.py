"""Writes offline shared seed scenarios (`knowledge`, `catalogue`) (ADR-0013, #886).

Knowledge sources go through `SqlAlchemyKnowledgeSourcesRepository`. Only the ingested sample's
chunks (and its `ingested_at`, `chunk_count`, `embedding_model` summary columns) are written
directly with fixed fake vectors under `seed-fake-embedding-v1`, so hybrid search never returns
seeded text.
"""

from collections.abc import Callable
from uuid import UUID, uuid4

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.exercise_repository import SqlAlchemyExerciseRepository
from ai_trainer.adapters.knowledge_chunk_repository import search_vector
from ai_trainer.adapters.knowledge_repository import SqlAlchemyKnowledgeSourcesRepository
from ai_trainer.adapters.orm import ExerciseOrm, KnowledgeChunkOrm, KnowledgeSourceOrm
from ai_trainer.adapters.venue_directory_repository import SqlAlchemyVenueDirectoryRepository
from ai_trainer.application.exercise_catalogue import import_catalogue
from ai_trainer.application.ports.clock import ClockPort
from ai_trainer.domain.knowledge import (
    EvidenceTier,
    KnowledgeFileType,
    LicenseId,
    LicenseSource,
    NewKnowledgeSource,
    SourceLanguage,
    SourceStatus,
    SourceType,
)
from ai_trainer.domain.knowledge_document import (
    EMBEDDING_DIMENSIONS,
    SectionKind,
    SectionLocator,
)
from scripts.seed.catalogue_sample import SAMPLE_KEYS, OfflineCatalogueSampleSource
from scripts.seed.venues_sample import SAMPLE_VENUES

SEED_EMBEDDING_MODEL = "seed-fake-embedding-v1"
_FAKE_VECTOR = [0.01] * EMBEDDING_DIMENSIONS

_PROPOSED_HASH = "a" * 64
_REJECTED_HASH = "b" * 64
_INGESTED_HASH = "c" * 64

_SEED_SOURCES = (
    (
        _PROPOSED_HASH,
        "Seeded Proposal: Tendon Loading Notes",
        SourceStatus.PROPOSED,
        "seed/proposed-tendon-loading.md",
        "proposed-tendon-loading.md",
        SourceType.ARTICLE,
        EvidenceTier.ARTICLE_OR_TRANSCRIPT,
    ),
    (
        _REJECTED_HASH,
        "Seeded Rejected: Unverified Supplement Blog",
        SourceStatus.REJECTED,
        "seed/rejected-supplement-blog.md",
        "rejected-supplement-blog.md",
        SourceType.ARTICLE,
        EvidenceTier.ARTICLE_OR_TRANSCRIPT,
    ),
    (
        _INGESTED_HASH,
        "Seeded Ingested: Progressive Overload Primer",
        SourceStatus.INGESTED,
        "seed/ingested-progressive-overload.md",
        "ingested-progressive-overload.md",
        SourceType.RESEARCH_PAPER,
        EvidenceTier.PEER_REVIEWED,
    ),
)

_INGESTED_CHUNK_TEXT = (
    "Progressive overload gradually increases training stress through load, volume, or "
    "density while leaving recovery room between hard sessions."
)
_INGESTED_HEADINGS = ("Progressive Overload", "Key Principles")


async def write_knowledge(
    factory: Callable[[], AsyncSession],
    clock: ClockPort,
    *,
    acting_user_id: UUID,
) -> int:
    """Rebuilds the three deterministic seed knowledge sources, leaving all other rows alone."""
    sources = SqlAlchemyKnowledgeSourcesRepository(factory)
    now = clock.now()
    ingested_source_id: UUID | None = None
    ingested_title = ""

    for (
        content_hash,
        title,
        status,
        storage_key,
        file_name,
        source_type,
        evidence_tier,
    ) in _SEED_SOURCES:
        existing = await sources.get_by_hash(content_hash)
        if existing is not None:
            await sources.delete(existing.id)
        created = await sources.add(
            NewKnowledgeSource(
                id=uuid4(),
                title=title,
                author="Seed Fixture",
                source_type=source_type,
                evidence_tier=evidence_tier,
                language=SourceLanguage.EN,
                sports=("gym",),
                topics=("strength",),
                license_id=LicenseId.CC_BY,
                license_source=LicenseSource.ADMIN,
                license_note=None,
                source_url=None,
                content_hash=content_hash,
                file_type=KnowledgeFileType.MARKDOWN,
                file_name=file_name,
                size_bytes=len(_INGESTED_CHUNK_TEXT.encode("utf-8")),
                storage_key=storage_key,
                status=status,
                uploaded_by_user_id=acting_user_id,
                uploaded_at=now,
            )
        )
        if status is SourceStatus.INGESTED:
            ingested_source_id = created.id
            ingested_title = created.title

    assert ingested_source_id is not None
    # Single ADR-0013 exception: direct chunk write under SEED_EMBEDDING_MODEL because
    # SqlAlchemyKnowledgeIngestionRepository.finish() requires an `ingesting` claim.
    async with factory() as db:
        db.add(
            KnowledgeChunkOrm(
                id=uuid4(),
                source_id=ingested_source_id,
                ordinal=0,
                text=_INGESTED_CHUNK_TEXT,
                embedding=_FAKE_VECTOR,
                embedding_model=SEED_EMBEDDING_MODEL,
                sports=["gym"],
                topics=["strength"],
                language=SourceLanguage.EN.value,
                heading_path=list(_INGESTED_HEADINGS),
                section_kind=SectionKind.BODY.value,
                locator=SectionLocator(section=_INGESTED_HEADINGS[-1]).model_dump(),
                exercise_id=None,
                search_vector=search_vector(
                    language=SourceLanguage.EN,
                    title=ingested_title,
                    headings=_INGESTED_HEADINGS,
                    body=_INGESTED_CHUNK_TEXT,
                ),
                created_at=now,
            )
        )
        await db.execute(
            update(KnowledgeSourceOrm)
            .where(KnowledgeSourceOrm.id == ingested_source_id)
            .values(
                ingested_at=now,
                chunk_count=1,
                embedding_model=SEED_EMBEDDING_MODEL,
            )
        )
        await db.commit()

    return len(_SEED_SOURCES)


async def write_catalogue(factory: Callable[[], AsyncSession]) -> tuple[bool, int]:
    """Imports the offline catalogue sample unless non-sample shared exercises exist."""
    async with factory() as db:
        rows = (
            await db.execute(
                select(ExerciseOrm.source, ExerciseOrm.source_ref).where(
                    ExerciseOrm.owner_user_id.is_(None)
                )
            )
        ).all()
    if any((source, source_ref) not in SAMPLE_KEYS for source, source_ref in rows):
        return (False, 0)

    report = await import_catalogue(
        source=OfflineCatalogueSampleSource(),
        exercises=SqlAlchemyExerciseRepository(factory),
        knowledge=None,
    )
    return (True, report.total)


async def write_venues(factory: Callable[[], AsyncSession], clock: ClockPort) -> int:
    """Idempotently upserts the offline Polish climbing gym directory sample (ADR-0027)."""
    repository = SqlAlchemyVenueDirectoryRepository(factory)
    return await repository.upsert_many(SAMPLE_VENUES, fetched_at=clock.now())
