"""Workout detail, optional difficulty feedback, prefilled draft logging, and manual linking
routes (`/plans/sessions/{plan_session_id}`, PRD 0019 B58, B59, F27, ADR-0043, ticket #1083).

Strictly deterministic (zero LLM calls), user-scoped via `request.state.user.id`, CSRF-protected
by `CsrfMiddleware`, and keeps all user-facing copy in Jinja templates (G5)."""

from collections.abc import Mapping, Sequence
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import JsonValue
from starlette.templating import Jinja2Templates

from ai_trainer.application.plan_logging import (
    ExerciseGuidance,
    LoadedPlanSessionDetail,
    PlanLoggingService,
)
from ai_trainer.application.ports.clock import ClockPort
from ai_trainer.domain.plans import (
    DifficultyFeedback,
    LinkableSession,
    PlanSessionNotFoundError,
)
from ai_trainer.domain.sports.registry import SportRegistry
from ai_trainer.domain.training import SessionNotFoundError
from ai_trainer.domain.users import User
from ai_trainer.web.chat.context import NOT_FOUND, UNPROCESSABLE, is_htmx, parse_id
from ai_trainer.web.drafts import draft_card
from ai_trainer.web.plan_views import (
    CitationView,
    DisclosureTab,
    ScienceView,
    WorkoutDetailView,
    WorkoutStepView,
)

_TABS: frozenset[str] = frozenset({"what", "why", "science"})
_DIFFICULTIES: Mapping[str, DifficultyFeedback] = {
    "too_easy": "too_easy",
    "just_right": "just_right",
    "too_hard": "too_hard",
}


def _normalize_tab(raw: str | None) -> DisclosureTab:
    if raw == "why":
        return "why"
    if raw == "science":
        return "science"
    return "what"


def _as_str(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _parse_optional_uuid(raw: object) -> UUID | None:
    if not isinstance(raw, str):
        return None
    try:
        return UUID(raw)
    except ValueError:
        return None


def _parse_steps(
    workout: Mapping[str, JsonValue],
    guidance: Mapping[UUID, ExerciseGuidance],
) -> tuple[WorkoutStepView, ...]:
    raw_steps = workout.get("steps")
    if not isinstance(raw_steps, list):
        return ()
    result: list[WorkoutStepView] = []
    main_idx = 0
    for raw in raw_steps:
        if not isinstance(raw, Mapping):
            continue
        kind = _as_str(raw.get("kind")) or "main"
        if kind == "main":
            main_idx += 1
        ex_ref = raw.get("exercise")
        ex_id = (
            _parse_optional_uuid(ex_ref.get("exercise_id")) if isinstance(ex_ref, Mapping) else None
        )
        ex_name = _as_str(ex_ref.get("name")) if isinstance(ex_ref, Mapping) else ""
        what_to_do = _as_str(raw.get("what_to_do"))
        title = ex_name or what_to_do or _as_str(raw.get("name"))
        if not title:
            continue
        amount = _as_str(raw.get("amount"))
        raw_alts = raw.get("alternatives")
        alts = tuple(
            name
            for alt in (raw_alts if isinstance(raw_alts, list) else ())
            if isinstance(alt, Mapping) and (name := _as_str(alt.get("name")))
        )
        ex_guide = guidance.get(ex_id) if ex_id is not None else None
        result.append(
            WorkoutStepView(
                kind=kind,
                index=main_idx if kind == "main" else None,
                title=title,
                what_to_do=what_to_do if what_to_do and what_to_do != title else "",
                amount=amount,
                rest=_as_str(raw.get("rest")),
                difficulty_guidance=_as_str(raw.get("difficulty_guidance")),
                effort_feel=_as_str(raw.get("effort_feel")),
                stop_cue=_as_str(raw.get("stop_cue")),
                alternatives=alts,
                picture=None if ex_guide is None else ex_guide.picture,
                howto_text=None if ex_guide is None else ex_guide.howto_text,
                is_ai_howto=False if ex_guide is None else ex_guide.is_ai_howto,
            )
        )
    return tuple(result)


def _parse_science(
    workout: Mapping[str, JsonValue],
    raw_citations: Sequence[Mapping[str, JsonValue]],
    evidence_notes: str,
) -> ScienceView:
    raw_sci = workout.get("science")
    sci_map = raw_sci if isinstance(raw_sci, Mapping) else {}
    raw_claims = sci_map.get("claims")
    claims = tuple(
        text
        for item in (raw_claims if isinstance(raw_claims, list) else ())
        if (text := _as_str(item))
    )
    citations: list[CitationView] = []
    for idx, entry in enumerate(raw_citations, start=1):
        src = entry.get("source")
        src_map = src if isinstance(src, Mapping) else {}
        title = _as_str(src_map.get("title"))
        if not title:
            continue
        raw_year = src_map.get("year")
        year = raw_year if isinstance(raw_year, int) and not isinstance(raw_year, bool) else None
        citations.append(
            CitationView(
                index=idx,
                claim=_as_str(entry.get("claim")),
                title=title,
                authors=_as_str(src_map.get("authors")) or None,
                year=year,
                url=_as_str(src_map.get("url")) or None,
            )
        )
    return ScienceView(
        evidence=_as_str(sci_map.get("evidence")),
        claims=claims,
        uncertainty_or_conflict=_as_str(sci_map.get("uncertainty_or_conflict")),
        citations=tuple(citations),
        evidence_notes=evidence_notes.strip(),
    )


def _build_detail_view(
    loaded: LoadedPlanSessionDetail,
    *,
    sports: SportRegistry,
    active_tab: DisclosureTab,
    show_link_picker: bool = False,
    linkable_sessions: Sequence[LinkableSession] = (),
) -> WorkoutDetailView:
    detail = loaded.detail
    session = detail.session
    plugin = sports.get(session.sport_id)
    workout = session.workout
    return WorkoutDetailView(
        plan_id=detail.plan_id,
        plan_title=detail.plan_title,
        weeks_count=detail.weeks_count,
        session_id=session.id,
        week_number=session.week_number,
        scheduled_date=session.scheduled_date,
        sport_id=session.sport_id,
        sport_label_key=plugin.label_key,
        sport_icon=plugin.icon,
        title=session.title,
        duration_min=session.duration_min,
        effort_label=session.effort_label,
        status=session.status,
        difficulty_feedback=session.difficulty_feedback,
        active_tab=active_tab,
        what_summary=_as_str(workout.get("what")),
        why_summary=_as_str(workout.get("why")),
        why_line=session.why_line,
        personal_tailoring=_as_str(workout.get("personal_tailoring")),
        plan_why_summary=detail.plan_why_summary,
        steps=_parse_steps(workout, loaded.exercise_guidance),
        science=_parse_science(workout, session.citations, detail.plan_evidence_notes),
        linked_session=detail.linked_session,
        show_link_picker=show_link_picker,
        linkable_sessions=tuple(linkable_sessions),
    )


class _PlanDetailRoutes:
    def __init__(
        self,
        templates: Jinja2Templates,
        *,
        logging: PlanLoggingService,
        sports: SportRegistry,
        clock: ClockPort,
    ) -> None:
        self._templates = templates
        self._logging = logging
        self._sports = sports
        self._clock = clock

    async def _render_detail(
        self,
        request: Request,
        *,
        user: User,
        session_id: UUID,
        tab: DisclosureTab,
        link_picker: bool = False,
        draft_card_ctx: object | None = None,
    ) -> HTMLResponse:
        try:
            loaded = await self._logging.get_detail(user.id, session_id)
        except PlanSessionNotFoundError:
            raise HTTPException(status_code=NOT_FOUND) from None
        linkable: Sequence[LinkableSession] = ()
        if link_picker:
            linkable = await self._logging.list_linkable_sessions(
                user.id, session_id, timezone=user.timezone
            )
        view = _build_detail_view(
            loaded,
            sports=self._sports,
            active_tab=tab,
            show_link_picker=link_picker,
            linkable_sessions=linkable,
        )
        template_name = (
            "partials/plans/detail.html" if is_htmx(request) else "pages/plans/detail.html"
        )
        return self._templates.TemplateResponse(
            request, template_name, {"view": view, "draft_card": draft_card_ctx}
        )

    async def detail(
        self,
        request: Request,
        plan_session_id: str,
        tab: str = "what",
        link_picker: bool = False,
    ) -> HTMLResponse:
        user: User = request.state.user
        return await self._render_detail(
            request,
            user=user,
            session_id=parse_id(plan_session_id),
            tab=_normalize_tab(tab),
            link_picker=link_picker,
        )

    async def feedback(self, request: Request, plan_session_id: str) -> Response:
        user: User = request.state.user
        session_id = parse_id(plan_session_id)
        form = await request.form()
        raw_diff = _as_str(form.get("difficulty"))
        tab = _normalize_tab(_as_str(form.get("tab")))
        difficulty: DifficultyFeedback | None = None
        if raw_diff:
            if raw_diff not in _DIFFICULTIES:
                raise HTTPException(status_code=UNPROCESSABLE)
            difficulty = _DIFFICULTIES[raw_diff]
        try:
            await self._logging.set_difficulty_feedback(user.id, session_id, difficulty)
        except PlanSessionNotFoundError:
            raise HTTPException(status_code=NOT_FOUND) from None
        if is_htmx(request):
            return await self._render_detail(request, user=user, session_id=session_id, tab=tab)
        return RedirectResponse(url=f"/plans/sessions/{session_id}?tab={tab}", status_code=303)

    async def log_as_planned(self, request: Request, plan_session_id: str) -> HTMLResponse:
        user: User = request.state.user
        session_id = parse_id(plan_session_id)
        try:
            draft = await self._logging.open_prefilled_draft(
                user.id, session_id, timezone=user.timezone
            )
        except PlanSessionNotFoundError:
            raise HTTPException(status_code=NOT_FOUND) from None
        today = self._clock.now().astimezone(ZoneInfo(draft.draft.timezone)).date()
        card = draft_card(draft, sports=self._sports, today=today)
        if is_htmx(request):
            return self._templates.TemplateResponse(
                request,
                "partials/plans/draft_slot.html",
                {"card": card, "draft": draft},
            )
        return await self._render_detail(
            request, user=user, session_id=session_id, tab="what", draft_card_ctx=card
        )

    async def link(self, request: Request, plan_session_id: str) -> Response:
        user: User = request.state.user
        session_id = parse_id(plan_session_id)
        form = await request.form()
        training_id = parse_id(_as_str(form.get("training_session_id")))
        tab = _normalize_tab(_as_str(form.get("tab")))
        try:
            await self._logging.link_logged_session(user.id, session_id, training_id)
        except PlanSessionNotFoundError, SessionNotFoundError:
            raise HTTPException(status_code=NOT_FOUND) from None
        if is_htmx(request):
            return await self._render_detail(request, user=user, session_id=session_id, tab=tab)
        return RedirectResponse(url=f"/plans/sessions/{session_id}?tab={tab}", status_code=303)


def build_plan_detail_router(
    templates: Jinja2Templates,
    *,
    logging: PlanLoggingService,
    sports: SportRegistry,
    clock: ClockPort,
) -> APIRouter:
    """Routes for `/plans/sessions/{plan_session_id}` detail, feedback, draft, and link."""
    router = APIRouter()
    routes = _PlanDetailRoutes(templates, logging=logging, sports=sports, clock=clock)
    router.get("/plans/sessions/{plan_session_id}", response_class=HTMLResponse)(routes.detail)
    router.post("/plans/sessions/{plan_session_id}/feedback", response_class=HTMLResponse)(
        routes.feedback
    )
    router.post("/plans/sessions/{plan_session_id}/log-as-planned", response_class=HTMLResponse)(
        routes.log_as_planned
    )
    router.post("/plans/sessions/{plan_session_id}/link", response_class=HTMLResponse)(routes.link)
    return router
