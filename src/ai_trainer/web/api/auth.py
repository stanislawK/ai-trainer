"""Bearer authentication on the knowledge API (ADR-0036 invariants 2 and 8, ADR-0005 as amended).

The token comes only from the `Authorization` header. A token anywhere in the query string is
refused before anything else runs, the endpoint's own query validation included, so a 422 never
echoes it. Every failure of the token itself is one 401, so no answer says which check failed.
"""

from collections.abc import Awaitable, Callable, Coroutine, Mapping
from types import MappingProxyType
from typing import Annotated, assert_never
from uuid import UUID

from fastapi import Depends, HTTPException, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from ai_trainer.adapters.log_records import bind_user_id
from ai_trainer.application.admin_api_reads import AdminApiReadRecorder
from ai_trainer.application.admin_tokens import (
    TokenAuthenticated,
    TokenAuthenticator,
    TokenNotAdmin,
    TokenRejected,
    TokenScopeDenied,
)
from ai_trainer.domain.admin_api_reads import AdminApiReadOutcome
from ai_trainer.domain.admin_tokens import TOKEN_PREFIX, TokenScope

type ParamSanitizer = Callable[[str], str | None]
type RouteParamSanitizers = Mapping[str, Mapping[str, ParamSanitizer]]

# `auto_error=False`: a missing or non-bearer header comes back as None, and the 401 is ours.
_bearer = HTTPBearer(
    auto_error=False,
    scheme_name="AdminToken",
    description="An admin token from /admin/tokens, as `Authorization: Bearer atk_…`.",
)
_QUERY_TOKEN_NAMES = frozenset({"access_token", "token"})


def refuse_token_in_query(request: Request) -> None:
    """400 for a token in the URI (research finding 3: it MUST NOT be in the query string),
    even beside a valid header."""
    for key, value in request.query_params.multi_items():
        if key.casefold() in _QUERY_TOKEN_NAMES or TOKEN_PREFIX in key or TOKEN_PREFIX in value:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                detail="Send the token in the Authorization header only.",
            )


def _not_authenticated() -> HTTPException:
    return HTTPException(
        status.HTTP_401_UNAUTHORIZED,
        detail="Not authenticated.",
        headers={"WWW-Authenticate": "Bearer"},
    )


def sanitize_uuid(value: str) -> str | None:
    """Return the canonical UUID string when `value` parses as a UUID, else None."""
    try:
        return str(UUID(value))
    except ValueError:
        return None


def sanitize_int_range(*, minimum: int, maximum: int) -> ParamSanitizer:
    """Return a sanitizer keeping only base-10 integers inside `[minimum, maximum]`."""

    def _sanitize(value: str) -> str | None:
        try:
            parsed = int(value)
        except ValueError:
            return None
        if minimum <= parsed <= maximum:
            return str(parsed)
        return None

    return _sanitize


def read_route_path(request: Request) -> str:
    """FastAPI route template path (e.g. `/api/admin/knowledge/sources`), falling back to the
    request's URL path when no matched route object is present."""
    route = request.scope.get("route")
    path = getattr(route, "path", None)
    if isinstance(path, str) and path.strip():
        return path
    return request.url.path


def extract_read_parameters(
    request: Request,
    *,
    allowed_query_params: Mapping[str, ParamSanitizer] = MappingProxyType({}),
    allowed_path_params: Mapping[str, ParamSanitizer] = MappingProxyType({}),
) -> dict[str, str]:
    """Collects only allow-listed, sanitized path and query parameters (ADR-0038 invariant 3).
    Invalid values, non-allow-listed keys, and query keys colliding with path parameters are
    dropped; headers and response bodies are never read."""
    collected: dict[str, str] = {}
    for key, raw_value in request.path_params.items():
        sanitizer = allowed_path_params.get(key)
        if sanitizer is None:
            continue
        sanitized = sanitizer(str(raw_value))
        if sanitized is not None:
            collected[key] = sanitized
    for key, value in request.query_params.multi_items():
        if key in request.path_params:
            continue
        sanitizer = allowed_query_params.get(key)
        if sanitizer is None:
            continue
        sanitized = sanitizer(value)
        if sanitized is None:
            collected.pop(key, None)
        else:
            collected[key] = sanitized
    return collected


def audited_read_route_class(
    *,
    read_audit: AdminApiReadRecorder,
    allowed_query_params: RouteParamSanitizers = MappingProxyType({}),
    allowed_path_params: RouteParamSanitizers = MappingProxyType({}),
) -> type[APIRoute]:
    """Route class that records authenticated GET requests failing FastAPI validation (HTTP 422)
    as `refused` with sanitized parameters only (ADR-0038 invariant 3)."""

    class _AuditedReadRoute(APIRoute):
        def get_route_handler(self) -> Callable[[Request], Coroutine[object, object, Response]]:
            original_handler = super().get_route_handler()

            async def _handler(request: Request) -> Response:
                try:
                    return await original_handler(request)
                except RequestValidationError:
                    admin = getattr(request.state, "admin_token", None)
                    if request.method == "GET" and isinstance(admin, TokenAuthenticated):
                        route = read_route_path(request)
                        await read_audit.record(
                            token_id=admin.token_id,
                            user_id=admin.user_id,
                            route=route,
                            parameters=extract_read_parameters(
                                request,
                                allowed_query_params=allowed_query_params.get(
                                    route, MappingProxyType({})
                                ),
                                allowed_path_params=allowed_path_params.get(
                                    route, MappingProxyType({})
                                ),
                            ),
                            row_count=None,
                            outcome=AdminApiReadOutcome.REFUSED,
                        )
                    raise

            return _handler

    return _AuditedReadRoute


def token_user(
    authenticator: TokenAuthenticator,
    *,
    required_scope: TokenScope,
    read_audit: AdminApiReadRecorder,
    allowed_query_params: RouteParamSanitizers = MappingProxyType({}),
    allowed_path_params: RouteParamSanitizers = MappingProxyType({}),
) -> Callable[..., Awaitable[TokenAuthenticated]]:
    """The dependency that yields the token's authenticated identity (`user_id`, `token_id`), the
    only `user_id` on these routes. Refused GETs from a known token are recorded in
    `admin_api_reads` before the 401/403 is raised."""

    async def _record_refused_get(request: Request, *, token_id: UUID, user_id: UUID) -> None:
        if request.method != "GET":
            return
        route = read_route_path(request)
        await read_audit.record(
            token_id=token_id,
            user_id=user_id,
            route=route,
            parameters=extract_read_parameters(
                request,
                allowed_query_params=allowed_query_params.get(route, MappingProxyType({})),
                allowed_path_params=allowed_path_params.get(route, MappingProxyType({})),
            ),
            row_count=None,
            outcome=AdminApiReadOutcome.REFUSED,
        )

    async def authenticated(
        request: Request,
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    ) -> TokenAuthenticated:
        if credentials is None:
            raise _not_authenticated()
        outcome = await authenticator.authenticate(
            credentials.credentials, required_scope=required_scope
        )
        match outcome:
            case TokenAuthenticated(user_id=user_id):
                bind_user_id(user_id)
                request.state.admin_token = outcome
                return outcome
            case TokenRejected(user_id=user_id, token_id=token_id):
                if user_id is not None and token_id is not None:
                    await _record_refused_get(request, token_id=token_id, user_id=user_id)
                raise _not_authenticated()
            case TokenNotAdmin(user_id=user_id, token_id=token_id):
                await _record_refused_get(request, token_id=token_id, user_id=user_id)
                raise HTTPException(
                    status.HTTP_403_FORBIDDEN, detail="This token's account can't use the API."
                )
            case TokenScopeDenied(user_id=user_id, token_id=token_id):
                await _record_refused_get(request, token_id=token_id, user_id=user_id)
                raise HTTPException(
                    status.HTTP_403_FORBIDDEN, detail="This token is not allowed on this route."
                )
            case _:  # pragma: no cover -- exhaustive over TokenAuthentication
                assert_never(outcome)

    return authenticated
