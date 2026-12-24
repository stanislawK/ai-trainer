"""An athlete's account on an outside platform, connected through OAuth (ADR-0040, #853).
Tokens are `SecretStr`, so a repr, a log line or a dumped model never shows one."""

from datetime import datetime, timedelta
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, SecretStr


class ExternalProvider(StrEnum):
    # The value `cycling_rides.external_provider` holds too.
    INTERVALS_ICU = "intervals_icu"


class ExternalGrant(BaseModel):
    """What a provider hands over once the athlete consents."""

    model_config = ConfigDict(frozen=True)

    provider: ExternalProvider
    external_athlete_id: str
    access_token: SecretStr
    refresh_token: SecretStr | None = None
    scopes: tuple[str, ...]
    # None when the provider names no expiry, as Intervals.icu doesn't.
    expires_in: timedelta | None = None


class ExternalConnection(BaseModel):
    model_config = ConfigDict(frozen=True)

    user_id: UUID
    provider: ExternalProvider
    external_athlete_id: str
    access_token: SecretStr
    refresh_token: SecretStr | None
    scopes: tuple[str, ...]
    expires_at: datetime | None
    # When the athlete first connected, and when they last did.
    created_at: datetime
    updated_at: datetime
