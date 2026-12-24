"""The self-chat export route for `field:read` admin tokens (ADR-0038, #805, #806, #813)."""

from collections.abc import Mapping
from datetime import date, datetime
from types import MappingProxyType
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, BeforeValidator, ConfigDict, JsonValue

from ai_trainer.application.admin_api_reads import AdminApiReadRecorder
from ai_trainer.application.admin_tokens import TokenAuthenticated, TokenAuthenticator
from ai_trainer.application.field_export import FieldExport
from ai_trainer.domain.admin_api_reads import AdminApiReadOutcome
from ai_trainer.domain.admin_tokens import TokenScope
from ai_trainer.domain.chat import ChatRole
from ai_trainer.domain.conversation import IntentKind
from ai_trainer.domain.routing_decisions import SafetyResult, ToolName
from ai_trainer.web.api.auth import (
    ParamSanitizer,
    audited_read_route_class,
    extract_read_parameters,
    read_route_path,
    refuse_token_in_query,
    token_user,
)
from ai_trainer.web.api.paths import FIELD_API_PREFIX


def _calendar_date(value: str) -> date:
    """`YYYY-MM-DD` only; Pydantic's own reading also takes a timestamp or a midnight."""
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError("must be a date as YYYY-MM-DD")
    return parsed


def _sanitize_calendar_date(value: str) -> str | None:
    """Keep only a valid date in `admin_api_reads.parameters`."""
    try:
        return _calendar_date(value).isoformat()
    except ValueError:
        return None


FIELD_CHATS_QUERY_SANITIZERS: Mapping[str, ParamSanitizer] = MappingProxyType(
    {"since": _sanitize_calendar_date}
)


class ApiFieldDraft(BaseModel):
    """`confirmed_payload` is the draft as the athlete confirmed it, `null` without a saved
    session; `proposed_payload` is `null` for a draft made before the proposal was kept, and
    for an imported ride."""

    model_config = ConfigDict(from_attributes=True)

    proposed_payload: dict[str, JsonValue] | None
    confirmed_payload: dict[str, JsonValue] | None
    edited: bool
    discarded: bool


class ApiFieldIntent(BaseModel):
    """`sport` is `null` when the router gave none, or when the athlete was asked to pick."""

    model_config = ConfigDict(from_attributes=True)

    kind: IntentKind
    sport: str | None


class ApiFieldTurn(BaseModel):
    """A reply's `intents`, `safety_result` and `tool_names` are the routing decision of the
    message it answers (ADR-0039), all `null` when none is stored; on the athlete's own turn they
    are always `null`. An empty list is a stored decision whose step gave nothing."""

    model_config = ConfigDict(from_attributes=True)

    role: ChatRole
    text: str
    sports: list[str]
    template_id: str | None
    template_version: int | None
    created_at: datetime
    drafts: list[ApiFieldDraft]
    intents: list[ApiFieldIntent] | None
    safety_result: SafetyResult | None
    tool_names: list[ToolName] | None


class ApiFieldConversation(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    started_at: datetime
    last_message_at: datetime
    turns: list[ApiFieldTurn]


class ApiFieldChats(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    conversations: list[ApiFieldConversation]
    truncated: bool


def build_field_api_router(
    *,
    authenticator: TokenAuthenticator,
    export: FieldExport,
    read_audit: AdminApiReadRecorder,
) -> APIRouter:
    allowed_query_params = {f"{FIELD_API_PREFIX}/chats": FIELD_CHATS_QUERY_SANITIZERS}
    current_owner = token_user(
        authenticator,
        required_scope=TokenScope.FIELD_READ,
        read_audit=read_audit,
        allowed_query_params=allowed_query_params,
    )
    router = APIRouter(
        prefix=FIELD_API_PREFIX,
        tags=["field-api"],
        dependencies=[Depends(refuse_token_in_query), Depends(current_owner)],
        route_class=audited_read_route_class(
            read_audit=read_audit, allowed_query_params=allowed_query_params
        ),
    )

    @router.get("/chats")
    async def chats(
        request: Request,
        response: Response,
        owner: Annotated[TokenAuthenticated, Depends(current_owner)],
        since: Annotated[
            date,
            BeforeValidator(_calendar_date),
            Query(description="First day of activity to export, from 00:00 UTC (YYYY-MM-DD)."),
        ],
    ) -> ApiFieldChats:
        """The token owner's own conversations active since a date, and the drafts made from
        them, with emails, phone numbers and their name replaced. Empty unless
        `FIELD_EXPORT_USER_IDS` lists them. Each reply also has the stored routing decision of
        the message it answers, as `intents`, `safety_result` and `tool_names`, when
        `ROUTING_DECISION_USER_IDS` lists the owner too."""
        result = ApiFieldChats.model_validate(await export.chats(owner.user_id, since=since))
        await read_audit.record(
            token_id=owner.token_id,
            user_id=owner.user_id,
            route=read_route_path(request),
            parameters=extract_read_parameters(
                request, allowed_query_params=FIELD_CHATS_QUERY_SANITIZERS
            ),
            row_count=len(result.conversations),
            outcome=AdminApiReadOutcome.OK,
        )
        response.headers["Cache-Control"] = "no-store"
        return result

    return router
