"""Structured audit records for admin token GET reads (ADR-0038, #801).

Every GET read made with a known admin token records one row: the token, its owner, the route
template, allow-listed parameter names and values, the returned item count (None when refused),
the outcome, and the UTC timestamp. No response bodies, secrets, chat content, or query PII are
ever stored here.
"""

from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

ADMIN_API_READ_RETENTION_DAYS = 90


class AdminApiReadOutcome(StrEnum):
    """Whether an audited admin token GET request succeeded or was refused."""

    OK = "ok"
    REFUSED = "refused"


class _AdminApiReadBase(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: UUID
    token_id: UUID
    user_id: UUID
    route: str
    parameters: dict[str, str | list[str]]
    row_count: int | None = Field(default=None, ge=0)
    outcome: AdminApiReadOutcome
    created_at: datetime

    @field_validator("route")
    @classmethod
    def _route_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("route must not be blank")
        return stripped


class AdminApiRead(_AdminApiReadBase):
    """One stored audit record of an admin token GET read."""


class NewAdminApiRead(_AdminApiReadBase):
    """Audit record to persist for an admin token GET read."""
