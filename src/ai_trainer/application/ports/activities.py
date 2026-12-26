from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from ai_trainer.domain.clarification import Clarification
from ai_trainer.domain.training import SessionSummary


class LoggedActivities(BaseModel):
    """One log's activities in its session: the confirmed draft's payload (`addition`), the
    source row that log wrote, and the session's stored payload, `None` for a session the log
    creates."""

    model_config = ConfigDict(frozen=True)

    session_id: UUID
    source_id: UUID
    session_payload: Mapping[str, JsonValue] | None
    addition: Mapping[str, JsonValue]


class EditedActivities(BaseModel):
    """The athlete's edit of a saved session's activities (B4, ticket #516): the session's
    stored payload and the whole edited payload, already validated by the sport's model."""

    model_config = ConfigDict(frozen=True)

    session_id: UUID
    session_payload: Mapping[str, JsonValue]
    payload: Mapping[str, JsonValue]


class ExerciseDigest(BaseModel):
    """A session's exercises as a history read lists them (ticket #665): one line per entry,
    built in code by the sport's store, and `truncated` when the session has more entries than
    lines."""

    model_config = ConfigDict(frozen=True)

    lines: tuple[str, ...]
    truncated: bool


class RideDigestFigures(BaseModel):
    """Exact sums and per-measure counts across every ride in one session (ticket #941), even
    when `RideDigest.lines` is truncated."""

    model_config = ConfigDict(frozen=True)

    rides: int = Field(ge=0)
    distance_km: Decimal = Field(ge=0)
    distance_rides: int = Field(ge=0)
    moving_time_min: int = Field(ge=0)
    moving_time_rides: int = Field(ge=0)
    elevation_m: int = Field(ge=0)
    elevation_rides: int = Field(ge=0)


class RideDigest(BaseModel):
    """A session's rides as a history read lists them (ticket #941): one line per ride built in
    code by the sport's store, `truncated` when the session has more rides than lines, and
    `figures` summed over every ride in the session."""

    model_config = ConfigDict(frozen=True)

    lines: tuple[str, ...]
    truncated: bool
    figures: RideDigestFigures


type SessionDigest = ExerciseDigest | RideDigest


class ActivityStorePort[Tx](Protocol):
    """Where a sport keeps a confirmed session's activities (ADR-0032): its own tables, or the
    session's payload by default. The confirm, undo and edit transactions call it inside their
    own transaction `Tx`, mapped by `sport_id` in the composition root, so core code never
    branches on a sport. Every method is scoped to one `user_id` from the authenticated session,
    and only a confirm or an undo of the athlete's own draft calls `add` and `withdraw`, and only
    the athlete's own edit calls `replace` (ADR-0022 invariant 3)."""

    async def add(self, tx: Tx, user_id: UUID, log: LoggedActivities) -> dict[str, JsonValue]:
        """Writes the log's activities after the session's own, and returns the payload the
        session keeps."""
        ...

    async def withdraw(self, tx: Tx, user_id: UUID, log: LoggedActivities) -> dict[str, JsonValue]:
        """Takes the log's activities back from a session that keeps other logs (B4, B16), and
        returns the payload the session keeps. Called before the log's source row goes."""
        ...

    async def replace(self, tx: Tx, user_id: UUID, edit: EditedActivities) -> dict[str, JsonValue]:
        """Replaces the session's activities with the athlete's edit, keeping each entry's own
        log, and returns the payload the session keeps (ticket #516). The caller holds the
        session's row lock. Raises `SessionChangedError` when the session no longer holds the
        activities the edit was made on."""
        ...

    async def ask(self, tx: Tx, user_id: UUID, log: LoggedActivities) -> Clarification | None:
        """The question the just-written log leaves for the athlete, if its sport has one, e.g.
        where a new resistance band ranks (B39, ticket #431). It is asked after the log is saved,
        blocks nothing, and is stored in the same transaction."""
        ...

    async def recent(
        self, tx: Tx, user_id: UUID, session_ids: Sequence[UUID]
    ) -> list[Mapping[str, JsonValue]]:
        """What the sport's `ExtractionSpec.recent` reads, one mapping per session in the order
        of `session_ids`; nothing of another user's session is read."""
        ...

    async def digests(
        self, tx: Tx, user_id: UUID, session_ids: Sequence[UUID]
    ) -> Mapping[UUID, SessionDigest]:
        """One digest per session among `session_ids` that has one in this sport's store;
        another session, another user's included, is absent (tickets #665, #941)."""
        ...


class SessionDigestPort(Protocol):
    """Each listed session's digest, read through its sport's store (ADR-0032, tickets #665,
    #941), scoped to one `user_id` from the authenticated session."""

    async def digests(
        self, user_id: UUID, sessions: Sequence[SessionSummary]
    ) -> Mapping[UUID, SessionDigest]:
        """The digest of each of the user's `sessions` that has one; the rest are absent."""
        ...
