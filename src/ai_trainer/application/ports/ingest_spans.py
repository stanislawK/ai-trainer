"""The ingestion worker's trace, one per claimed source (ADR-0030 and ADR-0036, both amended at
#826). A span takes only the typed fields below, so a file's text, title or name has nowhere to
go (ADR-0030 invariant 3)."""

from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from typing import Literal, Protocol
from uuid import UUID

from ai_trainer.domain.knowledge_ingestion import IngestFailure

type IngestSpanName = Literal[
    # The root: one claimed source, from its claim to its report.
    "ingest.source",
    # Reading and chunking a file. A catalogue source has none.
    "ingest.parse",
    # One batch of embeddings, its retries included.
    "ingest.embed_batch",
    # One write of chunks, or the one that finishes a source.
    "ingest.write",
]

# `stopped` is a cancelled worker and `error` any other exception; the port's implementation
# records both when one leaves the span.
type IngestSpanOutcome = Literal["ok", "ingested", "failed", "gone", "stopped", "error"]


class IngestSpanPort(Protocol):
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
        """Sets the fields given; one left out keeps its value."""
        ...


class IngestSpansPort(Protocol):
    """Neither recording a span nor sending it fails or delays a source (ADR-0030 invariant 5)."""

    def span(self, name: IngestSpanName) -> AbstractContextManager[IngestSpanPort]:
        """A span for the block, a child of the one it is opened in."""
        ...

    def close(self) -> None:
        """Sends what is still pending, once the worker is done."""
        ...


class NoIngestSpan:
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
        pass


class NoIngestSpans:
    """Implements `IngestSpansPort` when telemetry is off (ADR-0030 invariant 5)."""

    @contextmanager
    def span(self, name: IngestSpanName) -> Iterator[IngestSpanPort]:
        yield NoIngestSpan()

    def close(self) -> None:
        pass


NO_INGEST_SPANS: IngestSpansPort = NoIngestSpans()
