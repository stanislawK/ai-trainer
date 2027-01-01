"""The plans of a `plan.answer` smoke case (#1087), written as a week that repeats, and stood in
for the plans repository. A plan can be archived, so a case can show that only the active one is
read."""

import calendar
from collections.abc import Sequence
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from ai_trainer.domain.knowledge import EvidenceTier, SourceType
from ai_trainer.domain.knowledge_document import SectionLocator
from ai_trainer.domain.knowledge_search import CitedSource
from ai_trainer.domain.plan_workouts import (
    EvidenceLevel,
    PlanCitation,
    PlannedScience,
    PlannedStep,
    PlannedWorkout,
)
from ai_trainer.domain.plans import PlanSession, PlanStatus, StoredPhase, TrainingPlan
from ai_trainer.llm.evals.answer_fixtures import fixture_id

type Weekday = Literal["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


class _Fixture(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ClaimFixture(_Fixture):
    claim: str
    source: str


class PlannedFixture(_Fixture):
    """One session of every week: what it holds, and its reasons."""

    day: Weekday
    title: str
    minutes: int = 60
    effort: str = "Moderate"
    why: str = ""
    tailoring: str = ""
    step: str = "Main part"
    amount: str = ""
    claims: list[ClaimFixture] = []
    evidence: EvidenceLevel = "supported"
    uncertainty: str = ""


class PlanFixture(_Fixture):
    sport: str
    title: str
    start_date: date
    weeks: int = 4
    status: PlanStatus = "active"
    version: int = 1
    goal: str = "Get stronger"
    why_summary: str
    evidence_notes: str = ""
    sessions: list[PlannedFixture]


def active_sport(plans: Sequence[PlanFixture]) -> str | None:
    """The first active plan's sport: what a question that names no sport is most likely about."""
    return next((plan.sport for plan in plans if plan.status == "active"), None)


class CasePlans:
    """Implements `ActivePlansPort` over one case's plans. The case has one athlete."""

    def __init__(self, plans: Sequence[PlanFixture]) -> None:
        self._plans = plans

    async def active_plan(self, user_id: UUID, sport_id: str) -> TrainingPlan | None:
        return next(
            (
                _plan(plan)
                for plan in self._plans
                if plan.sport == sport_id and plan.status == "active"
            ),
            None,
        )


def _plan(plan: PlanFixture) -> TrainingPlan:
    made = datetime.combine(plan.start_date, time(), UTC)
    phase_id = fixture_id(f"{plan.title} phase")
    return TrainingPlan(
        id=fixture_id(plan.title),
        sport_id=plan.sport,
        status=plan.status,
        version=plan.version,
        parent_plan_id=None,
        created_at=made,
        updated_at=made,
        title=plan.title,
        goal_text=plan.goal,
        weeks_count=plan.weeks,
        start_date=plan.start_date,
        why_summary=plan.why_summary,
        evidence_notes=plan.evidence_notes,
        phases=(
            StoredPhase(
                id=phase_id,
                name="Base",
                start_week=1,
                end_week=plan.weeks,
                focus_summary="Steady practice",
            ),
        ),
        sessions=tuple(
            _session(plan, session, week, phase_id)
            for week in range(1, plan.weeks + 1)
            for session in plan.sessions
        ),
    )


def _session(plan: PlanFixture, session: PlannedFixture, week: int, phase_id: UUID) -> PlanSession:
    weekday = list(calendar.day_name).index(session.day)
    offset = (weekday - plan.start_date.weekday()) % 7
    day = plan.start_date + timedelta(weeks=week - 1, days=offset)
    workout = PlannedWorkout(
        heavy=(),
        steps=(
            PlannedStep(
                kind="main",
                what_to_do=session.step,
                amount=session.amount,
                exercise=None,
                difficulty_guidance="",
                effort_feel="",
                rest="",
                stop_cue="",
                alternatives=(),
                intervals=None,
            ),
        ),
        what="",
        why=session.why,
        personal_tailoring=session.tailoring,
        science=PlannedScience(
            evidence=session.evidence,
            claims=tuple(claim.claim for claim in session.claims),
            uncertainty_or_conflict=session.uncertainty,
        ),
    )
    return PlanSession(
        id=fixture_id(f"{plan.title} {session.title} {day}"),
        phase_id=phase_id,
        sport_id=plan.sport,
        status="planned",
        difficulty_feedback=None,
        week_number=week,
        scheduled_date=day,
        title=session.title,
        duration_min=session.minutes,
        effort_label=session.effort,
        why_line=session.why,
        workout=workout.model_dump(mode="json"),
        citations=tuple(
            PlanCitation(claim=claim.claim, source=_source(claim.source)).model_dump(mode="json")
            for claim in session.claims
        ),
    )


def _source(title: str) -> CitedSource:
    return CitedSource(
        source_id=fixture_id(title),
        title=title,
        author=None,
        evidence_tier=EvidenceTier.PEER_REVIEWED,
        source_type=SourceType.RESEARCH_PAPER,
        attribution=None,
        locator=SectionLocator(),
    )
