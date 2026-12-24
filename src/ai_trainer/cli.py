"""`ai-trainer` — operational commands for the app (ADR-0021, ADR-0018).

    uv run ai-trainer purge-conversations
    uv run ai-trainer llm-debug-report [--since <ISO time>]
    uv run ai-trainer import-exercises
    uv run ai-trainer backfill-gym-sessions
    uv run ai-trainer feedback-report [--since <ISO time>]
    uv run ai-trainer storage-check
    uv run ai-trainer ingest-worker [--once]
    uv run ai-trainer rebuild-knowledge-index [--memory-mb N]
    uv run ai-trainer generate-exercise-picture <name> [--out <dir>] [--store] [--admin <email>]
    uv run ai-trainer import-wger-pictures [--limit N] [--admin <email>]

`purge-conversations` hard-deletes conversations past `CONVERSATION_RETENTION_DAYS` (cascading
messages) and `admin_api_reads` rows past `ADMIN_API_READ_RETENTION_DAYS` (ADR-0021, ADR-0038),
and the routing decisions of accounts no longer in `ROUTING_DECISION_USER_IDS` (ADR-0039).
Prints `purge: result=ok deleted=<n>` and no content; run daily from the host scheduler (ADR-0023).

`llm-debug-report` summarizes `LLM_DEBUG_LOG_DIR` per template/model (#179); exits 1 if empty.
`import-exercises` upserts the pinned exercise catalogue and queues changed catalogue knowledge
sources for `ingest-worker` (ADR-0031, ADR-0036).
`backfill-gym-sessions` backfills typed gym entries/sets from v1 payloads without rewriting them
(ADR-0032, #377); prints skipped sessions and exits 1 if any were skipped.
`feedback-report` prints content-free feedback counts (ADR-0034, #394).
`storage-check` probes the configured `uploads` bucket (put, get, expiring presigned link, delete)
without opening the database or printing keys/links (ADR-0033, #420).
`ingest-worker` ingests `uploaded` knowledge sources outside the web process (ADR-0036, #423):
with `--once` it ingests waiting sources and exits 0; without, it polls every
`KNOWLEDGE_INGEST_POLL_SECONDS` until stopped, which is what the
`ingest` container runs (#462). With no storage settings, `--once` prints
`ingest-worker: result=failed reason=not_configured` and exits 1, while the polling worker prints
`ingest-worker: result=idle reason=not_configured` and waits until stopped, so its container's
restart policy never spins. With `OTEL_ENABLED` it exports one trace per source (#826).

`rebuild-knowledge-index` rebuilds the chunks' HNSW index online (`REINDEX INDEX CONCURRENTLY`)
after a bulk load, with `maintenance_work_mem` raised to `--memory-mb` or
`KNOWLEDGE_INDEX_BUILD_MEMORY_MB` (64 to 256) for its one connection and reset afterwards, even on
failure (ADR-0036's #462 amendment). It prints
`rebuild-knowledge-index: result=ok index=<name> maintenance_work_mem=<n>MB`, or
`result=failed reason=<error class>` with exit code 1.

`generate-exercise-picture` writes one catalogue exercise's brief and picture into `--out`
and, with `--store`, saves the picture as `suggested` media (ADR-0031, #533, #535); `cli_media`
describes it. It costs money, so it is run on purpose.

`import-wger-pictures` stores wger's pictures whose gym catalogue exercise Jev picks as `suggested`
media (ADR-0031, #552, #555); `cli_media_wger` describes it. Its Jev calls cost cents.
"""

import argparse
import asyncio
import sys
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from typing import TextIO

import httpx2
from opentelemetry.sdk.trace.export import SpanExporter
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer import cli_media, cli_media_wger
from ai_trainer.adapters.admin_api_read_repository import SqlAlchemyAdminApiReadsRepository
from ai_trainer.adapters.catalogue_knowledge_repository import SqlAlchemyCatalogueSources
from ai_trainer.adapters.clock import UtcClock
from ai_trainer.adapters.conversation_repository import SqlAlchemyConversationRepository
from ai_trainer.adapters.db import build_engine, build_session_factory
from ai_trainer.adapters.exercise_repository import SqlAlchemyExerciseRepository
from ai_trainer.adapters.exercises_dataset import PinnedDatasetCatalogueSource
from ai_trainer.adapters.feedback_repository import SqlAlchemyFeedbackEventsRepository
from ai_trainer.adapters.gym_backfill import SqlAlchemyGymBackfillStore
from ai_trainer.adapters.knowledge_index import PostgresKnowledgeIndex
from ai_trainer.adapters.log_records import configure_logging
from ai_trainer.application.exercise_catalogue import CatalogueQueueing, import_catalogue
from ai_trainer.application.feedback import count_signals
from ai_trainer.application.gym_backfill import backfill_gym_sessions as run_gym_backfill
from ai_trainer.application.ports.admin_api_reads import AdminApiReadsRepositoryPort
from ai_trainer.application.ports.chat import ConversationRepositoryPort
from ai_trainer.application.ports.clock import ClockPort
from ai_trainer.application.ports.exercises import (
    ExerciseCatalogueSourcePort,
    ExerciseRepositoryPort,
)
from ai_trainer.application.ports.feedback import FeedbackEventsPort
from ai_trainer.application.ports.gym_backfill import GymBackfillPort
from ai_trainer.application.retention import (
    purge_expired_admin_api_reads,
    purge_expired_conversations,
)
from ai_trainer.application.routing_decisions import RoutingDecisionLog
from ai_trainer.cli_knowledge import (
    INGEST_WORKER,
    REBUILD_KNOWLEDGE_INDEX,
    STORAGE_CHECK,
    build_memory_mb,
    idle_unconfigured,
    ingest_worker,
    rebuild_knowledge_index,
    storage_check,
)
from ai_trainer.domain.admin_api_reads import ADMIN_API_READ_RETENTION_DAYS
from ai_trainer.domain.exercises import ExerciseCatalogueError, ExerciseDatasetError
from ai_trainer.llm.debug_report import report
from ai_trainer.main import (
    build_ingest_spans,
    build_knowledge_ingestion,
    build_routing_decisions,
    build_uploads_storage,
)
from ai_trainer.settings import Settings

PURGE_CONVERSATIONS = "purge-conversations"
LLM_DEBUG_REPORT = "llm-debug-report"
IMPORT_EXERCISES = "import-exercises"
BACKFILL_GYM_SESSIONS = "backfill-gym-sessions"
FEEDBACK_REPORT = "feedback-report"


def _aware_time(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not an ISO time: {value!r}") from None
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="ai-trainer", description="ai-trainer operations.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser(
        PURGE_CONVERSATIONS,
        help="Delete conversations past CONVERSATION_RETENTION_DAYS and print the outcome line.",
    )
    debug_report = commands.add_parser(
        LLM_DEBUG_REPORT,
        help="Summarize the LLM_DEBUG_LOG lines per template and model.",
    )
    debug_report.add_argument(
        "--since",
        type=_aware_time,
        help="Only lines at or after this ISO time (UTC when it has no timezone).",
    )
    commands.add_parser(
        IMPORT_EXERCISES,
        help="Upsert the exercise catalogue from the pinned dataset commit and print the outcome.",
    )
    commands.add_parser(
        BACKFILL_GYM_SESSIONS,
        help="Write gym sessions logged before the typed tables into them; payloads stay put.",
    )
    feedback = commands.add_parser(
        FEEDBACK_REPORT,
        help="Count the content-free feedback events per kind, template version and field.",
    )
    feedback.add_argument(
        "--since",
        type=_aware_time,
        help="Only events at or after this ISO time (UTC when it has no timezone).",
    )
    commands.add_parser(
        STORAGE_CHECK,
        help="Put, read back and delete a probe object in the uploads bucket; try a short link.",
    )
    worker = commands.add_parser(
        INGEST_WORKER, help="Ingest uploaded knowledge sources, outside the web process."
    )
    worker.add_argument(
        "--once", action="store_true", help="Ingest what is waiting now, then exit."
    )
    rebuild = commands.add_parser(
        REBUILD_KNOWLEDGE_INDEX,
        help="Rebuild the chunks' HNSW index online after a bulk load, then restore the setting.",
    )
    rebuild.add_argument(
        "--memory-mb",
        type=build_memory_mb,
        default=None,
        help="maintenance_work_mem for the build (default KNOWLEDGE_INDEX_BUILD_MEMORY_MB).",
    )
    cli_media.add_parser(commands)
    cli_media_wger.add_parser(commands)
    return parser.parse_args(argv)


async def purge_conversations(
    *,
    clock: ClockPort,
    conversations: ConversationRepositoryPort,
    retention_days: int,
    output: TextIO,
    admin_api_reads: AdminApiReadsRepositoryPort | None = None,
    admin_api_read_retention_days: int = ADMIN_API_READ_RETENTION_DAYS,
    routing_decisions: RoutingDecisionLog | None = None,
) -> int:
    synced = routing_decisions is None or await routing_decisions.sync_accounts()
    deleted = await purge_expired_conversations(
        clock=clock, conversations=conversations, retention_days=retention_days
    )
    if admin_api_reads is not None:
        await purge_expired_admin_api_reads(
            clock=clock,
            reads=admin_api_reads,
            retention_days=admin_api_read_retention_days,
        )
    if not synced:
        output.write(f"purge: result=failed step=routing_decision_accounts deleted={deleted}\n")
        return 1
    output.write(f"purge: result=ok deleted={deleted}\n")
    return 0


async def import_exercises(
    *,
    source: ExerciseCatalogueSourcePort,
    exercises: ExerciseRepositoryPort,
    knowledge: CatalogueQueueing,
    output: TextIO,
) -> int:
    try:
        done = await import_catalogue(source=source, exercises=exercises, knowledge=knowledge)
    except ExerciseDatasetError as exc:
        return _import_failed("download", exc, output)
    except ExerciseCatalogueError as exc:
        return _import_failed("catalogue", exc, output)
    output.write(
        f"import-exercises: result=ok exercises={done.total} inserted={done.write.inserted} "
        f"updated={done.write.updated} unchanged={done.write.unchanged} "
        f"texts_written={done.write.texts_written} skipped={done.skipped} "
        f"catalogue_queued={done.catalogue_queued}\n"
    )
    return 0


async def backfill_gym_sessions(*, store: GymBackfillPort, output: TextIO) -> int:
    report = await run_gym_backfill(store=store)
    for skip in report.skipped:
        output.write(
            f"{BACKFILL_GYM_SESSIONS}: skipped session={skip.session_id} reason={skip.reason}\n"
        )
    result = "skipped" if report.skipped else "ok"
    output.write(
        f"{BACKFILL_GYM_SESSIONS}: result={result} sessions={report.sessions} "
        f"entries={report.entries} sets={report.sets} skipped={len(report.skipped)}\n"
    )
    return 1 if report.skipped else 0


async def feedback_report(
    *, events: FeedbackEventsPort, since: datetime | None, output: TextIO
) -> int:
    counts = count_signals(await events.signals(since=since))
    if not counts:
        output.write("no feedback events\n")
        return 0
    for row in counts:
        output.write(f"{row.kind.value} {row.template or '-'} {row.field or '-'} {row.count}\n")
    return 0


async def _run_ingest_worker(
    settings: Settings,
    session_factory: Callable[[], AsyncSession],
    *,
    once: bool,
    output: TextIO,
    sleep: Callable[[float], Awaitable[None]],
    embedding_transport: httpx2.AsyncBaseTransport | None,
    pmc_transport: httpx2.AsyncBaseTransport | None,
    span_exporter: SpanExporter | None,
) -> int:
    storage = build_uploads_storage(settings)
    if storage is None:
        if once:
            output.write(f"{INGEST_WORKER}: result=failed reason=not_configured\n")
            return 1
        return await idle_unconfigured(output)
    if not once:
        # A long-running service (the `ingest` container, #462): its warnings go out through
        # the app's handler, JSON with LOG_FORMAT=json (ADR-0030).
        configure_logging(settings)
    spans = build_ingest_spans(settings, span_exporter)
    service = build_knowledge_ingestion(
        settings,
        storage,
        session_factory,
        sleep=sleep,
        spans=spans,
        embedding_transport=embedding_transport,
        pmc_transport=pmc_transport,
    )
    try:
        return await ingest_worker(
            service, once=once, poll_seconds=settings.knowledge_ingest_poll_seconds, output=output
        )
    finally:
        # Every source is written or handed back by now, so an Alloy that is down holds up only
        # the exit, for the exporter's timeout, and never a source (ADR-0030 invariant 5).
        spans.close()


def _import_failed(reason: str, error: Exception, output: TextIO) -> int:
    detail = " ".join(str(error).split())
    output.write(f"import-exercises: result=failed reason={reason} detail={detail}\n")
    return 1


async def run(
    argv: Sequence[str],
    *,
    output: TextIO = sys.stdout,
    dataset_transport: httpx2.AsyncBaseTransport | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    embedding_transport: httpx2.AsyncBaseTransport | None = None,
    pmc_transport: httpx2.AsyncBaseTransport | None = None,
    span_exporter: SpanExporter | None = None,
    picture: cli_media.PictureHooks | None = None,
    wger: cli_media_wger.WgerHooks | None = None,
) -> int:
    """Runs one command and returns its exit code. `dataset_transport`, `sleep`,
    `embedding_transport`, `pmc_transport`, `span_exporter`, `picture` and `wger` are for
    tests."""
    args = parse_args(argv)
    settings = Settings()
    if args.command == LLM_DEBUG_REPORT:
        return report(settings.llm_debug_log_dir, since=args.since, output=output)
    if args.command == STORAGE_CHECK:
        return await storage_check(settings, sleep=sleep, output=output)
    engine = build_engine(str(settings.database_url))
    try:
        if args.command == IMPORT_EXERCISES:
            return await import_exercises(
                source=PinnedDatasetCatalogueSource(
                    commit=settings.exercise_dataset_commit,
                    fetched_on=settings.exercise_dataset_fetched_on,
                    directory=settings.exercise_catalogue_dir,
                    transport=dataset_transport,
                ),
                exercises=SqlAlchemyExerciseRepository(build_session_factory(engine)),
                knowledge=CatalogueQueueing(
                    sources=SqlAlchemyCatalogueSources(build_session_factory(engine)),
                    admin_emails=settings.admin_emails,
                    clock=UtcClock(),
                ),
                output=output,
            )
        if args.command == BACKFILL_GYM_SESSIONS:
            return await backfill_gym_sessions(
                store=SqlAlchemyGymBackfillStore(build_session_factory(engine)), output=output
            )
        if args.command == INGEST_WORKER:
            return await _run_ingest_worker(
                settings,
                build_session_factory(engine),
                once=args.once,
                output=output,
                sleep=sleep,
                embedding_transport=embedding_transport,
                pmc_transport=pmc_transport,
                span_exporter=span_exporter,
            )
        if args.command == REBUILD_KNOWLEDGE_INDEX:
            return await rebuild_knowledge_index(
                PostgresKnowledgeIndex(engine),
                memory_mb=args.memory_mb or settings.knowledge_index_build_memory_mb,
                output=output,
            )
        if args.command == cli_media.GENERATE_EXERCISE_PICTURE:
            return await cli_media.generate_exercise_picture(
                settings, build_session_factory(engine), args, output=output, hooks=picture
            )
        if args.command == cli_media_wger.IMPORT_WGER_PICTURES:
            return await cli_media_wger.import_wger_pictures(
                settings, build_session_factory(engine), args, output=output, hooks=wger
            )
        if args.command == FEEDBACK_REPORT:
            return await feedback_report(
                events=SqlAlchemyFeedbackEventsRepository(build_session_factory(engine)),
                since=args.since,
                output=output,
            )
        session_factory = build_session_factory(engine)
        clock = UtcClock()
        return await purge_conversations(
            clock=clock,
            conversations=SqlAlchemyConversationRepository(
                session_factory,
                clock=clock,
                retention_days=settings.conversation_retention_days,
            ),
            retention_days=settings.conversation_retention_days,
            admin_api_reads=SqlAlchemyAdminApiReadsRepository(session_factory),
            admin_api_read_retention_days=settings.admin_api_read_retention_days,
            routing_decisions=build_routing_decisions(settings, session_factory),
            output=output,
        )
    finally:
        await engine.dispose()


def main(argv: Sequence[str] | None = None) -> int:
    return asyncio.run(run(sys.argv[1:] if argv is None else argv))


if __name__ == "__main__":
    sys.exit(main())  # pragma: no cover -- only runs via direct script execution
