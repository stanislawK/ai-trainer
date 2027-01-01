"""Settings -> Training plans routes (PRD 0019 B11, F29; ADR-0043; #1085).

Deterministic transitions (Pause, Resume, Archive) call `PlansRepositoryPort.change_status`
directly with zero LLM calls (ADR-0043 invariant 3). Create and Replace delegate to the shared
`PlanCreation` service so preview, explicit assumption confirmation, and 402/spend-cap recovery
match Chat. All user-facing copy lives in `partials/settings/plans.html` (G5).
"""

from dataclasses import dataclass
from datetime import date
from typing import cast
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from pydantic import ValidationError
from starlette.datastructures import FormData
from starlette.templating import Jinja2Templates

from ai_trainer.application.machine_photos import AthleteSportsPort
from ai_trainer.application.plan_creation import PlanCreation, PlanPreview, PlanStep
from ai_trainer.application.plan_generation import PlansNotSupportedError
from ai_trainer.application.ports.clock import ClockPort
from ai_trainer.application.ports.plans import PlansRepositoryPort
from ai_trainer.domain.clarification import PlanPurpose, UnknownOptionError
from ai_trainer.domain.plan_inputs import PlanAssumptionKey, PlanInputChanges, PlanInputs
from ai_trainer.domain.plan_scheduler import ScheduleError
from ai_trainer.domain.plans import (
    ActivePlanExistsError,
    InvalidPlanTransitionError,
    PlanAction,
    PlanAssumptionsNotConfirmedError,
    PlanDraftNotFoundError,
    PlanDraftOutdatedError,
    PlanDraftResolvedError,
    PlanNotFoundError,
    StalePlanDraftError,
)
from ai_trainer.domain.sports.registry import SportRegistry
from ai_trainer.domain.users import User
from ai_trainer.web.settings_plan_views import build_settings_plans_view

_ASSUMPTION_KEYS: frozenset[str] = frozenset({"limits", "equipment", "weeks", "start_date"})
_PLAN_PURPOSES: frozenset[str] = frozenset(
    {"plan_goal", "plan_level", "plan_sessions", "plan_minutes"}
)
_DOMAIN_ERRORS: dict[type[Exception], tuple[str, int]] = {
    PlanNotFoundError: ("not_found", 404),
    PlanDraftNotFoundError: ("draft_not_found", 404),
    InvalidPlanTransitionError: ("invalid_transition", 422),
    ActivePlanExistsError: ("active_plan_exists", 422),
    StalePlanDraftError: ("stale_draft", 422),
    PlanDraftResolvedError: ("draft_resolved", 422),
    PlanDraftOutdatedError: ("draft_outdated", 422),
    PlansNotSupportedError: ("plans_not_supported", 422),
}


def _field(form: FormData, name: str) -> str | None:
    raw = form.get(name)
    return raw.strip() or None if isinstance(raw, str) else None


def _parse_purpose(raw: str | None) -> PlanPurpose | None:
    return cast(PlanPurpose, raw) if raw in _PLAN_PURPOSES else None


def _parse_revise_changes(form: FormData) -> PlanInputChanges:
    changes: PlanInputChanges = {}
    if "limits" in form:
        changes["limits"] = _field(form, "limits")
    if "equipment" in form:
        changes["equipment"] = _field(form, "equipment")
    if (weeks_raw := _field(form, "weeks_count")) is not None:
        changes["weeks_count"] = int(weeks_raw)
    if (start_raw := _field(form, "start_date")) is not None:
        changes["start_date"] = date.fromisoformat(start_raw)
    return changes


def _parse_accepted(form: FormData) -> list[PlanAssumptionKey]:
    return [
        cast(PlanAssumptionKey, val)
        for val in form.getlist("accepted")
        if isinstance(val, str) and val in _ASSUMPTION_KEYS
    ]


@dataclass(frozen=True, slots=True)
class _SettingsPlansHandlers:
    templates: Jinja2Templates
    profile: AthleteSportsPort
    plans: PlansRepositoryPort
    creation: PlanCreation
    sports: SportRegistry
    clock: ClockPort

    async def render(
        self,
        request: Request,
        *,
        step: PlanStep | None = None,
        error_code: str | None = None,
        status_code: int = 200,
    ) -> HTMLResponse:
        user: User = request.state.user
        view = build_settings_plans_view(
            user=user,
            user_sports=await self.profile.list_sports(user.id),
            current_plans=await self.plans.current_plans(user.id),
            sports=self.sports,
            clock=self.clock,
            step=step,
            error_code=error_code,
        )
        return self.templates.TemplateResponse(
            request,
            "partials/settings/plans.html",
            {"training_plans": view},
            status_code=status_code,
        )

    async def _domain_error(self, request: Request, exc: Exception) -> HTMLResponse:
        code, status = next(
            mapped for err_type, mapped in _DOMAIN_ERRORS.items() if isinstance(exc, err_type)
        )
        return await self.render(request, error_code=code, status_code=status)

    async def transition(self, request: Request, plan_id: UUID, action: PlanAction) -> HTMLResponse:
        user: User = request.state.user
        try:
            await self.plans.change_status(user.id, plan_id, action, when=self.clock.now())
        except tuple(_DOMAIN_ERRORS) as exc:
            return await self._domain_error(request, exc)
        return await self.render(request)

    async def create(self, request: Request) -> HTMLResponse:
        user: User = request.state.user
        form = await request.form()
        sport_id = _field(form, "sport_id")
        if sport_id is None:
            return await self.render(request, error_code="invalid_input", status_code=422)
        try:
            raw_inputs = _field(form, "inputs_json")
            step = await self.creation.start(
                user,
                sport_id,
                text=_field(form, "text"),
                inputs=PlanInputs.model_validate_json(raw_inputs) if raw_inputs else None,
                answering=_parse_purpose(_field(form, "answering")),
            )
        except PlansNotSupportedError as exc:
            return await self._domain_error(request, exc)
        except ValidationError, ScheduleError, KeyError:
            return await self.render(request, error_code="invalid_input", status_code=422)
        return await self.render(request, step=step)

    async def answer(self, request: Request) -> HTMLResponse:
        user: User = request.state.user
        form = await request.form()
        purpose = _parse_purpose(_field(form, "purpose"))
        raw_inputs = _field(form, "inputs_json")
        if purpose is None or raw_inputs is None:
            return await self.render(request, error_code="invalid_input", status_code=422)
        try:
            inputs = PlanInputs.model_validate_json(raw_inputs)
            option_id = _field(form, "option_id")
            if option_id is not None:
                step = await self.creation.answer(user, inputs, purpose, option_id)
            else:
                step = await self.creation.start(
                    user,
                    inputs.sport_id,
                    text=_field(form, "text"),
                    inputs=inputs,
                    answering=purpose,
                )
        except UnknownOptionError, ValidationError, ScheduleError:
            return await self.render(request, error_code="invalid_input", status_code=422)
        return await self.render(request, step=step)

    async def revise(self, request: Request, draft_id: UUID) -> HTMLResponse:
        user: User = request.state.user
        form = await request.form()
        try:
            step = await self.creation.revise(user, draft_id, _parse_revise_changes(form))
        except tuple(_DOMAIN_ERRORS) as exc:
            return await self._domain_error(request, exc)
        except ValueError, ValidationError, ScheduleError:
            return await self.render(request, error_code="invalid_input", status_code=422)
        return await self.render(request, step=step)

    async def confirm(self, request: Request, draft_id: UUID) -> HTMLResponse:
        user: User = request.state.user
        accepted = _parse_accepted(await request.form())
        try:
            await self.creation.confirm(user, draft_id, accepted)
        except PlanAssumptionsNotConfirmedError:
            try:
                draft = await self.plans.get_draft(user.id, draft_id)
                active = await self.plans.active_plan(user.id, draft.sport_id)
            except tuple(_DOMAIN_ERRORS) as exc:
                return await self._domain_error(request, exc)
            assumptions = (
                draft.proposal.inputs.assumptions(
                    weeks_count=draft.proposal.weeks_count, start_date=draft.proposal.start_date
                )
                if draft.proposal.inputs is not None
                else ()
            )
            return await self.render(
                request,
                step=PlanPreview(draft=draft, assumptions=assumptions, replaces=active),
                error_code="assumptions_not_confirmed",
                status_code=422,
            )
        except tuple(_DOMAIN_ERRORS) as exc:
            return await self._domain_error(request, exc)
        return await self.render(request)

    async def discard(self, request: Request, draft_id: UUID) -> HTMLResponse:
        user: User = request.state.user
        try:
            await self.plans.discard_draft(user.id, draft_id)
        except tuple(_DOMAIN_ERRORS) as exc:
            return await self._domain_error(request, exc)
        return await self.render(request)


def build_settings_plans_router(
    templates: Jinja2Templates,
    *,
    profile: AthleteSportsPort,
    plans: PlansRepositoryPort,
    creation: PlanCreation,
    sports: SportRegistry,
    clock: ClockPort,
) -> APIRouter:
    """Routes for Settings -> Training plans lifecycle and shared creation/replacement flow."""
    h = _SettingsPlansHandlers(templates, profile, plans, creation, sports, clock)
    router = APIRouter()

    @router.post("/settings/plans/{plan_id}/pause", response_class=HTMLResponse)
    async def pause_plan(request: Request, plan_id: UUID) -> HTMLResponse:
        return await h.transition(request, plan_id, "pause")

    @router.post("/settings/plans/{plan_id}/resume", response_class=HTMLResponse)
    async def resume_plan(request: Request, plan_id: UUID) -> HTMLResponse:
        return await h.transition(request, plan_id, "resume")

    @router.post("/settings/plans/{plan_id}/archive", response_class=HTMLResponse)
    async def archive_plan(request: Request, plan_id: UUID) -> HTMLResponse:
        return await h.transition(request, plan_id, "archive")

    for path, endpoint in (
        ("/settings/plans/create", h.create),
        ("/settings/plans/answer", h.answer),
        ("/settings/plans/drafts/{draft_id}/revise", h.revise),
        ("/settings/plans/drafts/{draft_id}/confirm", h.confirm),
        ("/settings/plans/drafts/{draft_id}/discard", h.discard),
    ):
        router.add_api_route(path, endpoint, methods=["POST"], response_class=HTMLResponse)
    return router
