"""Offline shared seed scenarios (`knowledge`, `catalogue`) on PostgreSQL (ADR-0013, #886)."""

from collections.abc import Callable
from datetime import date
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.exercise_repository import SqlAlchemyExerciseRepository
from ai_trainer.adapters.knowledge_chunk_repository import SqlAlchemyKnowledgeIngestionRepository
from ai_trainer.adapters.knowledge_repository import SqlAlchemyKnowledgeSourcesRepository
from ai_trainer.adapters.knowledge_search_repository import SqlAlchemyKnowledgeSearch
from ai_trainer.adapters.orm import (
    ExerciseOrm,
    GymExerciseEntryOrm,
    KnowledgeChunkOrm,
    KnowledgeSourceOrm,
    TrainingSessionOrm,
    UserOrm,
)
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.application.exercise_catalogue import import_catalogue
from ai_trainer.domain.exercises import (
    CatalogueExercise,
    ExerciseCategory,
    ExerciseMeasure,
    ExerciseText,
    ImportedCatalogue,
)
from ai_trainer.domain.knowledge import SourceStatus, SourceType
from ai_trainer.domain.knowledge_document import EMBEDDING_DIMENSIONS
from ai_trainer.domain.knowledge_ingestion import IngestFailure
from ai_trainer.domain.knowledge_search import KnowledgeFilters
from ai_trainer.domain.object_storage import ObjectNotFoundError, ObjectStorageError
from ai_trainer.domain.users import NewUser, User, UserStatus
from ai_trainer.settings import Settings
from scripts.seed import __main__ as cli
from tests.chat_support import FROZEN_NOW, FixedClock
from tests.ingestion_support import (
    FrozenClock,
    ScriptedEmbeddings,
    ingestion,
    uploaded_source,
)
from tests.integration.test_admin_knowledge import _page
from tests.knowledge_support import MemoryStorage

type Factory = Callable[[], AsyncSession]

_DISALLOWED_SEED_STATES = frozenset(
    {SourceStatus.UPLOADED, SourceStatus.INGESTING, SourceStatus.DETECTING}
)


class _RaisingStorage(MemoryStorage):
    def __init__(self, error: Exception) -> None:
        super().__init__()
        self._error = error

    async def get(self, key: str) -> bytes:
        raise self._error


class _StaticCatalogueSource:
    def __init__(self, exercises: tuple[CatalogueExercise, ...]) -> None:
        self._exercises = exercises

    async def load(self) -> ImportedCatalogue:
        return ImportedCatalogue(exercises=self._exercises, skipped=0)


async def _create_user(factory: Factory, *, prefix: str = "other") -> User:
    return await SqlAlchemyUsersRepository(factory).create(
        NewUser(
            sub=f"{prefix}-{uuid4()}",
            email=f"{prefix}-{uuid4()}@example.com",
            name=None,
            locale="en",
            status=UserStatus.ACTIVE,
        )
    )


async def _run_seed(
    monkeypatch: pytest.MonkeyPatch,
    factory: Factory,
    argv: list[str],
    *,
    allow_main_result: bool = True,
) -> int:
    calls: list[bool] = []

    def _guard(_settings: object, *, allow_main: bool = True) -> bool:
        calls.append(allow_main)
        return True if allow_main else allow_main_result

    monkeypatch.setattr(cli, "local_checkout", _guard)
    monkeypatch.setattr(cli, "build_session_factory", lambda _: factory)
    monkeypatch.setattr(cli, "build_engine", lambda _: _FakeEngine())
    monkeypatch.setattr(cli, "UtcClock", FixedClock)
    return await cli.main(argv)


class _FakeEngine:
    async def dispose(self) -> None:
        pass


async def _run_knowledge_seed(factory: Factory, acting_user_id: UUID) -> int:
    from scripts.seed.shared_writer import write_knowledge

    return await write_knowledge(factory, FixedClock(), acting_user_id=acting_user_id)


async def _run_catalogue_seed(factory: Factory) -> tuple[bool, int]:
    from scripts.seed.shared_writer import write_catalogue

    return await write_catalogue(factory)


async def test_knowledge_seeds_three_states_and_reseeds_failed_proposal(
    monkeypatch: pytest.MonkeyPatch,
    db_session_factory: Factory,
) -> None:
    page = await _page(db_session_factory, "seed-shared-admin")
    sources = SqlAlchemyKnowledgeSourcesRepository(db_session_factory)
    queue = SqlAlchemyKnowledgeIngestionRepository(db_session_factory)
    unrelated = await sources.add(
        uploaded_source(
            admin_id=page.admin.id,
            marker="unrelated-non-seed",
            status=SourceStatus.REJECTED,
            uploaded_at=FROZEN_NOW,
        )
    )

    code = await _run_seed(monkeypatch, db_session_factory, ["knowledge"])
    assert code == 0

    all_rows = await sources.list_page(after=None, limit=100)
    seed_rows = [row for row in all_rows if row.id != unrelated.id]
    statuses = {row.status for row in seed_rows}
    assert {SourceStatus.PROPOSED, SourceStatus.REJECTED, SourceStatus.INGESTED} <= statuses
    assert _DISALLOWED_SEED_STATES.isdisjoint(statuses)

    html = page.client.get("/admin/knowledge").text
    for row in seed_rows:
        assert f'data-source-id="{row.id}"' in html
    assert "Proposed" in html
    assert "Rejected" in html
    assert "Ingested" in html

    proposed = next(row for row in seed_rows if row.status is SourceStatus.PROPOSED)
    changed = await sources.decide_proposals(
        [proposed.id], status=SourceStatus.UPLOADED, decided_by=page.admin.id
    )
    assert changed == [proposed.id]
    # Pick the approved source directly by running the worker (unrelated is older so run twice
    # at most if unrelated gets claimed first; we assert proposed ends failed with FILE_MISSING).
    worker = ingestion(
        repository=queue,
        storage=_RaisingStorage(ObjectNotFoundError("get")),
        embeddings=ScriptedEmbeddings(),
        clock=FrozenClock(FROZEN_NOW),
    )
    report = await worker.ingest_next()
    assert report is not None
    assert report.source_id == proposed.id
    assert report.result == "failed"
    assert report.reason is IngestFailure.FILE_MISSING
    failed = await sources.get(proposed.id)
    assert failed is not None
    assert failed.status is SourceStatus.FAILED

    code = await _run_seed(monkeypatch, db_session_factory, ["knowledge"])
    assert code == 0

    reseeded_all = await sources.list_page(after=None, limit=100)
    reseeded_rows = [row for row in reseeded_all if row.id != unrelated.id]
    assert {row.status for row in reseeded_rows} == {
        SourceStatus.PROPOSED,
        SourceStatus.REJECTED,
        SourceStatus.INGESTED,
    }
    reseeded = await sources.get_by_hash(proposed.content_hash)
    assert reseeded is not None
    assert reseeded.status is SourceStatus.PROPOSED
    assert reseeded.error is None
    still_there = await sources.get(unrelated.id)
    assert still_there is not None
    assert still_there.status is SourceStatus.REJECTED


@pytest.mark.parametrize(
    ("mode", "storage_error", "expected_reason"),
    [
        pytest.param(
            "proposed",
            ObjectNotFoundError("get"),
            IngestFailure.FILE_MISSING,
            id="file-missing",
        ),
        pytest.param(
            "proposed",
            ObjectStorageError("get", "unavailable"),
            IngestFailure.STORAGE_FAILED,
            id="storage-failed",
        ),
        pytest.param(
            "ingested",
            ObjectNotFoundError("get"),
            IngestFailure.FILE_MISSING,
            id="reingest-ingested",
        ),
    ],
)
async def test_approving_seeded_source_fails_before_embedding(
    db_session_factory: Factory,
    mode: str,
    storage_error: Exception,
    expected_reason: IngestFailure,
) -> None:
    admin = await _create_user(db_session_factory, prefix="admin")
    await _run_knowledge_seed(db_session_factory, admin.id)

    sources = SqlAlchemyKnowledgeSourcesRepository(db_session_factory)
    queue = SqlAlchemyKnowledgeIngestionRepository(db_session_factory)
    all_rows = await sources.list_page(after=None, limit=100)
    if mode == "proposed":
        target = next(r for r in all_rows if r.status is SourceStatus.PROPOSED)
        changed = await sources.decide_proposals(
            [target.id], status=SourceStatus.UPLOADED, decided_by=admin.id
        )
        assert changed == [target.id]
    else:
        target = next(r for r in all_rows if r.status is SourceStatus.INGESTED)
        requeued = await sources.queue_reingest(target.id, requested_by=admin.id)
        assert requeued is not None

    embeddings = ScriptedEmbeddings()
    worker = ingestion(
        repository=queue,
        storage=_RaisingStorage(storage_error),
        embeddings=embeddings,
        clock=FrozenClock(FROZEN_NOW),
    )
    report = await worker.ingest_next()
    assert report is not None
    assert report.source_id == target.id
    assert report.result == "failed"
    assert report.reason is expected_reason
    assert embeddings.calls == []


async def test_knowledge_search_excludes_seeded_chunks(db_session_factory: Factory) -> None:
    admin = await _create_user(db_session_factory, prefix="admin")
    await _run_knowledge_seed(db_session_factory, admin.id)

    async with db_session_factory() as db:
        chunk_rows = (await db.scalars(select(KnowledgeChunkOrm))).all()
    assert chunk_rows
    sample_text = chunk_rows[0].text
    query_word = next(word for word in sample_text.split() if len(word) > 4)

    search = SqlAlchemyKnowledgeSearch(db_session_factory)
    candidates = await search.candidates(
        vector=[0.01] * EMBEDDING_DIMENSIONS,
        query=query_word,
        filters=KnowledgeFilters(embedding_model=Settings().embedding_model),
        depth=20,
    )
    assert candidates.by_meaning == ()
    assert candidates.by_words == ()


async def test_catalogue_skips_when_real_catalogue_exists(
    monkeypatch: pytest.MonkeyPatch,
    db_session_factory: Factory,
    capsys: pytest.CaptureFixture[str],
) -> None:
    async with db_session_factory() as db:
        real_row = ExerciseOrm(
            id=uuid4(),
            sport_id="gym",
            owner_user_id=None,
            source="exercises-dataset",
            source_ref="9999",
            name="Real Catalogue Lift",
            equipment="barbell",
            body_part="back",
            target="lats",
            secondary_muscles=["biceps"],
            default_measure="load_reps",
            category="strength",
            attribution="Real dataset",
        )
        db.add(real_row)
        await db.commit()

    code = await _run_seed(monkeypatch, db_session_factory, ["catalogue"])
    assert code == 0
    assert "Skipped catalogue" in capsys.readouterr().out

    async with db_session_factory() as db:
        shared_refs = set(
            await db.scalars(
                select(ExerciseOrm.source_ref).where(ExerciseOrm.owner_user_id.is_(None))
            )
        )
        catalogue_sources = await db.scalar(
            select(func.count())
            .select_from(KnowledgeSourceOrm)
            .where(KnowledgeSourceOrm.source_type == SourceType.CATALOGUE.value)
        )
    assert shared_refs == {"9999"}
    assert catalogue_sources == 0


async def test_catalogue_write_queues_nothing_for_embedding(
    monkeypatch: pytest.MonkeyPatch,
    db_session_factory: Factory,
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = await _run_seed(monkeypatch, db_session_factory, ["catalogue"])
    assert code == 0
    assert "Seeded catalogue: 6 exercises" in capsys.readouterr().out

    async with db_session_factory() as db:
        exercise_count = await db.scalar(
            select(func.count()).select_from(ExerciseOrm).where(ExerciseOrm.owner_user_id.is_(None))
        )
        source_count = await db.scalar(select(func.count()).select_from(KnowledgeSourceOrm))
    assert exercise_count == 6
    assert source_count == 0


async def test_real_import_updates_sample_without_duplicates(db_session_factory: Factory) -> None:
    from scripts.seed import catalogue_sample

    written, count = await _run_catalogue_seed(db_session_factory)
    assert (written, count) == (True, 6)

    updated_exercises = tuple(
        CatalogueExercise(
            source=source,
            source_ref=source_ref,
            sport_id="gym",
            name=f"Updated {source_ref}",
            equipment="barbell",
            body_part="chest",
            target="pectorals",
            secondary_muscles=("triceps",),
            default_measure=ExerciseMeasure.LOAD_REPS,
            category=ExerciseCategory.STRENGTH,
            attribution="Updated real dataset",
            texts=(
                ExerciseText(
                    lang="en",
                    instructions=f"Updated instructions for {source_ref}.",
                    steps=("Step one.",),
                ),
            ),
        )
        for source, source_ref in sorted(catalogue_sample.SAMPLE_KEYS)
    )
    report = await import_catalogue(
        source=_StaticCatalogueSource(updated_exercises),
        exercises=SqlAlchemyExerciseRepository(db_session_factory),
        knowledge=None,
    )
    assert report.total == 6

    async with db_session_factory() as db:
        rows = (
            await db.scalars(select(ExerciseOrm).where(ExerciseOrm.owner_user_id.is_(None)))
        ).all()
    assert len(rows) == 6
    assert {r.attribution for r in rows} == {"Updated real dataset"}
    assert all(r.name.startswith("Updated ") for r in rows)


async def test_catalogue_reseeds_after_exercise_logged(db_session_factory: Factory) -> None:
    written, _ = await _run_catalogue_seed(db_session_factory)
    assert written is True

    other = await _create_user(db_session_factory, prefix="athlete")
    async with db_session_factory() as db:
        sample_ex = await db.scalar(
            select(ExerciseOrm).where(ExerciseOrm.owner_user_id.is_(None)).limit(1)
        )
        assert sample_ex is not None
        session_row = TrainingSessionOrm(
            id=uuid4(),
            user_id=other.id,
            sport_id="gym",
            occurred_on=date(2026, 12, 1),
            timezone="Europe/Warsaw",
            started_at=FROZEN_NOW,
            payload={},
            payload_version=1,
            created_at=FROZEN_NOW,
            updated_at=FROZEN_NOW,
        )
        db.add(session_row)
        await db.flush()
        entry_row = GymExerciseEntryOrm(
            id=uuid4(),
            user_id=other.id,
            session_id=session_row.id,
            position=1,
            exercise_id=sample_ex.id,
            name_as_typed=sample_ex.name,
            measure="load_reps",
        )
        entry_id = entry_row.id
        original_exercise_id = sample_ex.id
        db.add(entry_row)
        await db.commit()

    reseeded, count = await _run_catalogue_seed(db_session_factory)
    assert (reseeded, count) == (True, 6)

    async with db_session_factory() as db:
        still_linked = await db.get(GymExerciseEntryOrm, entry_id)
    assert still_linked is not None
    assert still_linked.exercise_id == original_exercise_id


async def test_main_checkout_refuses_shared_scenarios_writing_nothing(
    monkeypatch: pytest.MonkeyPatch,
    db_session_factory: Factory,
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = await _run_seed(
        monkeypatch,
        db_session_factory,
        ["knowledge", "catalogue"],
        allow_main_result=False,
    )
    assert code == 1
    captured = capsys.readouterr()
    assert "main checkout" in captured.err.lower()

    async with db_session_factory() as db:
        users = await db.scalar(select(func.count()).select_from(UserOrm))
        sources = await db.scalar(select(func.count()).select_from(KnowledgeSourceOrm))
        exercises = await db.scalar(select(func.count()).select_from(ExerciseOrm))
    assert (users, sources, exercises) == (0, 0, 0)
