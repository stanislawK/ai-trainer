"""Admin tokens, the credential the knowledge staging routes take (ADR-0036, #455).

A token is `atk_` followed by 32 random bytes in unpadded base64url. It is shown to its admin
once; only its SHA-256 and a display prefix are stored, and it expires within 30 days. An
`AdminToken` read back from storage carries no hash, so nothing that renders one can leak it.
"""

import hashlib
import re
from collections.abc import Collection
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

TOKEN_PREFIX = "atk_"
TOKEN_BYTES = 32
# `atk_` and 8 characters of the random part: enough to tell tokens apart, far too few to guess
# the rest.
DISPLAY_PREFIX_LENGTH = 12
MAX_TOKEN_DAYS = 30
# 32 bytes in unpadded base64url are 43 characters.
_TOKEN_FORMAT = re.compile(rf"{TOKEN_PREFIX}[A-Za-z0-9_-]{{43}}")


class TokenState(StrEnum):
    ACTIVE = "active"
    EXPIRED = "expired"
    REVOKED = "revoked"


class TokenScope(StrEnum):
    """Purpose scope for an admin token (ADR-0036, ADR-0038): one purpose per token."""

    KNOWLEDGE = "knowledge"
    OPS_READ = "ops:read"
    FIELD_READ = "field:read"


DEFAULT_TOKEN_SCOPES: frozenset[TokenScope] = frozenset({TokenScope.KNOWLEDGE})


class InvalidTokenLifetimeError(ValueError):
    """A lifetime outside 1 to `MAX_TOKEN_DAYS` days."""


class InvalidTokenScopesError(ValueError):
    """Scopes must contain exactly one known `TokenScope`."""


def parse_token_scopes(scopes: Collection[TokenScope | str]) -> frozenset[TokenScope]:
    """Validate and normalize a token's scope set: exactly one known `TokenScope`."""
    if isinstance(scopes, str):
        raise InvalidTokenScopesError("Scopes must be a collection of scope values, not a string.")
    parsed: set[TokenScope] = set()
    for item in scopes:
        try:
            parsed.add(TokenScope(item))
        except ValueError as exc:
            raise InvalidTokenScopesError(f"Unknown token scope: {item!r}") from exc
    if len(parsed) != 1:
        raise InvalidTokenScopesError(f"A token must have exactly one scope, got {len(parsed)}.")
    return frozenset(parsed)


class AdminToken(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: UUID
    user_id: UUID
    display_prefix: str
    scopes: frozenset[TokenScope] = Field(default=DEFAULT_TOKEN_SCOPES, min_length=1, max_length=1)
    created_at: datetime
    expires_at: datetime
    revoked_at: datetime | None = None
    last_used_at: datetime | None = None

    def state_at(self, now: datetime) -> TokenState:
        if self.revoked_at is not None:
            return TokenState.REVOKED
        if now >= self.expires_at:
            return TokenState.EXPIRED
        return TokenState.ACTIVE

    def has_scope(self, scope: TokenScope) -> bool:
        return scope in self.scopes


class NewAdminToken(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: UUID
    user_id: UUID
    token_hash: str
    display_prefix: str
    scopes: frozenset[TokenScope] = Field(default=DEFAULT_TOKEN_SCOPES, min_length=1, max_length=1)
    created_at: datetime
    expires_at: datetime


def token_hash(token: str) -> str:
    """The lowercase hex SHA-256 of the token's UTF-8 text, the only form it is stored in."""
    return hashlib.sha256(token.encode()).hexdigest()


def is_token_shaped(text: str) -> bool:
    """Whether `text` could be a token at all; anything else is refused without a lookup."""
    return _TOKEN_FORMAT.fullmatch(text) is not None
