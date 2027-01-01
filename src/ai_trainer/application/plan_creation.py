"""Creating a training plan from as little as the athlete has to say (ADR-0043, PRD 0019 B11, B57,
B60, #1081). Chat, Settings and the starter card share it: each call gives the next step, which is
a question, a draft to confirm, or a failure that carries every input back."""

from collections.abc import Collection
from contextlib import suppress
from datetime import date
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict

from ai_trainer.application.plan_facts import PlanFacts
from ai_trainer.application.plan_generation import (
    PlanGenerator,
    PlanRequest,
    PlansNotSupportedError,
)
from ai_trainer.application.plan_questions import PlanQuestion, PlanQuestions, typed_answer
from ai_trainer.application.ports.clock import ClockPort
from ai_trainer.application.ports.plans import PlansRepositoryPort
from ai_trainer.domain.clarification import PlanPurpose
from ai_trainer.domain.plan_inputs import (
    PlanAssumption,
    PlanAssumptionKey,
    PlanInputChanges,
    PlanInputs,
)
from ai_trainer.domain.plans import (
    NewPlanDraft,
    PlanAssumptionsNotConfirmedError,
    PlanBase,
    PlanCapScope,
    PlanDailyCapReachedError,
    PlanDraft,
    PlanDraftNotFoundError,
    PlanDraftOutdatedError,
    PlanDraftResolvedError,
    PlanSpendError,
    PlanVersion,
    TrainingPlan,
)
from ai_trainer.domain.report import SportSchedule
from ai_trainer.domain.sports.registry import SportRegistry
from ai_trainer.domain.users import User


class PlanPreview(BaseModel):
    """A saved draft to confirm. `assumptions` are what the athlete must accept or edit, and
    `replaces` the active plan it would end, which the preview names (B11, F28)."""

    model_config = ConfigDict(frozen=True)

    draft: PlanDraft
    assumptions: tuple[PlanAssumption, ...]
    replaces: PlanVersion | None


class PlanNotCreated(BaseModel):
    """No plan, and nothing saved. The caller keeps `inputs` on its retry, which needs no typing
    (B60)."""

    model_config = ConfigDict(frozen=True)

    code: Literal["daily_cap_reached", "provider_credit_exhausted", "temporary_error"]
    scope: PlanCapScope | None = None
    inputs: PlanInputs


type PlanStep = PlanQuestion | PlanPreview | PlanNotCreated


class PlanCreation:
    def __init__(
        self,
        *,
        sports: SportRegistry,
        facts: PlanFacts,
        questions: PlanQuestions,
        generator: PlanGenerator,
        plans: PlansRepositoryPort,
        clock: ClockPort,
    ) -> None:
        self._sports = sports
        self._facts = facts
        self._questions = questions
        self._generator = generator
        self._plans = plans
        self._clock = clock

    async def start(
        self,
        user: User,
        sport_id: str,
        *,
        text: str | None = None,
        inputs: PlanInputs | None = None,
        answering: PlanPurpose | None = None,
    ) -> PlanStep:
        """The first step for a request, or the next one for the `inputs` a question or a failure
        gave back. `answering` is the card that `text` was typed on, so that a bare "45" isn't
        asked again. With `inputs` the profile isn't read again, and an earlier text only where its
        read failed. Raises `PlansNotSupportedError` before anything is read, and
        `ScheduleDateError` for a first day that has passed."""
        if self._sports.get(sport_id).plan is None:
            raise PlansNotSupportedError(sport_id)
        today = self._today(user)
        known = inputs or await self._facts.confirmed(user.id, sport_id, today=today)
        read = await self._facts.read(user, known, text, today=today)
        if text is not None and answering is not None and read.missing() == answering:
            read = read.changed(typed_answer(answering, text, nothing_read=read == known))
        return await self._next(user, read)

    async def answer(
        self, user: User, inputs: PlanInputs, purpose: PlanPurpose, option_id: str
    ) -> PlanStep:
        """A tapped option. Typed text goes to `start` instead, with the card's
        inputs and purpose. Raises
        `UnknownOptionError` for an option the card never offered."""
        # Checked before anything is read.
        self._questions.answered(inputs, purpose, option_id)
        known = await self._reread(user, inputs)
        return await self._next(user, self._questions.answered(known, purpose, option_id))

    async def revise(self, user: User, draft_id: UUID, changes: PlanInputChanges) -> PlanStep:
        """A new draft from the edited inputs. The old one is discarded once the new one is saved,
        here or after the question or the failure this gives instead, whose inputs name it."""
        _, inputs = await self._pending(user, draft_id)
        inputs.changed(changes)
        known = await self._reread(user, inputs)
        edited = known.changed(changes)
        return await self._next(user, edited.model_copy(update={"replaces_draft_id": draft_id}))

    async def confirm(
        self, user: User, draft_id: UUID, accepted: Collection[PlanAssumptionKey]
    ) -> TrainingPlan:
        """Makes the draft the active plan. `accepted` names every assumption the preview showed,
        or `PlanAssumptionsNotConfirmedError`: unknown limits never pass unseen (B57)."""
        draft, inputs = await self._pending(user, draft_id)
        if set(accepted) != {assumption.key for assumption in _assumptions(draft, inputs)}:
            raise PlanAssumptionsNotConfirmedError
        if draft.proposal.start_date < self._today(user):
            raise PlanDraftOutdatedError
        return await self._plans.confirm_draft(user.id, draft_id, when=self._clock.now())

    async def _reread(self, user: User, inputs: PlanInputs) -> PlanInputs:
        """Reads again what an earlier read failed on, before the athlete's own value goes on top,
        so the rest of that text isn't lost."""
        return await self._facts.read(user, inputs, None, today=self._today(user))

    def _today(self, user: User) -> date:
        return self._clock.now().astimezone(ZoneInfo(user.timezone)).date()

    async def _pending(self, user: User, draft_id: UUID) -> tuple[PlanDraft, PlanInputs]:
        """The athlete's own open draft that this flow made, checked before anything is spent."""
        draft = await self._plans.get_draft(user.id, draft_id)
        if draft.proposal.inputs is None:
            raise PlanDraftNotFoundError
        if draft.status != "pending":
            raise PlanDraftResolvedError
        return draft, draft.proposal.inputs

    async def _next(self, user: User, inputs: PlanInputs) -> PlanStep:
        today = self._today(user)
        if (purpose := inputs.missing()) is not None:
            return await self._questions.ask(user.id, inputs, purpose, today=today)
        try:
            proposal = await self._generator.generate(_request(user, inputs, today))
        except PlanSpendError as error:
            scope = error.scope if isinstance(error, PlanDailyCapReachedError) else None
            return PlanNotCreated(code=error.code, scope=scope, inputs=inputs)
        # Read after the slow call, so the draft is based on the plan as it is now.
        active = await self._plans.active_plan(user.id, inputs.sport_id)
        kept = inputs.model_copy(update={"replaces_draft_id": None})
        draft = await self._plans.save_draft(
            user.id,
            NewPlanDraft(
                sport_id=inputs.sport_id,
                kind="replace" if active else "create",
                base=PlanBase(plan_id=active.id, version=active.version) if active else None,
                proposal=proposal.model_copy(update={"inputs": kept}),
            ),
            when=self._clock.now(),
        )
        if inputs.replaces_draft_id is not None:
            # Confirmed, discarded or not this athlete's: the new draft stands on its own.
            with suppress(PlanDraftResolvedError, PlanDraftNotFoundError):
                await self._plans.discard_draft(user.id, inputs.replaces_draft_id)
        return PlanPreview(draft=draft, assumptions=_assumptions(draft, inputs), replaces=active)


def _assumptions(draft: PlanDraft, inputs: PlanInputs) -> tuple[PlanAssumption, ...]:
    plan = draft.proposal
    return inputs.assumptions(weeks_count=plan.weeks_count, start_date=plan.start_date)


def _request(user: User, inputs: PlanInputs, today: date) -> PlanRequest:
    first_day = inputs.first_day(today)
    return PlanRequest(
        user_id=user.id,
        timezone=user.timezone,
        sport_id=inputs.sport_id,
        # Never blank here: `missing` asks for both first.
        goal_text=inputs.goal_text or "",
        goal_target_date=inputs.goal_target_date,
        level=inputs.level or "",
        limits=inputs.limits_to_plan_for(),
        equipment=inputs.equipment,
        start_date=first_day,
        weeks_count=inputs.length(first_day),
        schedule=SportSchedule(
            sessions_per_week=inputs.sessions_per_week,
            session_minutes=inputs.session_minutes,
            preferred_days=inputs.preferred_days,
        ),
    )
