"""`ai-trainer ingest-worker --once` wired end to end (ADR-0036, #423): real PostgreSQL, an S3
server on 127.0.0.1 and OpenRouter faked at the HTTP transport. The command opens its own engine
and commits, so the source is a real row, dated 2002 so it is claimed before any dev data but after
`test_knowledge_ingestion`'s 2001 sources, and removed after."""

import asyncio
import hashlib
import io
import json
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import httpx2
import pytest
from opentelemetry.sdk.trace.export import SpanExporter
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from sqlalchemy import text

from ai_trainer import cli, cli_knowledge
from ai_trainer import main as main_module
from ai_trainer.adapters.db import build_engine, build_session_factory
from ai_trainer.adapters.knowledge_repository import SqlAlchemyKnowledgeSourcesRepository
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.domain.users import NewUser, UserStatus
from ai_trainer.settings import Settings
from tests.ingestion_support import guide_markdown, pmc_source, spread_vector, uploaded_source
from tests.object_storage_support import (
    ACCESS_KEY_ID,
    BUCKET,
    SECRET_ACCESS_KEY,
    S3State,
    s3_server,
)
from tests.pmc_support import FakeBucket, article

_ARTICLE = Path(__file__).parent.parent / "fixtures" / "pmc" / "PMC13692514.1.xml"


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Iterator[S3State]:
    with s3_server() as state:
        monkeypatch.setenv("OBJECT_STORAGE_ENDPOINT", state.endpoint)
        monkeypatch.setenv("OBJECT_STORAGE_ACCESS_KEY_ID", ACCESS_KEY_ID)
        monkeypatch.setenv("OBJECT_STORAGE_SECRET_ACCESS_KEY", SECRET_ACCESS_KEY)
        monkeypatch.setenv("OBJECT_STORAGE_UPLOADS_BUCKET", BUCKET)
        monkeypatch.setenv("OBJECT_STORAGE_TIMEOUT_SECONDS", "5")
        monkeypatch.setenv("KNOWLEDGE_CHUNK_MAX_WORDS", "40")
        monkeypatch.setenv("KNOWLEDGE_CHUNK_MIN_WORDS", "5")
        yield state


@pytest.fixture
async def source_id(server: S3State) -> AsyncIterator[UUID]:
    engine = build_engine(str(Settings().database_url))
    factory = build_session_factory(engine)
    admin = await SqlAlchemyUsersRepository(factory).create(
        NewUser(
            sub="zz-cli-ingest-admin",
            email="zz-cli-ingest-admin@example.com",
            name="Admin",
            locale="en",
            status=UserStatus.ACTIVE,
        )
    )
    new = uploaded_source(
        admin_id=admin.id, marker="zz-cli", uploaded_at=datetime(2002, 1, 1, tzinfo=UTC)
    )
    assert new.storage_key is not None
    server.objects[new.storage_key] = guide_markdown("zz-cli")
    await SqlAlchemyKnowledgeSourcesRepository(factory).add(new)
    try:
        yield new.id
    finally:
        async with engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM knowledge_sources WHERE id = :id"), {"id": new.id}
            )
            await connection.execute(text("DELETE FROM users WHERE id = :id"), {"id": admin.id})
        await engine.dispose()


def _openrouter(seen: list[dict[str, object]]) -> httpx2.MockTransport:
    def handler(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        seen.append(body)
        inputs = body["input"]
        return httpx2.Response(
            200,
            json={
                "object": "list",
                "model": body["model"],
                "data": [
                    {"object": "embedding", "index": i, "embedding": list(spread_vector(text))}
                    for i, text in enumerate(inputs)
                ],
                "usage": {"prompt_tokens": 40, "total_tokens": 40, "cost": 0.0000004},
            },
        )

    return httpx2.MockTransport(handler)


async def test_once_ingests_the_uploaded_source_and_accounts_each_call(source_id: UUID) -> None:
    seen: list[dict[str, object]] = []
    output = io.StringIO()

    code = await cli.run(
        [cli_knowledge.INGEST_WORKER, "--once"],
        output=output,
        embedding_transport=_openrouter(seen),
    )

    assert code == 0
    lines = output.getvalue().splitlines()
    assert f"ingest-worker: source={source_id} result=ingested chunks=3" in lines
    assert lines[-1].startswith("ingest-worker: result=ok sources=")
    assert seen[0]["provider"] == {"only": ["deepinfra"]}
    engine = build_engine(str(Settings().database_url))
    try:
        async with engine.connect() as connection:
            chunks = await connection.scalar(
                text("SELECT count(*) FROM knowledge_chunks WHERE source_id = :id"),
                {"id": source_id},
            )
            calls = await connection.scalar(
                text(
                    "SELECT count(*) FROM llm_calls c JOIN knowledge_sources s"
                    " ON s.uploaded_by_user_id = c.user_id"
                    " WHERE s.id = :id AND c.template_id = 'knowledge_embedding'"
                ),
                {"id": source_id},
            )
    finally:
        await engine.dispose()
    assert chunks == 3
    # Batches of 32 by default: three chunks are one call, one row.
    assert calls == 1


async def test_once_exports_one_trace_for_the_source(
    source_id: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#826 AC1 through the command: the spans are flushed before it returns."""
    monkeypatch.setenv("OTEL_ENABLED", "true")
    monkeypatch.setenv("OTEL_SERVICE_NAME", "ai-trainer-ingest")
    exporter = InMemorySpanExporter()

    code = await cli.run(
        [cli_knowledge.INGEST_WORKER, "--once"],
        output=io.StringIO(),
        embedding_transport=_openrouter([]),
        span_exporter=exporter,
    )

    assert code == 0
    spans = exporter.get_finished_spans()
    roots = [s for s in spans if (s.attributes or {}).get("source_id") == str(source_id)]
    assert [root.name for root in roots] == ["ingest.source"]
    assert roots[0].resource.attributes["service.name"] == "ai-trainer-ingest"
    assert roots[0].context is not None
    trace_id = roots[0].context.trace_id
    assert [s.name for s in spans if s.context and s.context.trace_id == trace_id] == [
        "ingest.parse",
        "ingest.embed_batch",
        "ingest.write",
        "ingest.source",
    ]


@pytest.mark.parametrize(("enabled", "built"), [("false", 0), ("true", 1)], ids=["off", "on"])
async def test_once_builds_an_otlp_exporter_only_when_telemetry_is_on(
    source_id: UUID, monkeypatch: pytest.MonkeyPatch, enabled: str, built: int
) -> None:
    """#826 AC2 through the command: off, no exporter exists to be called."""
    exporters: list[InMemorySpanExporter] = []

    def _build(_settings: Settings) -> SpanExporter:
        exporters.append(InMemorySpanExporter())
        return exporters[-1]

    monkeypatch.setattr(main_module, "_build_otlp_span_exporter", _build)
    monkeypatch.setenv("OTEL_ENABLED", enabled)
    output = io.StringIO()

    code = await cli.run(
        [cli_knowledge.INGEST_WORKER, "--once"],
        output=output,
        embedding_transport=_openrouter([]),
    )

    assert code == 0
    assert f"ingest-worker: source={source_id} result=ingested chunks=3" in output.getvalue()
    assert len(exporters) == built


async def test_a_closed_otlp_port_does_not_fail_the_ingest(
    source_id: UUID, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """#826 AC5: the real OTLP exporter tries, fails and logs it; the source is ingested."""
    monkeypatch.setenv("OTEL_ENABLED", "true")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:1")
    output = io.StringIO()

    code = await cli.run(
        [cli_knowledge.INGEST_WORKER, "--once"],
        output=output,
        embedding_transport=_openrouter([]),
    )

    assert code == 0
    assert f"ingest-worker: source={source_id} result=ingested chunks=3" in output.getvalue()
    assert any(record.name.startswith("opentelemetry.exporter.otlp") for record in caplog.records)


async def test_without_storage_settings_it_refuses_to_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for key in (
        "OBJECT_STORAGE_ENDPOINT",
        "OBJECT_STORAGE_ACCESS_KEY_ID",
        "OBJECT_STORAGE_SECRET_ACCESS_KEY",
        "OBJECT_STORAGE_UPLOADS_BUCKET",
    ):
        monkeypatch.setenv(key, "")
    output = io.StringIO()

    code = await cli.run([cli_knowledge.INGEST_WORKER, "--once"], output=output)

    assert code == 1
    assert output.getvalue() == "ingest-worker: result=failed reason=not_configured\n"


@pytest.fixture
async def pmc_source_id(server: S3State) -> AsyncIterator[tuple[UUID, str]]:
    """An approved PMC article as #461 leaves it: `uploaded`, no file, the placeholder hash."""
    engine = build_engine(str(Settings().database_url))
    factory = build_session_factory(engine)
    admin = await SqlAlchemyUsersRepository(factory).create(
        NewUser(
            sub="zz-cli-pmc-admin",
            email="zz-cli-pmc-admin@example.com",
            name="Admin",
            locale="en",
            status=UserStatus.ACTIVE,
        )
    )
    pmcid = f"PMC{uuid4().int % 10**12}"
    new = pmc_source(admin_id=admin.id, pmcid=pmcid).model_copy(
        update={"uploaded_at": datetime(2002, 1, 2, tzinfo=UTC)}
    )
    await SqlAlchemyKnowledgeSourcesRepository(factory).add(new)
    try:
        yield new.id, pmcid
    finally:
        async with engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM knowledge_sources WHERE id = :id"), {"id": new.id}
            )
            await connection.execute(text("DELETE FROM users WHERE id = :id"), {"id": admin.id})
        await engine.dispose()


async def test_once_fetches_an_approved_pmc_articles_jats_and_ingests_it(
    server: S3State, pmc_source_id: tuple[UUID, str]
) -> None:
    source_id, pmcid = pmc_source_id
    xml = _ARTICLE.read_bytes() + f"<!-- {pmcid} -->".encode()
    bucket = FakeBucket()
    bucket.put_with_xml(article(pmcid), xml)
    output = io.StringIO()

    code = await cli.run(
        [cli_knowledge.INGEST_WORKER, "--once"],
        output=output,
        embedding_transport=_openrouter([]),
        pmc_transport=bucket.transport(),
    )

    assert code == 0
    lines = output.getvalue().splitlines()
    assert any(
        line.startswith(f"ingest-worker: source={source_id} result=ingested") for line in lines
    )
    # Fetched from the bucket by PMC ID alone (invariant 7), into `uploads`.
    assert [str(r.url) for r in bucket.requests][-1].endswith(f"/{pmcid}.1/{pmcid}.1.xml")
    assert server.objects[f"sources/{source_id}"] == xml
    engine = build_engine(str(Settings().database_url))
    try:
        async with engine.connect() as connection:
            row = (
                await connection.execute(
                    text(
                        "SELECT status, storage_key, content_hash, file_name FROM knowledge_sources"
                        " WHERE id = :id"
                    ),
                    {"id": source_id},
                )
            ).one()
    finally:
        await engine.dispose()
    assert tuple(row) == (
        "ingested",
        f"sources/{source_id}",
        hashlib.sha256(xml).hexdigest(),
        f"{pmcid}.xml",
    )


async def test_the_polling_worker_configures_the_apps_logging(
    source_id: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The `ingest` container is a long-running service (#462): its warnings go out through the
    app's handler, JSON with `LOG_FORMAT=json`, not as bare stderr text (ADR-0030)."""
    configured: list[Settings] = []
    monkeypatch.setattr(cli_knowledge, "configure_logging", configured.append)
    seen: list[dict[str, object]] = []
    output = io.StringIO()
    slept = asyncio.Event()

    async def _sleep(_seconds: float) -> None:
        slept.set()
        await asyncio.Event().wait()

    worker = asyncio.create_task(
        cli.run(
            [cli_knowledge.INGEST_WORKER],
            output=output,
            sleep=_sleep,
            embedding_transport=_openrouter(seen),
        )
    )
    await asyncio.wait_for(slept.wait(), timeout=30)
    worker.cancel()
    with pytest.raises(asyncio.CancelledError):
        await worker

    assert len(configured) == 1
    assert f"ingest-worker: source={source_id} result=ingested" in output.getvalue()


async def test_polling_worker_idles_when_storage_is_not_configured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The `ingest` container under `make up`, CI and the smoke stack has no bucket (#462): it says
    so once and waits, so its restart policy never spins, rather than exiting."""
    for key in (
        "OBJECT_STORAGE_ENDPOINT",
        "OBJECT_STORAGE_ACCESS_KEY_ID",
        "OBJECT_STORAGE_SECRET_ACCESS_KEY",
        "OBJECT_STORAGE_UPLOADS_BUCKET",
    ):
        monkeypatch.setenv(key, "")
    output = io.StringIO()

    worker = asyncio.create_task(cli.run([cli_knowledge.INGEST_WORKER], output=output))
    while not output.getvalue():
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)

    assert not worker.done()
    worker.cancel()
    with pytest.raises(asyncio.CancelledError):
        await worker
    assert output.getvalue() == "ingest-worker: result=idle reason=not_configured\n"
