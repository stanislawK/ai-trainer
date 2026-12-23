"""The ingestion worker's traces (#826, ADR-0030 and ADR-0036 as amended): one per claimed source,
ids, counts and outcomes only, and never a reason for a source to fail or wait. The tracer setup
is the real one from `build_ingest_spans`; only the exporter's transport is replaced."""

import asyncio
import threading
from collections.abc import Awaitable, Callable, Iterator, Sequence
from contextlib import contextmanager
from uuid import UUID, uuid4

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import ProxyTracerProvider, StatusCode
from pydantic import PostgresDsn, SecretStr

from ai_trainer import main as main_module
from ai_trainer.application.ports.ingest_spans import IngestSpansPort
from ai_trainer.domain.catalogue_knowledge import CatalogueText, catalogue_content_hash
from ai_trainer.domain.embeddings import RateLimited
from ai_trainer.domain.knowledge import (
    EvidenceTier,
    KnowledgeSource,
    LicenseId,
    LicenseSource,
    SourceLanguage,
    SourceStatus,
    SourceType,
)
from ai_trainer.main import build_ingest_spans
from ai_trainer.settings import Settings
from tests.ingestion_support import (
    AT,
    FrozenClock,
    MemoryCatalogueChunks,
    MemoryQueue,
    ScriptedEmbeddings,
    guide_markdown,
    ingestion,
    uploaded_source,
)
from tests.knowledge_support import MemoryStorage

_MARKER = "zz-private-marker"
_ALLOWED = {"source_id", "chunks", "texts", "attempts", "outcome", "reason"}


def _settings(*, otel_enabled: bool) -> Settings:
    return Settings(
        _env_file=None,
        database_url=PostgresDsn("postgresql+psycopg://a:b@localhost:5432/none"),
        openrouter_api_key=SecretStr("sk-or-v1-test"),
        eval_judge_model="test/judge-model",
        otel_enabled=otel_enabled,
        otel_exporter_otlp_endpoint="http://127.0.0.1:1",
    )


def _stored(*markers: str, data: bytes | None = None) -> tuple[MemoryQueue, MemoryStorage]:
    storage = MemoryStorage()
    sources = []
    for marker in markers:
        new = uploaded_source(admin_id=uuid4(), marker=marker)
        assert new.storage_key is not None
        storage.objects[new.storage_key] = guide_markdown(marker) if data is None else data
        sources.append(KnowledgeSource(**new.model_dump()))
    return MemoryQueue(*sources), storage


@contextmanager
def _traced() -> Iterator[tuple[IngestSpansPort, InMemorySpanExporter]]:
    """The worker's real tracer setup. Read the exporter once `close` has flushed it."""
    exporter = InMemorySpanExporter()
    spans = build_ingest_spans(_settings(otel_enabled=True), span_exporter=exporter)
    try:
        yield spans, exporter
    finally:
        spans.close()


def _error_spans(exported: Sequence[ReadableSpan]) -> set[str]:
    return {span.name for span in exported if span.status.status_code is StatusCode.ERROR}


def _named(exported: Sequence[ReadableSpan], name: str) -> list[dict[str, object]]:
    """The attributes of each exported span of that name, in the order they ended."""
    return [dict(span.attributes or {}) for span in exported if span.name == name]


async def test_ingest_worker_traces_one_trace_per_source() -> None:
    """AC1: three chunks in batches of two."""
    queue, storage = _stored("one-trace")
    (source_id,) = queue.sources

    with _traced() as (spans, exporter):
        await ingestion(
            repository=queue,
            storage=storage,
            embeddings=ScriptedEmbeddings(),
            clock=FrozenClock(),
            spans=spans,
        ).drain()

    exported = exporter.get_finished_spans()
    assert [span.name for span in exported] == [
        "ingest.parse",
        "ingest.embed_batch",
        "ingest.embed_batch",
        "ingest.write",
        "ingest.source",
    ]
    root = exported[-1]
    assert root.parent is None
    assert root.context is not None
    for child in exported[:-1]:
        assert child.parent is not None
        assert child.context is not None
        assert child.parent.span_id == root.context.span_id
        assert child.context.trace_id == root.context.trace_id
    assert _named(exported, "ingest.source") == [
        {"source_id": str(source_id), "outcome": "ingested", "chunks": 3}
    ]
    assert _named(exported, "ingest.parse") == [{"chunks": 3, "outcome": "ok"}]
    assert _named(exported, "ingest.embed_batch") == [
        {"texts": 2, "attempts": 1, "outcome": "ok"},
        {"texts": 1, "attempts": 1, "outcome": "ok"},
    ]
    assert _named(exported, "ingest.write") == [{"chunks": 3, "outcome": "ok"}]
    assert _error_spans(exported) == set()


async def test_ingest_worker_traces_nothing_when_telemetry_is_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC2: no OTLP exporter is built, so none can be called. Switched on, the same call does
    build one, which shows the check can fail."""

    def _must_not_be_built(_settings: Settings) -> SpanExporter:
        raise AssertionError("an OTLP exporter was built")

    monkeypatch.setattr(main_module, "_build_otlp_span_exporter", _must_not_be_built)
    queue, storage = _stored("off")

    spans = build_ingest_spans(_settings(otel_enabled=False))
    reports = await ingestion(
        repository=queue,
        storage=storage,
        embeddings=ScriptedEmbeddings(),
        clock=FrozenClock(),
        spans=spans,
    ).drain()
    spans.close()

    assert [report.result for report in reports] == ["ingested"]
    with pytest.raises(AssertionError, match="an OTLP exporter was built"):
        build_ingest_spans(_settings(otel_enabled=True))


async def _broken() -> None:
    raise RuntimeError(f"could not embed {_MARKER}")


@pytest.mark.parametrize(
    ("during", "result"), [(None, "ingested"), (_broken, "failed")], ids=["ingested", "error"]
)
async def test_ingest_worker_traces_carry_no_content(
    during: Callable[[], Awaitable[None]] | None, result: str
) -> None:
    """AC3: the marker is in the file's text, its title, its name, and the error's message."""
    queue, storage = _stored(_MARKER)
    (source,) = queue.sources.values()
    assert _MARKER in source.title
    assert _MARKER in (source.file_name or "")
    assert any(_MARKER.encode() in data for data in storage.objects.values())

    with _traced() as (spans, exporter):
        reports = await ingestion(
            repository=queue,
            storage=storage,
            embeddings=ScriptedEmbeddings(during=during),
            clock=FrozenClock(),
            spans=spans,
        ).drain()

    assert [report.result for report in reports] == [result]
    exported = exporter.get_finished_spans()
    assert {"ingest.source", "ingest.parse", "ingest.embed_batch"} <= {s.name for s in exported}
    for span in exported:
        # Name, attributes, events, status and resource.
        assert _MARKER not in span.to_json()
        assert set(span.attributes or {}) <= _ALLOWED
        assert span.events == ()
        assert span.status.description is None


class _BlockedExporter(SpanExporter):
    """Stands in for an Alloy that accepts a connection and never answers."""

    def __init__(self) -> None:
        self.entered = threading.Event()
        self.unblock = threading.Event()

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        self.entered.set()
        self.unblock.wait(timeout=30)
        return SpanExportResult.FAILURE

    def shutdown(self) -> None:
        pass


async def test_ingest_worker_traces_never_wait_for_a_blocked_exporter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC5: the first source's spans are stuck in the exporter while the second is ingested."""
    monkeypatch.setenv("OTEL_BSP_SCHEDULE_DELAY", "10")
    queue, storage = _stored("stuck-1", "stuck-2")
    first, second = queue.sources
    exporter = _BlockedExporter()
    spans = build_ingest_spans(_settings(otel_enabled=True), span_exporter=exporter)
    service = ingestion(
        repository=queue,
        storage=storage,
        embeddings=ScriptedEmbeddings(),
        clock=FrozenClock(),
        spans=spans,
    )
    try:
        await service.ingest_next()
        assert await asyncio.to_thread(exporter.entered.wait, 10)

        report = await asyncio.wait_for(service.ingest_next(), timeout=10)

        assert not exporter.unblock.is_set()
        assert report is not None
        assert (report.source_id, report.result) == (second, "ingested")
        assert queue.sources[first].status is SourceStatus.INGESTED
        assert queue.sources[second].status is SourceStatus.INGESTED
    finally:
        exporter.unblock.set()
        spans.close()


async def test_ingest_worker_traces_a_rate_limited_batch_with_its_attempts_and_reason() -> None:
    queue, storage = _stored("limited")

    with _traced() as (spans, exporter):
        await ingestion(
            repository=queue,
            storage=storage,
            embeddings=ScriptedEmbeddings(*[RateLimited()] * 3),
            clock=FrozenClock(),
            max_attempts=3,
            spans=spans,
        ).drain()

    exported = exporter.get_finished_spans()
    assert _named(exported, "ingest.embed_batch") == [
        {"texts": 2, "attempts": 3, "outcome": "failed", "reason": "rate_limited"}
    ]
    (root,) = _named(exported, "ingest.source")
    assert (root["outcome"], root["reason"]) == ("failed", "rate_limited")
    assert "chunks" not in root
    assert _named(exported, "ingest.write") == []
    assert _error_spans(exported) == {"ingest.embed_batch", "ingest.source"}


async def test_ingest_worker_traces_a_file_that_gives_no_chunks() -> None:
    queue, storage = _stored("empty", data=b"# Only a title\n")

    with _traced() as (spans, exporter):
        await ingestion(
            repository=queue,
            storage=storage,
            embeddings=ScriptedEmbeddings(),
            clock=FrozenClock(),
            spans=spans,
        ).drain()

    exported = exporter.get_finished_spans()
    assert [span.name for span in exported] == ["ingest.parse", "ingest.source"]
    assert _named(exported, "ingest.parse") == [{"outcome": "failed", "reason": "no_text"}]


async def test_ingest_worker_traces_a_source_deleted_before_its_write_as_gone() -> None:
    queue, storage = _stored("gone")
    (source_id,) = queue.sources

    async def _delete() -> None:
        queue.sources.pop(source_id, None)

    with _traced() as (spans, exporter):
        await ingestion(
            repository=queue,
            storage=storage,
            embeddings=ScriptedEmbeddings(during=_delete),
            clock=FrozenClock(),
            spans=spans,
        ).drain()

    exported = exporter.get_finished_spans()
    assert _named(exported, "ingest.write") == [{"chunks": 3, "outcome": "gone"}]
    assert _named(exported, "ingest.source") == [{"source_id": str(source_id), "outcome": "gone"}]
    assert _error_spans(exported) == set()


async def test_ingest_worker_traces_a_cancelled_source_as_stopped_and_releases_it() -> None:
    queue, storage = _stored("stopped")
    (source_id,) = queue.sources
    embedding = asyncio.Event()

    async def _hang() -> None:
        embedding.set()
        await asyncio.Event().wait()

    with _traced() as (spans, exporter):
        worker = asyncio.create_task(
            ingestion(
                repository=queue,
                storage=storage,
                embeddings=ScriptedEmbeddings(during=_hang),
                clock=FrozenClock(),
                spans=spans,
            ).ingest_next()
        )
        await embedding.wait()
        worker.cancel()
        with pytest.raises(asyncio.CancelledError):
            await worker

    exported = exporter.get_finished_spans()
    assert queue.released == [source_id]
    assert _named(exported, "ingest.embed_batch") == [
        {"texts": 2, "attempts": 1, "outcome": "stopped"}
    ]
    assert _named(exported, "ingest.source") == [
        {"source_id": str(source_id), "outcome": "stopped"}
    ]
    assert _error_spans(exported) == set()


async def test_ingest_worker_traces_a_queue_error_as_error_and_raises_it() -> None:
    queue, storage = _stored("blip")
    queue.finish_errors = [RuntimeError("connection lost")]

    with _traced() as (spans, exporter), pytest.raises(RuntimeError, match="connection lost"):
        await ingestion(
            repository=queue,
            storage=storage,
            embeddings=ScriptedEmbeddings(),
            clock=FrozenClock(),
            spans=spans,
        ).ingest_next()

    exported = exporter.get_finished_spans()
    assert _named(exported, "ingest.write") == [{"chunks": 3, "outcome": "error"}]
    (root,) = _named(exported, "ingest.source")
    assert root["outcome"] == "error"
    assert _error_spans(exported) == {"ingest.write", "ingest.source"}


async def test_ingest_worker_traces_no_span_for_an_empty_poll() -> None:
    with _traced() as (spans, exporter):
        report = await ingestion(
            repository=MemoryQueue(),
            storage=MemoryStorage(),
            embeddings=ScriptedEmbeddings(),
            clock=FrozenClock(),
            spans=spans,
        ).ingest_next()

    assert report is None
    assert exporter.get_finished_spans() == ()


async def test_ingest_worker_traces_a_catalogue_source_with_its_batches_and_writes() -> None:
    """No file, so no `ingest.parse`; each batch is written as it is embedded, then finished."""
    source = KnowledgeSource(
        id=uuid4(),
        title="Exercise catalogue",
        author=None,
        source_type=SourceType.CATALOGUE,
        evidence_tier=EvidenceTier.CATALOGUE,
        language=SourceLanguage.EN,
        sports=("gym",),
        topics=(),
        license_note="MIT licence",
        source_url=None,
        license_id=LicenseId.OTHER,
        license_source=LicenseSource.ADMIN,
        content_hash=catalogue_content_hash(SourceLanguage.EN),
        file_type=None,
        file_name=None,
        size_bytes=None,
        storage_key=None,
        uploaded_by_user_id=uuid4(),
        uploaded_at=AT,
    )
    texts = [
        (SourceLanguage.EN, CatalogueText(UUID(int=n), f"Exercise {n}", "Lift, then lower."))
        for n in range(1, 4)
    ]

    with _traced() as (spans, exporter):
        await ingestion(
            repository=MemoryQueue(source),
            storage=MemoryStorage(),
            embeddings=ScriptedEmbeddings(),
            clock=FrozenClock(),
            catalogue=MemoryCatalogueChunks(*texts),
            spans=spans,
        ).drain()

    exported = exporter.get_finished_spans()
    assert [span.name for span in exported] == [
        "ingest.embed_batch",
        "ingest.write",
        "ingest.embed_batch",
        "ingest.write",
        "ingest.write",
        "ingest.source",
    ]
    assert _named(exported, "ingest.write") == [
        {"chunks": 2, "outcome": "ok"},
        {"chunks": 1, "outcome": "ok"},
        {"chunks": 3, "outcome": "ok"},
    ]
    assert _named(exported, "ingest.source") == [
        {"source_id": str(source.id), "outcome": "ingested", "chunks": 3}
    ]


def test_ingest_worker_traces_leave_the_global_provider_alone() -> None:
    """A global provider would let an instrumentor trace every idle poll's query."""
    with _traced():
        assert isinstance(trace.get_tracer_provider(), ProxyTracerProvider)
