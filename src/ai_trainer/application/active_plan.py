"""Reading the athlete's active plans back (PRD 0019 B58, ADR-0010, ticket #1087): the use case
behind the `get_active_plan` MCP tool. Rest days and weekdays are worked out here, never by the
model. A read that finds no plan comes back as an `ActivePlanFailed` value, never a raise."""

import calendar
from collections.abc import Iterator
from datetime import date, timedelta
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, ValidationError

from ai_trainer.application.ports.plans import ActivePlansPort
from ai_trainer.domain.plan_scheduler import week_number_on, week_window
from ai_trainer.domain.plan_workouts import EvidenceLevel, PlanCitation, PlannedWorkout
from ai_trainer.domain.plans import PlanSession, PlanSessionStatus, TrainingPlan
from ai_trainer.domain.sports.registry import SportRegistry


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True)


class SourcedClaim(_Frozen):
    """What a source supports, as the plan stored it: its title, no passage text."""

    claim: str
    source: str


class PlannedSessionView(_Frozen):
    """One planned session: what to do, and its reasons kept apart, the choice made for this
    athlete from the science (ADR-0043 *Decision* 2)."""

    title: str
    status: PlanSessionStatus
    duration_min: int
    effort: str
    why: str
    steps: tuple[str, ...] = ()
    personal_tailoring: str = ""
    claims: tuple[SourcedClaim, ...] = ()
    evidence: EvidenceLevel | None = None
    uncertainty_or_conflict: str = ""


class PlanDayView(_Frozen):
    weekday: str
    date: date
    rest: bool
    sessions: tuple[PlannedSessionView, ...] = ()


class PlanWeekView(_Frozen):
    number: int
    days: tuple[PlanDayView, ...]


class PlanPhaseView(_Frozen):
    name: str
    start_week: int
    end_week: int
    focus: str


class ActivePlanView(_Frozen):
    """One active plan and the week of it that holds the asked day. `day_is` says when that day
    is outside the plan: `week` is then its first or its last."""

    sport: str
    version: int
    title: str
    goal: str
    goal_target_date: date | None
    starts_on: date
    ends_on: date
    weeks_count: int
    phases: tuple[PlanPhaseView, ...]
    assumptions: tuple[str, ...]
    why_summary: str
    evidence_notes: str
    day_is: Literal["in_plan", "before_start", "after_end"]
    week: PlanWeekView


class ActivePlanPage(_Frozen):
    plans: tuple[ActivePlanView, ...]


class ActivePlanFailed(_Frozen):
    """`offer` holds the sports a new plan can be made in, of those asked about."""

    reason: Literal["unknown_sport", "no_active_plan"]
    known_sports: tuple[str, ...] = ()
    sports_with_plan: tuple[str, ...] = ()
    offer: tuple[str, ...] = ()


class ActivePlanReader:
    def __init__(self, plans: ActivePlansPort, sports: SportRegistry) -> None:
        self._plans = plans
        self._sports = sports

    async def read(
        self, user_id: UUID, sport_id: str | None, day: date
    ) -> ActivePlanPage | ActivePlanFailed:
        """The active plan in `sport_id`, or every active one (one per sport at most) when none
        is named, each with its week that holds `day`."""
        known = [sport.id for sport in self._sports.all()]
        if sport_id is not None and sport_id not in known:
            return ActivePlanFailed(reason="unknown_sport", known_sports=tuple(known))
        found = [await self._plans.active_plan(user_id, known_id) for known_id in known]
        active = [plan for plan in found if plan is not None]
        asked = [plan for plan in active if sport_id in (None, plan.sport_id)]
        if not asked:
            return ActivePlanFailed(
                reason="no_active_plan",
                sports_with_plan=tuple(plan.sport_id for plan in active),
                offer=tuple(
                    sport.id
                    for sport in self._sports.all()
                    if sport.plan is not None and sport_id in (None, sport.id)
                ),
            )
        return ActivePlanPage(plans=tuple(_plan_view(plan, day) for plan in asked))


def _plan_view(plan: TrainingPlan, day: date) -> ActivePlanView:
    last_day = plan.start_date + timedelta(weeks=plan.weeks_count, days=-1)
    shown = min(max(day, plan.start_date), last_day)
    return ActivePlanView(
        sport=plan.sport_id,
        version=plan.version,
        title=plan.title,
        goal=plan.goal_text,
        goal_target_date=plan.goal_target_date,
        starts_on=plan.start_date,
        ends_on=last_day,
        weeks_count=plan.weeks_count,
        phases=tuple(
            PlanPhaseView(
                name=phase.name,
                start_week=phase.start_week,
                end_week=phase.end_week,
                focus=phase.focus_summary,
            )
            for phase in plan.phases
        ),
        assumptions=plan.assumptions,
        why_summary=plan.why_summary,
        evidence_notes=plan.evidence_notes,
        day_is="before_start"
        if day < plan.start_date
        else "after_end"
        if day > last_day
        else "in_plan",
        week=_week_view(plan, week_number_on(plan.start_date, shown, plan.weeks_count)),
    )


def _week_view(plan: TrainingPlan, number: int) -> PlanWeekView:
    first, _ = week_window(plan.start_date, number, plan.weeks_count)
    days = []
    for offset in range(7):
        day = first + timedelta(days=offset)
        sessions = tuple(_session_view(s) for s in plan.sessions if s.scheduled_date == day)
        days.append(
            PlanDayView(
                weekday=calendar.day_name[day.weekday()],
                date=day,
                rest=not sessions,
                sessions=sessions,
            )
        )
    return PlanWeekView(number=number, days=tuple(days))


def _session_view(session: PlanSession) -> PlannedSessionView:
    """A workout that isn't a generated plan's own shape keeps only the session's own lines."""
    view = PlannedSessionView(
        title=session.title,
        status=session.status,
        duration_min=session.duration_min,
        effort=session.effort_label,
        why=session.why_line,
        claims=tuple(_claims(session)),
    )
    try:
        workout = PlannedWorkout.model_validate(session.workout)
    except ValidationError:
        return view
    return view.model_copy(
        update={
            "steps": tuple(
                f"{step.exercise.name if step.exercise else step.what_to_do}: {step.amount}"
                for step in workout.steps
            ),
            "personal_tailoring": workout.personal_tailoring,
            "evidence": workout.science.evidence,
            "uncertainty_or_conflict": workout.science.uncertainty_or_conflict,
        }
    )


def _claims(session: PlanSession) -> Iterator[SourcedClaim]:
    for stored in session.citations:
        try:
            citation = PlanCitation.model_validate(stored)
        except ValidationError:
            continue
        yield SourcedClaim(claim=citation.claim, source=citation.source.title)
