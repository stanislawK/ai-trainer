"""What one attempt at a reply is recorded as, and what a stored row may hold (ADR-0039, #812)."""

import asyncio
from collections.abc import Sequence
from datetime import datetime
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from ai_trainer.application.active_plan import ActivePlanReader
from ai_trainer.application.ports.conversation import Routing
from ai_trainer.application.routing_decisions import RoutingDecisionLog, TurnDecisions
from ai_trainer.domain.chat import ChatMessage, ChatRole
from ai_trainer.domain.conversation import Intent
from ai_trainer.domain.field_export import StoredDecision
from ai_trainer.domain.llm_calls import LlmCallOutcome
from ai_trainer.domain.routing_decisions import TOOL_NAMES, RoutingDecision
from ai_trainer.domain.sports.registry import default_sport_registry
from tests.chat_support import FROZEN_NOW
from tests.mcp_support import knowledge_server
from tests.plan_support import FixedPlans


async def test_tool_names_match_the_registered_tools() -> None:
    """A tool added to the server without its name here would go unrecorded."""
    plans = ActivePlanReader(FixedPlans({}), default_sport_registry())
    registered = {tool.name for tool in await knowledge_server(plans=plans).list_tools()}

    assert set(TOOL_NAMES) == registered


@pytest.mark.parametrize(
    "values",
    [
        {"stage": "router", "stage_outcome": "completed"},
        {"stage": "router", "stage_outcome": "failed", "intent_kind": "chitchat"},
        {
            "stage": "router",
            "stage_outcome": "completed",
            "intent_kind": "chitchat",
            "sport": "gym",
        },
        {"stage": "tool", "stage_outcome": "failed"},
        {"stage": "tool", "stage_outcome": "skipped", "tool_name": "query_sessions"},
        {"stage": "safety", "stage_outcome": "completed", "safety_result": "my knee hurts"},
        {"stage": "safety", "stage_outcome": "skipped", "message": "my knee hurts"},
    ],
    ids=[
        "completed-without-its-value",
        "failed-with-a-value",
        "sport-without-a-log",
        "failed-tool-without-its-name",
        "skipped-tool-with-a-name",
        "free-text",
        "unknown-column",
    ],
)
def test_a_decision_refuses_values_that_do_not_fit_its_stage(values: dict[str, str]) -> None:
    with pytest.raises(ValidationError):
        RoutingDecision.model_validate(values)


def _routed(*intents: Intent, outcome: LlmCallOutcome = LlmCallOutcome.SUCCESS) -> Routing:
    return Routing(intents=list(intents), outcome=outcome)


def test_a_router_that_gave_no_intent_is_a_failed_stage() -> None:
    decisions = TurnDecisions(sports=default_sport_registry())

    decisions.router_started()
    decisions.routed(_routed())

    assert decisions.rows()[0] == RoutingDecision(stage="router", stage_outcome="failed")


def test_a_sport_outside_the_registry_is_not_kept() -> None:
    decisions = TurnDecisions(sports=default_sport_registry())

    decisions.router_started()
    decisions.routed(_routed(Intent(kind="log_session", sport="underwater hockey")))

    assert decisions.rows()[0] == RoutingDecision(
        stage="router", stage_outcome="completed", intent_kind="log_session"
    )


def test_tool_calls_keep_their_start_order_and_an_unknown_name_is_dropped() -> None:
    decisions = TurnDecisions()

    slow = decisions.tool_started("search_knowledge")
    decisions.tool_started("a name the model made up")(True)
    decisions.tool_started("query_sessions")(False)
    slow(True)
    decisions.tool_started("cite_sources")

    assert decisions.rows()[2:] == (
        RoutingDecision(
            stage="tool",
            stage_outcome="completed",
            tool_name="search_knowledge",
            tool_outcome="success",
        ),
        RoutingDecision(
            stage="tool",
            stage_outcome="completed",
            tool_name="query_sessions",
            tool_outcome="unsuccessful",
        ),
        RoutingDecision(stage="tool", stage_outcome="failed", tool_name="cite_sources"),
    )


def test_an_account_that_is_not_listed_has_no_rows() -> None:
    decisions = TurnDecisions(keep=False)

    decisions.router_started()
    decisions.routed(_routed(Intent(kind="chitchat")))
    decisions.tool_started("query_sessions")(True)

    assert decisions.rows() == ()


class _StalledRepository:
    """A database that never answers."""

    def __init__(self) -> None:
        self.cancelled = False

    async def sync_accounts(self, user_ids: Sequence[UUID]) -> None:
        raise NotImplementedError

    async def append(
        self,
        user_id: UUID,
        conversation_id: UUID,
        message_id: UUID,
        decisions: Sequence[RoutingDecision],
    ) -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise

    async def list_for_messages(
        self, user_id: UUID, message_ids: Sequence[UUID], *, active_since: datetime, limit: int
    ) -> Sequence[StoredDecision]:
        raise NotImplementedError


async def test_shutdown_gives_up_on_a_write_that_does_not_end() -> None:
    repository, user_id = _StalledRepository(), uuid4()
    log = RoutingDecisionLog(repository, user_ids=[user_id], sports=default_sport_registry())
    message = ChatMessage(
        id=uuid4(),
        conversation_id=uuid4(),
        role=ChatRole.USER,
        text="hi",
        created_at=FROZEN_NOW,
    )
    log.store(user_id, message, log.open(user_id))

    async with asyncio.timeout(5):
        await log.drain(timeout_seconds=0.01)

    assert repository.cancelled
