"""The ingestion worker's trace on OpenTelemetry (ADR-0030 and ADR-0036, both amended at #826)."""

import asyncio
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from uuid import UUID

from opentelemetry.trace import Span, StatusCode, Tracer

from ai_trainer.application.ports.ingest_spans import (
    IngestSpanName,
    IngestSpanOutcome,
    IngestSpanPort,
)
from ai_trainer.domain.knowledge_ingestion import IngestFailure


class _OtelIngestSpan:
    def __init__(self, span: Span) -> None:
        self._span = span

    def record(
        self,
        *,
        source_id: UUID | None = None,
        chunks: int | None = None,
        texts: int | None = None,
        attempts: int | None = None,
        outcome: IngestSpanOutcome | None = None,
        reason: IngestFailure | None = None,
    ) -> None:
        fields = {
            "source_id": None if source_id is None else str(source_id),
            "chunks": chunks,
            "texts": texts,
            "attempts": attempts,
            "outcome": outcome,
            "reason": None if reason is None else reason.value,
        }
        self._span.set_attributes({k: v for k, v in fields.items() if v is not None})
        # So Tempo's error filter finds it. No description: it could quote the file.
        if outcome in ("failed", "error"):
            self._span.set_status(StatusCode.ERROR)


class OtelIngestSpans:
    """Implements `IngestSpansPort`. `shutdown` is the tracer provider's: it sends what is
    pending and stops the exporter."""

    def __init__(self, tracer: Tracer, *, shutdown: Callable[[], None]) -> None:
        self._tracer = tracer
        self._shutdown = shutdown

    @contextmanager
    def span(self, name: IngestSpanName) -> Iterator[IngestSpanPort]:
        # An exception's message and traceback can quote the file or the statement, so neither
        # is recorded: only that the span was stopped or failed (ADR-0030 invariant 3).
        with self._tracer.start_as_current_span(
            name, record_exception=False, set_status_on_exception=False
        ) as otel_span:
            span = _OtelIngestSpan(otel_span)
            try:
                yield span
            except asyncio.CancelledError:
                span.record(outcome="stopped")
                raise
            except BaseException:
                span.record(outcome="error")
                raise

    def close(self) -> None:
        self._shutdown()
