"""Self-chat export (ADR-0038) and routing decision (ADR-0039) settings, kept apart from
`settings_values.py` so both stay within the module size rule (ADR-0003). Nothing here reads the
environment."""

from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, BeforeValidator
from pydantic_settings import NoDecode

from ai_trainer.settings_values import split_comma_separated


class FieldExportSettings(BaseModel):
    """Who may export their own chats through `/api/admin/field/chats` (ADR-0038, #805)."""

    # `users.id` values. Nobody by default; a token owner not listed gets an empty export.
    field_export_user_ids: Annotated[
        list[UUID], NoDecode, BeforeValidator(split_comma_separated)
    ] = []


class RoutingDecisionSettings(BaseModel):
    """Whose routing decisions are stored (ADR-0039, #812)."""

    # `users.id` values. Nobody by default; removing one deletes its stored decisions at the next
    # start.
    routing_decision_user_ids: Annotated[
        list[UUID], NoDecode, BeforeValidator(split_comma_separated)
    ] = []
