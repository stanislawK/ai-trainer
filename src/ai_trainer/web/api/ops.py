"""Content-free ops summary routes for `ops:read` admin tokens (ADR-0038, #803)."""

from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal
from types import MappingProxyType
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict

from ai_trainer.application.admin_api_reads import AdminApiReadRecorder
from ai_trainer.application.admin_tokens import TokenAuthenticated, TokenAuthenticator
from ai_trainer.application.ops import OpsSummaries
from ai_trainer.domain.admin_api_reads import AdminApiReadOutcome
from ai_trainer.domain.admin_tokens import TokenScope
from ai_trainer.domain.ops import InvalidOpsWindowError
from ai_trainer.web.api.auth import (
    ParamSanitizer,
    audited_read_route_class,
    extract_read_parameters,
    read_route_path,
    refuse_token_in_query,
    token_user,
)
from ai_trainer.web.api.paths import OPS_API_PREFIX


def _sanitize_iso_datetime(value: str) -> str | None:
    """Keep only timezone-aware ISO-8601 timestamps in `admin_api_reads.parameters`."""
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(UTC).isoformat()


OPS_WINDOW_QUERY_SANITIZERS: Mapping[str, ParamSanitizer] = MappingProxyType(
    {
        "since": _sanitize_iso_datetime,
        "until": _sanitize_iso_datetime,
    }
)


class ApiOpsVersion(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    app_version: str
    schema_head: str | None


class ApiOpsLlmCallGroup(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    template_id: str
    model: str
    outcome: str
    count: int
    total_cost: Decimal
    null_cost_count: int
    avg_latency_ms: float
    max_latency_ms: int


class ApiOpsLlmCalls(BaseModel):
    window_start: datetime
    window_end: datetime
    groups: list[ApiOpsLlmCallGroup]
    truncated: bool


class ApiOpsFeedbackKindCount(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    kind: str
    count: int


class ApiOpsFeedback(BaseModel):
    window_start: datetime
    window_end: datetime
    counts: list[ApiOpsFeedbackKindCount]
    truncated: bool


def build_ops_api_router(
    *,
    authenticator: TokenAuthenticator,
    ops: OpsSummaries,
    read_audit: AdminApiReadRecorder,
) -> APIRouter:
    allowed_query_params = {
        f"{OPS_API_PREFIX}/llm-calls": OPS_WINDOW_QUERY_SANITIZERS,
        f"{OPS_API_PREFIX}/feedback": OPS_WINDOW_QUERY_SANITIZERS,
    }
    current_admin = token_user(
        authenticator,
        required_scope=TokenScope.OPS_READ,
        read_audit=read_audit,
        allowed_query_params=allowed_query_params,
    )
    router = APIRouter(
        prefix=OPS_API_PREFIX,
        tags=["ops-api"],
        dependencies=[Depends(refuse_token_in_query), Depends(current_admin)],
        route_class=audited_read_route_class(
            read_audit=read_audit,
            allowed_query_params=allowed_query_params,
        ),
    )

    @router.get("/version")
    async def version(
        request: Request,
        admin: Annotated[TokenAuthenticated, Depends(current_admin)],
    ) -> ApiOpsVersion:
        """Running app version and Alembic schema head."""
        result = ApiOpsVersion.model_validate(await ops.version())
        await read_audit.record(
            token_id=admin.token_id,
            user_id=admin.user_id,
            route=read_route_path(request),
            parameters={},
            row_count=1,
            outcome=AdminApiReadOutcome.OK,
        )
        return result

    @router.get("/llm-calls")
    async def llm_calls(
        request: Request,
        admin: Annotated[TokenAuthenticated, Depends(current_admin)],
        since: Annotated[datetime | None, Query(description="Window start (ISO-8601 UTC).")] = None,
        until: Annotated[datetime | None, Query(description="Window end (ISO-8601 UTC).")] = None,
    ) -> ApiOpsLlmCalls:
        """Aggregate `llm_calls` metrics grouped by template, model, and outcome."""
        route = read_route_path(request)
        parameters = extract_read_parameters(
            request, allowed_query_params=OPS_WINDOW_QUERY_SANITIZERS
        )
        try:
            summary = await ops.llm_calls(since=since, until=until)
        except InvalidOpsWindowError as exc:
            await read_audit.record(
                token_id=admin.token_id,
                user_id=admin.user_id,
                route=route,
                parameters=parameters,
                row_count=None,
                outcome=AdminApiReadOutcome.REFUSED,
            )
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc
        response = ApiOpsLlmCalls(
            window_start=summary.window_start,
            window_end=summary.window_end,
            groups=[ApiOpsLlmCallGroup.model_validate(group) for group in summary.groups],
            truncated=summary.truncated,
        )
        await read_audit.record(
            token_id=admin.token_id,
            user_id=admin.user_id,
            route=route,
            parameters=parameters,
            row_count=len(response.groups),
            outcome=AdminApiReadOutcome.OK,
        )
        return response

    @router.get("/feedback")
    async def feedback(
        request: Request,
        admin: Annotated[TokenAuthenticated, Depends(current_admin)],
        since: Annotated[datetime | None, Query(description="Window start (ISO-8601 UTC).")] = None,
        until: Annotated[datetime | None, Query(description="Window end (ISO-8601 UTC).")] = None,
    ) -> ApiOpsFeedback:
        """Aggregate `feedback_events` counts grouped by kind."""
        route = read_route_path(request)
        parameters = extract_read_parameters(
            request, allowed_query_params=OPS_WINDOW_QUERY_SANITIZERS
        )
        try:
            summary = await ops.feedback(since=since, until=until)
        except InvalidOpsWindowError as exc:
            await read_audit.record(
                token_id=admin.token_id,
                user_id=admin.user_id,
                route=route,
                parameters=parameters,
                row_count=None,
                outcome=AdminApiReadOutcome.REFUSED,
            )
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc
        response = ApiOpsFeedback(
            window_start=summary.window_start,
            window_end=summary.window_end,
            counts=[ApiOpsFeedbackKindCount.model_validate(item) for item in summary.counts],
            truncated=summary.truncated,
        )
        await read_audit.record(
            token_id=admin.token_id,
            user_id=admin.user_id,
            route=route,
            parameters=parameters,
            row_count=len(response.counts),
            outcome=AdminApiReadOutcome.OK,
        )
        return response

    return router
