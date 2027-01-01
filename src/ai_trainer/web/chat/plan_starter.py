"""Optional starter-plan card and inline HTMX flow in the first empty chat after onboarding
(PRD 0019 F29, ADR-0043, ticket #1086): eligibility check and four CSRF-protected, session-scoped
POST routes driving `PlanCreation`. All user-facing copy lives in templates (G5)."""

from typing import assert_never

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ai_trainer.application.plan_creation import (
    PlanCreation,
    PlanNotCreated,
    PlanPreview,
    PlanStep,
)
from ai_trainer.application.plan_generation import PlansNotSupportedError
from ai_trainer.application.plan_questions import PlanQuestion
from ai_trainer.application.ports.plans import PlansRepositoryPort
from ai_trainer.domain.clarification import PlanPurpose, UnknownOptionError
from ai_trainer.domain.plan_inputs import PlanAssumptionKey, PlanInputs
from ai_trainer.domain.plan_scheduler import ScheduleDateError
from ai_trainer.domain.plans import (
    ActivePlanExistsError,
    InvalidPlanTransitionError,
    PlanAssumptionsNotConfirmedError,
    PlanDraftNotFoundError,
    PlanDraftOutdatedError,
    PlanDraftResolvedError,
    StalePlanDraftError,
)
from ai_trainer.domain.users import User
from ai_trainer.web.chat.context import CONFLICT, NOT_FOUND, UNPROCESSABLE, ChatContext, parse_id

_CONFLICT_ERRORS = (
    PlanDraftResolvedError,
    PlanDraftOutdatedError,
    ActivePlanExistsError,
    StalePlanDraftError,
    InvalidPlanTransitionError,
)


class _StartForm(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    sport_id: str = Field(min_length=1)
    inputs_json: str | None = None


class _AnswerForm(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    inputs_json: str = Field(min_length=1)
    purpose: PlanPurpose
    option_id: str = Field(min_length=1)


class _ConfirmForm(BaseModel):
    accepted: tuple[PlanAssumptionKey, ...] = ()


async def starter_plan_sport(
    ctx: ChatContext,
    user: User,
    *,
    has_history: bool,
    has_conversations: bool,
) -> str | None:
    """The athlete's first plan-supported sport when the optional starter-plan card should show:
    confirmed onboarding, first empty chat (no history or conversations), plans wired, and no
    active plan in any of the athlete's plan-supported sports (PRD 0019 F29)."""
    if (
        user.onboarded_at is None
        or has_history
        or has_conversations
        or ctx.plans is None
        or ctx.plan_creation is None
    ):
        return None
    supported = [
        sport_id
        for sport_id in await ctx.athlete_sports(user)
        if ctx.sports.get(sport_id).plan is not None
    ]
    if not supported:
        return None
    for sport_id in supported:
        if await ctx.plans.active_plan(user.id, sport_id) is not None:
            return None
    return supported[0]


def _step_context(step: PlanStep) -> dict[str, object]:
    if isinstance(step, PlanQuestion):
        return {
            "step_kind": "question",
            "question": step,
            "inputs_json": step.inputs.model_dump_json(),
        }
    if isinstance(step, PlanPreview):
        week1 = tuple(
            session for session in step.draft.proposal.sessions if session.week_number == 1
        )
        return {
            "step_kind": "preview",
            "preview": step,
            "week1_sessions": week1,
            "inputs_json": (
                step.draft.proposal.inputs.model_dump_json()
                if step.draft.proposal.inputs is not None
                else ""
            ),
        }
    if isinstance(step, PlanNotCreated):
        return {
            "step_kind": "error",
            "failure": step,
            "inputs_json": step.inputs.model_dump_json(),
        }
    assert_never(step)  # pragma: no cover -- unreachable: mypy checks PlanStep exhaustively


def _form_str(value: object) -> str:
    return value if isinstance(value, str) else ""


class _PlanStarterRoutes:
    def __init__(self, ctx: ChatContext) -> None:
        self._ctx = ctx

    def _services(self) -> tuple[PlanCreation, PlansRepositoryPort]:
        if self._ctx.plan_creation is None or self._ctx.plans is None:
            raise HTTPException(status_code=NOT_FOUND)
        return self._ctx.plan_creation, self._ctx.plans

    async def start(self, request: Request) -> HTMLResponse:
        plan_creation, _ = self._services()
        user: User = request.state.user
        form = await request.form()
        raw_inputs = _form_str(form.get("inputs_json", "")).strip() or None
        try:
            parsed = _StartForm(
                sport_id=_form_str(form.get("sport_id", "")),
                inputs_json=raw_inputs,
            )
            inputs = (
                PlanInputs.model_validate_json(parsed.inputs_json)
                if parsed.inputs_json is not None
                else None
            )
        except ValidationError:
            raise HTTPException(status_code=UNPROCESSABLE) from None
        if parsed.sport_id not in await self._ctx.athlete_sports(user):
            raise HTTPException(status_code=UNPROCESSABLE)
        if inputs is not None and inputs.sport_id != parsed.sport_id:
            raise HTTPException(status_code=UNPROCESSABLE)
        try:
            step = await plan_creation.start(user, parsed.sport_id, inputs=inputs)
        except PlansNotSupportedError, ScheduleDateError:
            raise HTTPException(status_code=UNPROCESSABLE) from None
        return self._ctx.templates.TemplateResponse(
            request, "partials/chat/plan_starter_step.html", _step_context(step)
        )

    async def answer(self, request: Request) -> HTMLResponse:
        plan_creation, _ = self._services()
        user: User = request.state.user
        form = await request.form()
        try:
            parsed = _AnswerForm(
                inputs_json=_form_str(form.get("inputs_json", "")),
                purpose=_form_str(form.get("purpose", "")),  # type: ignore[arg-type]  # validated by Pydantic
                option_id=_form_str(form.get("option_id", "")),
            )
            inputs = PlanInputs.model_validate_json(parsed.inputs_json)
        except ValidationError:
            raise HTTPException(status_code=UNPROCESSABLE) from None
        if inputs.sport_id not in await self._ctx.athlete_sports(user):
            raise HTTPException(status_code=UNPROCESSABLE)
        try:
            step = await plan_creation.answer(user, inputs, parsed.purpose, parsed.option_id)
        except UnknownOptionError, PlansNotSupportedError, ScheduleDateError, ValidationError:
            raise HTTPException(status_code=UNPROCESSABLE) from None
        return self._ctx.templates.TemplateResponse(
            request, "partials/chat/plan_starter_step.html", _step_context(step)
        )

    async def confirm(self, request: Request, draft_id: str) -> HTMLResponse:
        plan_creation, _ = self._services()
        user: User = request.state.user
        draft_uuid = parse_id(draft_id)
        form = await request.form()
        raw_accepted = tuple(value for value in form.getlist("accepted") if isinstance(value, str))
        try:
            parsed = _ConfirmForm(accepted=raw_accepted)  # type: ignore[arg-type]  # validated by Pydantic
        except ValidationError:
            raise HTTPException(status_code=UNPROCESSABLE) from None
        try:
            plan = await plan_creation.confirm(user, draft_uuid, parsed.accepted)
        except PlanDraftNotFoundError:
            raise HTTPException(status_code=NOT_FOUND) from None
        except PlanAssumptionsNotConfirmedError:
            raise HTTPException(status_code=UNPROCESSABLE) from None
        except _CONFLICT_ERRORS:
            raise HTTPException(status_code=CONFLICT) from None
        return self._ctx.templates.TemplateResponse(
            request, "partials/chat/plan_starter_confirmed.html", {"plan": plan}
        )

    async def discard(self, request: Request, draft_id: str) -> HTMLResponse:
        _, plans = self._services()
        user: User = request.state.user
        draft_uuid = parse_id(draft_id)
        try:
            draft = await plans.discard_draft(user.id, draft_uuid)
        except PlanDraftNotFoundError:
            raise HTTPException(status_code=NOT_FOUND) from None
        except PlanDraftResolvedError:
            raise HTTPException(status_code=CONFLICT) from None
        return self._ctx.templates.TemplateResponse(
            request,
            "partials/chat/plan_starter_step.html",
            {"step_kind": "discarded", "draft_id": draft.id},
        )


def build_plan_starter_router(ctx: ChatContext) -> APIRouter:
    router = APIRouter()
    routes = _PlanStarterRoutes(ctx)
    router.post("/chat/starter-plan/start", response_class=HTMLResponse)(routes.start)
    router.post("/chat/starter-plan/answer", response_class=HTMLResponse)(routes.answer)
    router.post("/chat/starter-plan/{draft_id}/confirm", response_class=HTMLResponse)(
        routes.confirm
    )
    router.post("/chat/starter-plan/{draft_id}/discard", response_class=HTMLResponse)(
        routes.discard
    )
    return router
