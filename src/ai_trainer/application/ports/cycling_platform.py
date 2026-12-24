from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Protocol
from uuid import UUID

from pydantic import SecretStr

from ai_trainer.application.ports.conversation import FixedReply
from ai_trainer.domain.sports.cycling.imports import PlatformRide
from ai_trainer.domain.training import SessionDraft


class PlatformReconnectError(Exception):
    """The platform refused the athlete's token, so they have to connect again."""


class PlatformUnavailableError(Exception):
    """The platform didn't give a usable answer; the same request may work later. `retry_after`
    is its own `Retry-After`, if it sent one."""

    def __init__(self, reason: str, *, retry_after: str | None = None) -> None:
        super().__init__(reason)
        self.retry_after = retry_after


@dataclass(frozen=True, slots=True)
class CompletedRides:
    """The rides in the platform's order, newest first, and how many activities were left out:
    another sport, or no readable ride data."""

    rides: Sequence[PlatformRide]
    skipped: int


class CyclingPlatformPort(Protocol):
    """An athlete's cycling platform (ADR-0040), read with their own token. No error carries the
    token or the platform's answer."""

    async def completed_rides(self, token: SecretStr, oldest: date) -> CompletedRides:
        """The athlete's rides from the local day `oldest` until now. Raises
        `PlatformReconnectError` or `PlatformUnavailableError`."""
        ...

    async def revoke(self, token: SecretStr) -> None:
        """Takes back the grant behind `token`. Raises as `completed_rides` does."""
        ...


@dataclass(frozen=True, slots=True)
class RideImport:
    external_id: str
    draft: SessionDraft


@dataclass(frozen=True, slots=True)
class RideImports:
    """Rides to store as pending drafts, oldest first, with the two chat lines above their
    cards: `request` on the athlete's side and the fixed `reply` under it."""

    provider: str
    sport_id: str
    payload_version: int
    rides: Sequence[RideImport]
    request: str
    reply: FixedReply


class RideImportsPort(Protocol):
    async def add_new(self, user_id: UUID, imports: RideImports, *, now: datetime) -> int:
        """Stores a pending draft for each ride the athlete doesn't have yet, all in one new
        conversation, and returns how many. A ride counts as already there when it is saved, or
        when its draft is pending or discarded; an undone one can come back. All or nothing: a
        failure stores nothing, two calls at once store each ride once, and with no new ride
        nothing is written."""
        ...
