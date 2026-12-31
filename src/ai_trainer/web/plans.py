"""`GET /plans` Today-first training plans page (PRD 0019 F4, ADR-0043, ticket #1082).

Strictly read-only and deterministic: takes no LLM or model gateway port (invariant 3), scopes
every query to `request.state.user.id` (invariant 1), derives local today from `ClockPort`
(ADR-0014), and keeps all user-facing copy in templates (G5).
"""

from collections.abc import Sequence
from datetime import date, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict
from starlette.templating import Jinja2Templates

from ai_trainer.application.plan_schedule import PlanScheduleService
from ai_trainer.application.ports.clock import ClockPort
from ai_trainer.application.ports.plans import PlansRepositoryPort
from ai_trainer.domain.plans import PlanSession, PlanSessionStatus, TrainingPlan
from ai_trainer.domain.sports.registry import SportRegistry
from ai_trainer.domain.users import User
from ai_trainer.web.chat.context import is_htmx

_ALL_SPORTS = "all"
_REST_ICON = "moon"

type WeekRowStatus = Literal["planned", "completed", "skipped", "rest"]


class _View(BaseModel):
    model_config = ConfigDict(frozen=True)


class SportFilterView(_View):
    id: str
    label_key: str | None
    icon: str | None
    active: bool


class TodayCardView(_View):
    is_rest_day: bool
    is_skipped: bool = False
    today: date
    sport_id: str | None = None
    sport_label_key: str | None = None
    sport_icon: str | None = None
    title: str | None = None
    duration_min: int | None = None
    why_line: str | None = None
    effort_label: str | None = None
    status: PlanSessionStatus | None = None
    next_workout_date: date | None = None
    next_workout_sport_label_key: str | None = None


class WeekRowView(_View):
    scheduled_date: date
    is_today: bool
    is_selected: bool
    is_rest: bool
    icon: str
    status: WeekRowStatus
    sport_id: str | None = None
    sport_label_key: str | None = None
    title: str | None = None
    duration_min: int | None = None
    effort_label: str | None = None


class PhaseItemView(_View):
    position: int
    name: str
    start_week: int
    end_week: int
    focus_summary: str
    is_current: bool


class GoalCardView(_View):
    goal_text: str
    plan_title: str
    week_number: int
    weeks_count: int
    completed_count: int
    planned_count: int
    phases: tuple[PhaseItemView, ...]


class WeekSectionView(_View):
    week_number: int
    max_weeks: int
    starts_on: date
    ends_on: date
    selected_sport: str
    selected_day: date
    filters: tuple[SportFilterView, ...]
    strip_days: tuple[WeekRowView, ...]
    rows: tuple[WeekRowView, ...]
    prev_week: int | None
    next_week: int | None


class PlansPageView(_View):
    is_empty: bool
    today_card: TodayCardView | None = None
    week_section: WeekSectionView | None = None
    goal_card: GoalCardView | None = None


def _normalize_sport(sport: str, sports: SportRegistry) -> str:
    known = {plugin.id for plugin in sports.all()}
    return sport if sport in known else _ALL_SPORTS


def _parse_selected_day(raw: str | None, *, today: date, starts_on: date, ends_on: date) -> date:
    if raw:
        try:
            parsed = date.fromisoformat(raw)
        except ValueError:
            parsed = None
        if parsed is not None and starts_on <= parsed <= ends_on:
            return parsed
    return today if starts_on <= today <= ends_on else starts_on


def _pick_primary_plan(active_plans: Sequence[TrainingPlan], selected_sport: str) -> TrainingPlan:
    return next((plan for plan in active_plans if plan.sport_id == selected_sport), active_plans[0])


def _build_today_card(
    active_plans: Sequence[TrainingPlan],
    *,
    today: date,
    selected_sport: str,
    sports: SportRegistry,
) -> TodayCardView:
    candidates = [
        session
        for plan in active_plans
        for session in plan.sessions
        if session.scheduled_date == today and session.status != "skipped"
    ]
    preferred = [s for s in candidates if s.sport_id == selected_sport]
    chosen = preferred[0] if preferred else (candidates[0] if candidates else None)
    if chosen is not None:
        plugin = sports.get(chosen.sport_id)
        return TodayCardView(
            is_rest_day=False,
            today=today,
            sport_id=chosen.sport_id,
            sport_label_key=plugin.label_key,
            sport_icon=plugin.icon,
            title=chosen.title,
            duration_min=chosen.duration_min,
            why_line=chosen.why_line,
            effort_label=chosen.effort_label,
            status=chosen.status,
        )
    has_skipped_today = any(
        session.scheduled_date == today and session.status == "skipped"
        for plan in active_plans
        for session in plan.sessions
    )
    upcoming = sorted(
        (
            session
            for plan in active_plans
            for session in plan.sessions
            if session.scheduled_date > today and session.status == "planned"
        ),
        key=lambda item: item.scheduled_date,
    )
    next_session = upcoming[0] if upcoming else None
    return TodayCardView(
        is_rest_day=True,
        is_skipped=has_skipped_today,
        today=today,
        next_workout_date=None if next_session is None else next_session.scheduled_date,
        next_workout_sport_label_key=(
            None if next_session is None else sports.get(next_session.sport_id).label_key
        ),
    )


def _session_row(
    session: PlanSession, *, today: date, selected_day: date, sports: SportRegistry
) -> WeekRowView:
    plugin = sports.get(session.sport_id)
    return WeekRowView(
        scheduled_date=session.scheduled_date,
        is_today=session.scheduled_date == today,
        is_selected=session.scheduled_date == selected_day,
        is_rest=False,
        icon=plugin.icon,
        status=session.status,
        sport_id=session.sport_id,
        sport_label_key=plugin.label_key,
        title=session.title,
        duration_min=session.duration_min,
        effort_label=session.effort_label,
    )


def _rest_row(day: date, *, today: date, selected_day: date) -> WeekRowView:
    return WeekRowView(
        scheduled_date=day,
        is_today=day == today,
        is_selected=day == selected_day,
        is_rest=True,
        icon=_REST_ICON,
        status="rest",
    )


def _build_week_rows(
    sessions: Sequence[PlanSession],
    *,
    starts_on: date,
    today: date,
    selected_day: date,
    selected_sport: str,
    sports: SportRegistry,
) -> tuple[tuple[WeekRowView, ...], tuple[WeekRowView, ...]]:
    if selected_sport != _ALL_SPORTS:
        rows = tuple(
            _session_row(item, today=today, selected_day=selected_day, sports=sports)
            for item in sessions
            if item.sport_id == selected_sport
        )
        return rows, rows

    by_day: dict[date, list[PlanSession]] = {}
    for item in sessions:
        by_day.setdefault(item.scheduled_date, []).append(item)

    strip_days: list[WeekRowView] = []
    rows_all: list[WeekRowView] = []
    for offset in range(7):
        current = starts_on + timedelta(days=offset)
        day_rows = [
            _session_row(item, today=today, selected_day=selected_day, sports=sports)
            for item in by_day.get(current, ())
        ]
        if not day_rows:
            rest = _rest_row(current, today=today, selected_day=selected_day)
            strip_days.append(rest)
            rows_all.append(rest)
        else:
            strip_days.append(day_rows[0])
            rows_all.extend(day_rows)
    return tuple(strip_days), tuple(rows_all)


def _build_filters(selected_sport: str, sports: SportRegistry) -> tuple[SportFilterView, ...]:
    all_filter = SportFilterView(
        id=_ALL_SPORTS, label_key=None, icon=None, active=selected_sport == _ALL_SPORTS
    )
    sport_filters = tuple(
        SportFilterView(
            id=plugin.id,
            label_key=plugin.label_key,
            icon=plugin.icon,
            active=selected_sport == plugin.id,
        )
        for plugin in sports.all()
    )
    return (all_filter, *sport_filters)


def _build_goal_card(
    plan: TrainingPlan, *, week_number: int, week_sessions: Sequence[PlanSession]
) -> GoalCardView:
    clamped = min(week_number, plan.weeks_count)
    return GoalCardView(
        goal_text=plan.goal_text,
        plan_title=plan.title,
        week_number=clamped,
        weeks_count=plan.weeks_count,
        completed_count=sum(1 for item in week_sessions if item.status == "completed"),
        planned_count=len(week_sessions),
        phases=tuple(
            PhaseItemView(
                position=idx,
                name=phase.name,
                start_week=phase.start_week,
                end_week=phase.end_week,
                focus_summary=phase.focus_summary,
                is_current=phase.start_week <= clamped <= phase.end_week,
            )
            for idx, phase in enumerate(plan.phases, start=1)
        ),
    )


def _template_for(request: Request) -> str:
    if not is_htmx(request):
        return "pages/plans/index.html"
    if request.headers.get("HX-Target", "").strip() == "plans-week":
        return "partials/plans/week_swap.html"
    return "partials/plans/index.html"


def build_plans_router(
    templates: Jinja2Templates,
    *,
    plans: PlansRepositoryPort,
    schedule: PlanScheduleService,
    sports: SportRegistry,
    clock: ClockPort,
) -> APIRouter:
    """Routes for the Today-first Plans page (`GET /plans`)."""
    router = APIRouter()

    @router.get("/plans", response_class=HTMLResponse)
    async def plans_page(
        request: Request,
        sport: str = _ALL_SPORTS,
        week: int | None = None,
        day: str | None = None,
    ) -> HTMLResponse:
        user: User = request.state.user
        today = clock.now().astimezone(ZoneInfo(user.timezone)).date()
        selected_sport = _normalize_sport(sport, sports)

        active_plans = [
            plan
            for plugin in sports.all()
            if (plan := await plans.active_plan(user.id, plugin.id)) is not None
        ]
        if not active_plans:
            return templates.TemplateResponse(
                request, _template_for(request), {"view": PlansPageView(is_empty=True)}
            )

        primary = _pick_primary_plan(active_plans, selected_sport)
        max_weeks = max(plan.weeks_count for plan in active_plans)
        default_week = (
            await schedule.plan_week(user.id, primary.sport_id, user.timezone)
        ).week_number
        selected_week = default_week if week is None else max(1, min(week, max_weeks))
        anchor_start = (
            primary.start_date
            if selected_sport != _ALL_SPORTS and primary.sport_id == selected_sport
            else min(plan.start_date for plan in active_plans)
        )
        starts_on = anchor_start + timedelta(weeks=selected_week - 1)
        ends_on = starts_on + timedelta(days=6)
        selected_day = _parse_selected_day(day, today=today, starts_on=starts_on, ends_on=ends_on)

        week_sessions = sorted(
            (
                session
                for plan in active_plans
                for session in plan.sessions
                if starts_on <= session.scheduled_date <= ends_on
            ),
            key=lambda item: (item.scheduled_date, item.sport_id),
        )
        strip_days, rows = _build_week_rows(
            week_sessions,
            starts_on=starts_on,
            today=today,
            selected_day=selected_day,
            selected_sport=selected_sport,
            sports=sports,
        )
        week_section = WeekSectionView(
            week_number=selected_week,
            max_weeks=max_weeks,
            starts_on=starts_on,
            ends_on=ends_on,
            selected_sport=selected_sport,
            selected_day=selected_day,
            filters=_build_filters(selected_sport, sports),
            strip_days=strip_days,
            rows=rows,
            prev_week=selected_week - 1 if selected_week > 1 else None,
            next_week=selected_week + 1 if selected_week < max_weeks else None,
        )
        view = PlansPageView(
            is_empty=False,
            today_card=_build_today_card(
                active_plans, today=today, selected_sport=selected_sport, sports=sports
            ),
            week_section=week_section,
            goal_card=_build_goal_card(
                primary, week_number=selected_week, week_sessions=week_sessions
            ),
        )
        return templates.TemplateResponse(request, _template_for(request), {"view": view})

    return router
