"""Capture of what one reply turn decided, for allow-listed accounts (ADR-0039). It only
watches: the router, the safety screen and the tools run as they would without it, and a write
that fails never reaches the reply."""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from uuid import UUID

from ai_trainer.application.ports.conversation import Routing
from ai_trainer.application.ports.routing_decisions import RoutingDecisionRepositoryPort
from ai_trainer.domain.chat import ChatMessage
from ai_trainer.domain.conversation import LOG_KIND, Intent
from ai_trainer.domain.llm_calls import LlmCallOutcome
from ai_trainer.domain.routing_decisions import TOOL_NAMES, RoutingDecision, ToolName
from ai_trainer.domain.sports.registry import SportRegistry

logger = logging.getLogger(__name__)

# Within the 15 s the production container has to clean up in (`stop_grace_period`).
DRAIN_SECONDS = 5.0


class TurnDecisions:
    """One attempt at a reply, as it happens. A stage noted as started counts as failed until
    its result is noted, so one cut off needs no event of its own."""

    def __init__(self, *, keep: bool = True, sports: SportRegistry | None = None) -> None:
        self._keep = keep
        self._sports = frozenset(plugin.id for plugin in sports.all()) if sports else frozenset()
        self._router = [RoutingDecision(stage="router", stage_outcome="skipped")]
        self._safety = RoutingDecision(stage="safety", stage_outcome="skipped")
        self._tools: list[RoutingDecision] = []

    def router_started(self) -> None:
        self._router = [RoutingDecision(stage="router", stage_outcome="failed")]

    def routed(self, routing: Routing) -> None:
        """What the router returned, before anything is added to it or changed."""
        if routing.outcome is not LlmCallOutcome.SUCCESS or not routing.intents:
            return
        # The sport the intent carries then only stands in for the athlete's pick (B23).
        decided = not routing.sport_choice
        self._router = [
            RoutingDecision(
                stage="router",
                stage_outcome="completed",
                intent_kind=intent.kind,
                sport=self._sport_of(intent) if decided else None,
            )
            for intent in routing.intents
        ]

    def _sport_of(self, intent: Intent) -> str | None:
        return intent.sport if intent.kind == LOG_KIND and intent.sport in self._sports else None

    def safety_started(self) -> None:
        self._safety = RoutingDecision(stage="safety", stage_outcome="failed")

    def screened(self, pain: bool | None) -> None:
        """`None` is a screen that timed out or failed."""
        if pain is not None:
            self._safety = RoutingDecision(
                stage="safety",
                stage_outcome="completed",
                safety_result="pain" if pain else "no_pain",
            )

    def tool_started(self, name: str) -> Callable[[bool], None]:
        """Notes the call, in the order calls start; the result is called with the tool's
        `success` once it answered. A name that is no registered tool's is not kept."""
        registered: ToolName | None = next((tool for tool in TOOL_NAMES if tool == name), None)
        if registered is None:
            return lambda success: None
        call = len(self._tools)
        self._tools.append(
            RoutingDecision(stage="tool", stage_outcome="failed", tool_name=registered)
        )

        def finished(success: bool) -> None:
            self._tools[call] = RoutingDecision(
                stage="tool",
                stage_outcome="completed",
                tool_name=registered,
                tool_outcome="success" if success else "unsuccessful",
            )

        return finished

    def rows(self) -> tuple[RoutingDecision, ...]:
        """The attempt so far: the router's intents in message order, the screen, the tools."""
        if not self._keep:
            return ()
        tools = self._tools or [RoutingDecision(stage="tool", stage_outcome="skipped")]
        return (*self._router, self._safety, *tools)


class RoutingDecisionLog:
    def __init__(
        self,
        repository: RoutingDecisionRepositoryPort,
        *,
        user_ids: Sequence[UUID],
        sports: SportRegistry,
    ) -> None:
        self._repository = repository
        self._user_ids = tuple(user_ids)
        self._sports = sports
        # Held until they end: the event loop keeps only weak references to its tasks.
        self._writes: set[asyncio.Task[bool]] = set()

    def open(self, user_id: UUID) -> TurnDecisions:
        """The record of one attempt; one with no rows for an account that isn't listed."""
        return TurnDecisions(keep=user_id in self._user_ids, sports=self._sports)

    def store(self, user_id: UUID, message: ChatMessage, decisions: TurnDecisions) -> None:
        """Writes the attempt in a task of its own, so the reply never waits for it."""
        rows = decisions.rows()
        if not rows:
            return
        write = asyncio.create_task(
            self._logged(
                self._repository.append(user_id, message.conversation_id, message.id, rows),
                "routing decisions not stored",
            )
        )
        self._writes.add(write)
        write.add_done_callback(self._writes.discard)

    async def sync_accounts(self) -> bool:
        """Brings the stored accounts in line with the setting; decisions of a removed one go.
        False when it failed, which is logged."""
        return await self._logged(
            self._repository.sync_accounts(self._user_ids), "routing decision accounts not synced"
        )

    async def drain(self, *, timeout_seconds: float = DRAIN_SECONDS) -> None:
        """Waits for the writes under way, at shutdown; one that takes longer is given up."""
        if not self._writes:
            return
        _, late = await asyncio.wait(self._writes, timeout=timeout_seconds)
        for write in late:
            write.cancel()
        await asyncio.gather(*late, return_exceptions=True)

    @staticmethod
    async def _logged(work: Awaitable[None], failure: str) -> bool:
        try:
            await work
        except Exception as exc:
            # The class name only: a driver's message can quote the values it was given.
            logger.warning("%s: %s", failure, type(exc).__name__)
            return False
        return True
