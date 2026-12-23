"""An in-memory `AdminTokensRepositoryPort` and the `AdminTokens` service built on it, for tests
that need the admin router without PostgreSQL (#455)."""

from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import UUID

from ai_trainer.application.admin_tokens import AdminTokens
from ai_trainer.domain.admin_api_reads import AdminApiRead, NewAdminApiRead
from ai_trainer.domain.admin_tokens import AdminToken, NewAdminToken, TokenState


class MemoryAdminTokens:
    def __init__(self) -> None:
        self.rows: dict[UUID, NewAdminToken] = {}
        self.revoked: dict[UUID, datetime] = {}
        self.used: dict[UUID, datetime] = {}
        # The hashes `get_by_hash` was asked for, in order.
        self.lookups: list[str] = []

    def _token(self, row: NewAdminToken) -> AdminToken:
        return AdminToken(
            id=row.id,
            user_id=row.user_id,
            display_prefix=row.display_prefix,
            scopes=row.scopes,
            created_at=row.created_at,
            expires_at=row.expires_at,
            revoked_at=self.revoked.get(row.id),
            last_used_at=self.used.get(row.id),
        )

    async def add(self, token: NewAdminToken) -> AdminToken:
        self.rows[token.id] = token
        return self._token(token)

    async def list_for_user(self, user_id: UUID) -> Sequence[AdminToken]:
        # Newest first, then by id, as the SQL adapter orders them.
        mine = sorted(
            (self._token(row) for row in self.rows.values() if row.user_id == user_id),
            key=lambda token: token.id,
        )
        return sorted(mine, key=lambda token: token.created_at, reverse=True)

    async def revoke(self, user_id: UUID, token_id: UUID, *, at: datetime) -> AdminToken | None:
        row = self.rows.get(token_id)
        if row is None or row.user_id != user_id:
            return None
        if self._token(row).state_at(at) is TokenState.ACTIVE:
            self.revoked[token_id] = at
        return self._token(row)

    async def get_by_hash(self, token_hash: str) -> AdminToken | None:
        self.lookups.append(token_hash)
        row = next((r for r in self.rows.values() if r.token_hash == token_hash), None)
        return None if row is None else self._token(row)

    async def touch(self, user_id: UUID, token_id: UUID, *, at: datetime) -> None:
        row = self.rows.get(token_id)
        if row is not None and row.user_id == user_id:
            self.used[token_id] = at


class MemoryAdminApiReads:
    def __init__(self) -> None:
        self.rows: list[AdminApiRead] = []

    async def record(self, read: NewAdminApiRead) -> None:
        self.rows.append(AdminApiRead(**read.model_dump()))

    async def list_for_user(self, user_id: UUID) -> Sequence[AdminApiRead]:
        # Newest first, then by id ascending, matching `SqlAlchemyAdminApiReadsRepository`.
        mine = sorted(
            (row for row in self.rows if row.user_id == user_id),
            key=lambda row: row.id,
        )
        return sorted(mine, key=lambda row: row.created_at, reverse=True)

    async def list_recent_for_user(
        self, user_id: UUID, *, limit_per_token: int
    ) -> Sequence[AdminApiRead]:
        if limit_per_token <= 0:
            return []
        counts: dict[UUID, int] = {}
        kept: list[AdminApiRead] = []
        for row in await self.list_for_user(user_id):
            seen = counts.get(row.token_id, 0)
            if seen < limit_per_token:
                kept.append(row)
                counts[row.token_id] = seen + 1
        return kept

    async def purge_before(self, cutoff: datetime) -> int:
        kept = [row for row in self.rows if row.created_at >= cutoff]
        removed = len(self.rows) - len(kept)
        self.rows = kept
        return removed


class _FixedClock:
    def now(self) -> datetime:
        return datetime(2026, 11, 3, 12, 0, tzinfo=UTC)


def memory_admin_tokens() -> AdminTokens:
    """`build_admin_router`'s `tokens`, for a test about the rest of the admin view."""
    return AdminTokens(tokens=MemoryAdminTokens(), clock=_FixedClock(), reads=MemoryAdminApiReads())
