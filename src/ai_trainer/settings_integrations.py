"""Settings of the connections to outside platforms (ADR-0040), kept apart from `settings.py`
so both stay within the module size rule (ADR-0003). Nothing here reads the environment."""

from urllib.parse import urlsplit

from cryptography.fernet import Fernet
from pydantic import BaseModel, Field, SecretStr, field_validator


class IntegrationSettings(BaseModel):
    """The Intervals.icu OAuth app and the key its tokens are encrypted with. Optional, so a
    release never waits on them: while any is unset, connecting is unavailable."""

    intervals_client_id: str | None = None
    intervals_client_secret: SecretStr | None = None
    # A Fernet key. There is one, with no rotation: after it changes, athletes reconnect.
    external_token_encryption_key: SecretStr | None = None
    # Public Overpass API endpoint and timeout for bulk gym directory imports (ADR-0027).
    overpass_api_url: str = "https://overpass-api.de/api/interpreter"
    overpass_timeout_s: float = Field(default=90.0, gt=0, le=300)

    @field_validator("overpass_api_url")
    @classmethod
    def _overpass_api_url_is_http(cls, value: str) -> str:
        cleaned = value.strip()
        parts = urlsplit(cleaned)
        if parts.scheme not in {"http", "https"} or not parts.netloc:
            raise ValueError("OVERPASS_API_URL must be an http(s) URL")
        if parts.username is not None or parts.password is not None:
            raise ValueError("OVERPASS_API_URL must not include credentials")
        return cleaned

    @field_validator(
        "intervals_client_id",
        "intervals_client_secret",
        "external_token_encryption_key",
        mode="before",
    )
    @classmethod
    def _blank_integration_key_is_unset(cls, value: object) -> object:
        return value.strip() or None if isinstance(value, str) else value

    @field_validator("external_token_encryption_key")
    @classmethod
    def _token_encryption_key_is_a_fernet_key(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None:
            try:
                Fernet(value.get_secret_value())
            except ValueError:
                # `from None`, and no value in the text: this message reaches the log.
                raise ValueError(
                    "EXTERNAL_TOKEN_ENCRYPTION_KEY must be a Fernet key, 32 bytes in URL-safe "
                    "base64; see .env.example for the command that makes one"
                ) from None
        return value
