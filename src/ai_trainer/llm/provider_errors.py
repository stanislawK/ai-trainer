"""What a provider's failed answer means to the app (ADR-0043 *Decision* 3)."""

from http import HTTPStatus

from pydantic_ai.exceptions import ModelHTTPError


def is_credit_exhausted(error: Exception) -> bool:
    """HTTP 402: the OpenRouter account has no credit left."""
    return isinstance(error, ModelHTTPError) and error.status_code == HTTPStatus.PAYMENT_REQUIRED
