"""View models for Settings -> Training plans (PRD 0019 B11, F29; ADR-0043; #1085)."""

from collections.abc import Sequence
from datetime import date, timedelta
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict

from ai_trainer.application.plan_creation import PlanNotCreated, PlanPreview, PlanStep
from ai_trainer.application.plan_questions import PlanQuestion
from ai_trainer.application.ports.clock import ClockPort
from ai_trainer.domain.clarification import ChoiceOption, PlanPurpose
from ai_trainer.domain.plan_inputs import PlanAssumption, PlanInputs
from ai_trainer.domain.plan_scheduler import week_number_on
from ai_trainer.domain.plans import PlanCapScope, PlanStatus, TrainingPlan
from ai_trainer.domain.sports.registry import SportRegistry
from ai_trainer.domain.users import User


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True)


class SportPlanRowView(_Frozen):
    sport_id: str
    sport_label_key: str
    sport_icon: str
    plan_id: UUID | None = None
    plan_title: str | None = None
    status: PlanStatus | None = None
    week_number: int | None = None
    weeks_count: int | None = None
    weekdays: tuple[int, ...] = ()


class PreviewSessionRow(_Frozen):
    weekday: int
    title: str
    duration_min: int


class PlanPreviewView(_Frozen):
    draft_id: UUID
    sport_id: str
    sport_label_key: str
    sport_icon: str
    title: str
    weeks_count: int
    phases_count: int
    weekdays: tuple[int, ...]
    duration_min: int | None
    week1_sessions: tuple[PreviewSessionRow, ...]
    assumptions: tuple[PlanAssumption, ...]
    replaces_title: str | None = None
    replaces_weeks_left: int | None = None
    inputs: PlanInputs | None = None


class PlanQuestionView(_Frozen):
    question: str
    purpose: PlanPurpose
    options: tuple[ChoiceOption, ...]
    default_option_id: str
    inputs_json: str


class PlanNotCreatedView(_Frozen):
    code: Literal["daily_cap_reached", "provider_credit_exhausted", "temporary_error"]
    scope: PlanCapScope | None = None
    sport_id: str
    inputs_json: str


class SettingsPlansView(_Frozen):
    rows: tuple[SportPlanRowView, ...]
    default_create_sport_id: str | None = None
    question: PlanQuestionView | None = None
    preview: PlanPreviewView | None = None
    not_created: PlanNotCreatedView | None = None
    error_code: str | None = None


def _today(user: User, clock: ClockPort) -> date:
    return clock.now().astimezone(ZoneInfo(user.timezone)).date()


def _clamped_week(start_date: date, weeks_count: int, today: date) -> int:
    last_day = start_date + timedelta(weeks=weeks_count, days=-1)
    return week_number_on(start_date, min(max(today, start_date), last_day), weeks_count)


def _week1_weekdays(plan: TrainingPlan) -> tuple[int, ...]:
    week1 = [s.scheduled_date.weekday() for s in plan.sessions if s.week_number == 1]
    return tuple(sorted(set(week1 or [s.scheduled_date.weekday() for s in plan.sessions])))


def _preview_view(step: PlanPreview, *, sports: SportRegistry, today: date) -> PlanPreviewView:
    prop = step.draft.proposal
    plugin = sports.get(step.draft.sport_id)
    week1 = [s for s in prop.sessions if s.week_number == 1]
    weekdays = tuple(sorted({s.scheduled_date.weekday() for s in (week1 or prop.sessions)}))
    replaces_weeks_left = (
        max(
            1,
            step.replaces.weeks_count
            - _clamped_week(step.replaces.start_date, step.replaces.weeks_count, today)
            + 1,
        )
        if step.replaces is not None
        else None
    )
    return PlanPreviewView(
        draft_id=step.draft.id,
        sport_id=step.draft.sport_id,
        sport_label_key=plugin.label_key,
        sport_icon=plugin.icon,
        title=prop.title,
        weeks_count=prop.weeks_count,
        phases_count=len(prop.phases),
        weekdays=weekdays,
        duration_min=week1[0].duration_min if week1 else None,
        week1_sessions=tuple(
            PreviewSessionRow(
                weekday=s.scheduled_date.weekday(), title=s.title, duration_min=s.duration_min
            )
            for s in week1
        ),
        assumptions=step.assumptions,
        replaces_title=step.replaces.title if step.replaces else None,
        replaces_weeks_left=replaces_weeks_left,
        inputs=prop.inputs,
    )


def _step_fields(
    step: PlanStep | None, *, sports: SportRegistry, today: date
) -> tuple[PlanQuestionView | None, PlanPreviewView | None, PlanNotCreatedView | None]:
    if isinstance(step, PlanQuestion):
        q = PlanQuestionView(
            question=step.clarification.question,
            purpose=step.purpose,
            options=step.clarification.options,
            default_option_id=step.default_option_id,
            inputs_json=step.inputs.model_dump_json(),
        )
        return q, None, None
    if isinstance(step, PlanPreview):
        return None, _preview_view(step, sports=sports, today=today), None
    if isinstance(step, PlanNotCreated):
        nc = PlanNotCreatedView(
            code=step.code,
            scope=step.scope,
            sport_id=step.inputs.sport_id,
            inputs_json=step.inputs.model_dump_json(),
        )
        return None, None, nc
    return None, None, None


def _sport_row(
    sport_id: str, current: TrainingPlan | None, *, sports: SportRegistry, today: date
) -> SportPlanRowView:
    plugin = sports.get(sport_id)
    if current is None:
        return SportPlanRowView(
            sport_id=sport_id, sport_label_key=plugin.label_key, sport_icon=plugin.icon
        )
    return SportPlanRowView(
        sport_id=sport_id,
        sport_label_key=plugin.label_key,
        sport_icon=plugin.icon,
        plan_id=current.id,
        plan_title=current.title,
        status=current.status,
        week_number=_clamped_week(current.start_date, current.weeks_count, today),
        weeks_count=current.weeks_count,
        weekdays=_week1_weekdays(current),
    )


def build_settings_plans_view(
    *,
    user: User,
    user_sports: Sequence[str],
    current_plans: Sequence[TrainingPlan],
    sports: SportRegistry,
    clock: ClockPort,
    step: PlanStep | None = None,
    error_code: str | None = None,
) -> SettingsPlansView:
    today = _today(user, clock)
    by_sport: dict[str, list[TrainingPlan]] = {}
    for item in current_plans:
        by_sport.setdefault(item.sport_id, []).append(item)
    ordered_ids = list(dict.fromkeys([*user_sports, *by_sport]))
    rows_list: list[SportPlanRowView] = []
    for sid in ordered_ids:
        plans_for_sport = by_sport.get(sid)
        if plans_for_sport:
            rows_list.extend(
                _sport_row(sid, plan, sports=sports, today=today) for plan in plans_for_sport
            )
        else:
            rows_list.append(_sport_row(sid, None, sports=sports, today=today))
    rows = tuple(rows_list)
    supported = [sid for sid in ordered_ids if sports.get(sid).plan is not None]
    no_plan = [sid for sid in supported if sid not in by_sport]
    candidates = no_plan or supported or ordered_ids
    default_sport = candidates[0] if candidates else None
    question, preview, not_created = _step_fields(step, sports=sports, today=today)
    return SettingsPlansView(
        rows=rows,
        default_create_sport_id=default_sport,
        question=question,
        preview=preview,
        not_created=not_created,
        error_code=error_code,
    )
