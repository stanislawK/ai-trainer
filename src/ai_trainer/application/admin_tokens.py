"""Issuing, listing and revoking an admin's tokens (ADR-0036, #455), and authenticating one on
the knowledge API (#457).

The token's text exists only in the `IssuedToken` handed back to the route, which shows it once;
the repository gets its hash and display prefix. The token is never logged.
"""

import base64
import builtins
import secrets
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from ai_trainer.application.ports.admin_api_reads import AdminApiReadsRepositoryPort
from ai_trainer.application.ports.admin_tokens import AdminTokensRepositoryPort
from ai_trainer.application.ports.clock import ClockPort
from ai_trainer.application.ports.users import UsersRepositoryPort
from ai_trainer.domain.admin_api_reads import AdminApiRead
from ai_trainer.domain.admin_tokens import (
    DEFAULT_TOKEN_SCOPES,
    DISPLAY_PREFIX_LENGTH,
    MAX_TOKEN_DAYS,
    TOKEN_BYTES,
    TOKEN_PREFIX,
    AdminToken,
    InvalidTokenLifetimeError,
    NewAdminToken,
    TokenScope,
    TokenState,
    is_token_shaped,
    parse_token_scopes,
    token_hash,
)
from ai_trainer.domain.users import UserStatus, is_admin_email


@dataclass(frozen=True)
class IssuedToken:
    token: AdminToken
    # Shown once, then gone: never stored, logged or rendered again.
    secret: str

    def __repr__(self) -> str:
        return f"IssuedToken(token={self.token!r}, secret=<hidden>)"


RECENT_READS_PER_TOKEN = 5


class AdminTokens:
    def __init__(
        self,
        *,
        tokens: AdminTokensRepositoryPort,
        clock: ClockPort,
        reads: AdminApiReadsRepositoryPort | None = None,
        random_bytes: Callable[[int], bytes] = secrets.token_bytes,
    ) -> None:
        self._tokens = tokens
        self._clock = clock
        self._reads = reads
        self._random_bytes = random_bytes

    def now(self) -> datetime:
        return self._clock.now()

    async def issue(
        self,
        user_id: UUID,
        *,
        days: int,
        scopes: Collection[TokenScope | str] = DEFAULT_TOKEN_SCOPES,
    ) -> IssuedToken:
        """Raises `InvalidTokenLifetimeError` for a lifetime outside 1 to 30 days, or
        `InvalidTokenScopesError` if `scopes` does not contain exactly one known `TokenScope`."""
        if not 1 <= days <= MAX_TOKEN_DAYS:
            raise InvalidTokenLifetimeError(days)
        parsed_scopes = parse_token_scopes(scopes)
        random_part = base64.urlsafe_b64encode(self._random_bytes(TOKEN_BYTES)).rstrip(b"=")
        secret = TOKEN_PREFIX + random_part.decode()
        created_at = self._clock.now()
        token = await self._tokens.add(
            NewAdminToken(
                id=uuid4(),
                user_id=user_id,
                token_hash=token_hash(secret),
                display_prefix=secret[:DISPLAY_PREFIX_LENGTH],
                scopes=parsed_scopes,
                created_at=created_at,
                expires_at=created_at + timedelta(days=days),
            )
        )
        return IssuedToken(token=token, secret=secret)

    async def list(self, user_id: UUID) -> Sequence[AdminToken]:
        return await self._tokens.list_for_user(user_id)

    async def list_recent_reads(
        self, user_id: UUID, *, limit_per_token: int = RECENT_READS_PER_TOKEN
    ) -> dict[UUID, builtins.list[AdminApiRead]]:
        """User-scoped recent GET reads grouped by `token_id`, newest first, capped per token."""
        if self._reads is None or limit_per_token <= 0:
            return {}
        grouped: dict[UUID, builtins.list[AdminApiRead]] = {}
        for read in await self._reads.list_recent_for_user(
            user_id, limit_per_token=limit_per_token
        ):
            grouped.setdefault(read.token_id, []).append(read)
        return grouped

    async def revoke(self, user_id: UUID, token_id: UUID) -> AdminToken | None:
        """None when the user has no such token; an expired or revoked one comes back as is."""
        return await self._tokens.revoke(user_id, token_id, at=self._clock.now())


@dataclass(frozen=True)
class TokenAuthenticated:
    user_id: UUID
    token_id: UUID


@dataclass(frozen=True)
class TokenRejected:
    """Missing, malformed, unknown, expired or revoked: one outcome, so no answer says which.
    Carries `user_id` and `token_id` when the hash matched an existing (expired or revoked) token
    row, so GET read auditing can record the refusal."""

    user_id: UUID | None = None
    token_id: UUID | None = None


@dataclass(frozen=True)
class TokenNotAdmin:
    """A live token whose user is no longer `active` or no longer in `ADMIN_EMAILS`."""

    user_id: UUID
    token_id: UUID


@dataclass(frozen=True)
class TokenScopeDenied:
    """A valid admin token whose scope does not allow the requested route (ADR-0038)."""

    user_id: UUID
    token_id: UUID


type TokenAuthentication = TokenAuthenticated | TokenRejected | TokenNotAdmin | TokenScopeDenied


class TokenAuthenticator:
    """Re-checks a token on every request (ADR-0036 invariant 2, ADR-0038 invariant 7): its hash,
    expiry and revocation, then that its user is `active` and in `ADMIN_EMAILS`, matched as the
    session gate matches it (ADR-0005 invariant 8), then that the token carries the route's
    required scope. Only a token that passes it all is touched."""

    def __init__(
        self,
        *,
        tokens: AdminTokensRepositoryPort,
        users: UsersRepositoryPort,
        clock: ClockPort,
        admin_emails: Sequence[str],
    ) -> None:
        self._tokens = tokens
        self._users = users
        self._clock = clock
        # Read on every call, never copied: the list the composition root passes is the one.
        self._admin_emails = admin_emails

    async def authenticate(self, secret: str, *, required_scope: TokenScope) -> TokenAuthentication:
        if not is_token_shaped(secret):
            return TokenRejected()
        token = await self._tokens.get_by_hash(token_hash(secret))
        now = self._clock.now()
        if token is None:
            return TokenRejected()
        if token.state_at(now) is not TokenState.ACTIVE:
            return TokenRejected(user_id=token.user_id, token_id=token.id)
        user = await self._users.get(token.user_id)
        if user is None:
            return TokenRejected()
        if user.status is not UserStatus.ACTIVE or not is_admin_email(
            user.email, self._admin_emails
        ):
            return TokenNotAdmin(user_id=user.id, token_id=token.id)
        if not token.has_scope(required_scope):
            return TokenScopeDenied(user_id=user.id, token_id=token.id)
        await self._tokens.touch(user.id, token.id, at=now)
        return TokenAuthenticated(user_id=user.id, token_id=token.id)
