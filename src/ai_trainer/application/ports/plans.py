from datetime import datetime
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from ai_trainer.application.ports.llm_gateway import LlmGatewayResult
from ai_trainer.domain.plan_workouts import PlanBrief, PlanContent
from ai_trainer.domain.plans import (
    NewPlanDraft,
    PlanAction,
    PlanDraft,
    PlanVersion,
    TrainingPlan,
)


class ActivePlansPort(Protocol):
    """The one read a question about the plan needs (ADR-0043, #1087)."""

    async def active_plan(self, user_id: UUID, sport_id: str) -> TrainingPlan | None: ...


class PlansRepositoryPort(ActivePlansPort, Protocol):
    """Plans and their drafts (ADR-0043). Every method is user-scoped: another athlete's plan
    raises `PlanNotFoundError`, and their draft `PlanDraftNotFoundError`. A refused change
    leaves every row as it was."""

    async def current_plans(self, user_id: UUID) -> list[TrainingPlan]:
        """Active and paused plans for `user_id`, excluding archived."""
        ...

    async def save_draft(self, user_id: UUID, draft: NewPlanDraft, *, when: datetime) -> PlanDraft:
        """A pending draft. `PlanNotFoundError` when its base isn't a plan in this sport."""
        ...

    async def get_draft(self, user_id: UUID, draft_id: UUID) -> PlanDraft: ...

    async def discard_draft(self, user_id: UUID, draft_id: UUID) -> PlanDraft:
        """`PlanDraftResolvedError` when it was confirmed or discarded before."""
        ...

    async def confirm_draft(self, user_id: UUID, draft_id: UUID, *, when: datetime) -> TrainingPlan:
        """Makes the draft the sport's active plan, and archives the version it changes. Raises
        `PlanDraftResolvedError`, `ActivePlanExistsError` for a new plan beside an active one,
        `StalePlanDraftError` when the base has changed, or `InvalidPlanTransitionError` when it
        is paused."""
        ...

    async def history(self, user_id: UUID, plan_id: UUID) -> list[PlanVersion]:
        """The plan and every version before it, newest first (B11)."""
        ...

    async def change_status(
        self, user_id: UUID, plan_id: UUID, action: PlanAction, *, when: datetime
    ) -> TrainingPlan:
        """Raises `InvalidPlanTransitionError`, or `ActivePlanExistsError` for a resume while
        another plan in the sport is active."""
        ...


class PlanDaySpendPort(Protocol):
    """What plan calls cost across every athlete, for `PLAN_GENERATION_DAILY_CAP_USD` (ADR-0043
    *Decision* 3). It returns one sum and no user data."""

    async def spent_between(self, start: datetime, end: datetime) -> Decimal:
        """The cost of every plan call created in `[start, end)`; one with no cost adds zero."""
        ...


class PlanWriterPort(Protocol):
    """Writes a plan's content with one model call (ADR-0043 *Decision* 2)."""

    async def write(self, *, user_id: UUID, brief: PlanBrief) -> LlmGatewayResult[PlanContent]:
        """Never raises for a model or provider failure (ADR-0007). `user_id` is only the call's
        acting user (ADR-0018)."""
        ...
