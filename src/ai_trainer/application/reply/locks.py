"""In-process turn locking so two concurrent requests for one message run a single reply turn
(ADR-0029 invariant 1, #825)."""

import asyncio
from dataclasses import dataclass, field
from typing import TYPE_CHECKING
from uuid import UUID

from ai_trainer.domain.llm_calls import LlmCallOutcome

if TYPE_CHECKING:
    from ai_trainer.application.reply.shared import ReplyDone, ReplyFailed


@dataclass(slots=True)
class InFlightTurn:
    """In-process coordination state for one message's active reply turn (ADR-0029, #825)."""

    done: asyncio.Event = field(default_factory=asyncio.Event)
    failure: ReplyFailed | None = None
    # Holds no reply when an exercise card's recovery found its draft confirmed (#1027).
    pending_save: asyncio.Future[ReplyDone] | asyncio.Future[ReplyDone | None] | None = None
    released: bool = False


class ReplyTurnLocks:
    """Holds one active reply turn per `(user_id, message_id)` inside the single web process
    (ADR-0029 invariant 1, #825). Waiters observe the leader's outcome or re-check saved replies."""

    def __init__(self) -> None:
        self._active: dict[tuple[UUID, UUID], InFlightTurn] = {}

    def acquire(self, user_id: UUID, message_id: UUID) -> tuple[InFlightTurn, bool]:
        key = (user_id, message_id)
        existing = self._active.get(key)
        if existing is not None:
            return existing, False
        turn = InFlightTurn()
        self._active[key] = turn
        return turn, True

    def finish(
        self,
        user_id: UUID,
        message_id: UUID,
        turn: InFlightTurn,
        *,
        failure: ReplyFailed | None = None,
    ) -> None:
        if failure is not None:
            turn.failure = failure
        key = (user_id, message_id)
        pending = turn.pending_save
        if pending is not None and not pending.done():
            from ai_trainer.application.reply.shared import ReplyFailed

            def _on_saved(
                done_task: asyncio.Future[ReplyDone] | asyncio.Future[ReplyDone | None],
            ) -> None:
                if not done_task.cancelled() and done_task.exception() is not None:
                    turn.failure = ReplyFailed(outcome=LlmCallOutcome.ERROR)
                self._release(key, turn)

            pending.add_done_callback(_on_saved)
            return
        self._release(key, turn)

    def _release(self, key: tuple[UUID, UUID], turn: InFlightTurn) -> None:
        turn.released = True
        if self._active.get(key) is turn:
            del self._active[key]
        turn.done.set()
