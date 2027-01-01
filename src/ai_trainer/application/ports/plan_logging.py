"""Port for workout detail reads, difficulty feedback, and manual session linking (ADR-0043)."""

from collections.abc import Sequence
from datetime import date
from typing import Protocol
from uuid import UUID

from ai_trainer.domain.plans import (
    DifficultyFeedback,
    LinkableSession,
    PlanSession,
    PlanSessionDetail,
)


class PlanLoggingRepositoryPort(Protocol):
    """User-scoped persistence for planned workout logging and manual linking (ADR-0043). Every
    method takes `user_id` from the authenticated session; cross-user IDs raise not-found."""

    async def get_session_detail(self, user_id: UUID, plan_session_id: UUID) -> PlanSessionDetail:
        """Loads `plan_session_id` with its plan context and linked saved session if any.
        Raises `PlanSessionNotFoundError` when missing or belonging to another athlete."""
        ...

    async def set_difficulty_feedback(
        self,
        user_id: UUID,
        plan_session_id: UUID,
        difficulty: DifficultyFeedback | None,
    ) -> PlanSession:
        """Saves or clears optional difficulty feedback on `plan_session_id` without altering any
        other planned field. Raises `PlanSessionNotFoundError` when missing or cross-user."""
        ...

    async def list_linkable_sessions(
        self,
        user_id: UUID,
        *,
        sport_id: str,
        since: date,
        limit: int = 10,
    ) -> Sequence[LinkableSession]:
        """Returns the athlete's own recent unlinked (`plan_session_id IS NULL`) saved sessions
        in `sport_id` on or after `since`, newest first."""
        ...

    async def link_session(
        self,
        user_id: UUID,
        plan_session_id: UUID,
        training_session_id: UUID,
    ) -> PlanSessionDetail:
        """In one transaction, links `training_session_id` to `plan_session_id` and marks the
        planned session `completed`. Both rows must belong to `user_id` and share `sport_id`.
        Raises `PlanSessionNotFoundError` or `SessionNotFoundError` on missing, cross-user, or
        wrong-sport IDs."""
        ...
