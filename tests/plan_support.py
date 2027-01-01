"""A small gym plan for the plan tests (ADR-0043, #1077)."""

from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

from ai_trainer.domain.knowledge import EvidenceTier, SourceType
from ai_trainer.domain.knowledge_document import PageLocator
from ai_trainer.domain.knowledge_search import CitedSource
from ai_trainer.domain.plan_workouts import (
    ExerciseLink,
    PlanCitation,
    PlannedScience,
    PlannedStep,
    PlannedWorkout,
)
from ai_trainer.domain.plans import (
    PlanPhase,
    PlanProposal,
    PlanSession,
    PlanSessionStatus,
    PlanStatus,
    ProposedSession,
    StoredPhase,
    TrainingPlan,
)
from ai_trainer.domain.sports.registry import SportRegistry, default_sport_registry

START = date(2027, 1, 4)
CREATED = datetime(2026, 12, 31, 12, tzinfo=UTC)


def proposal(title: str = "First 4 weeks") -> PlanProposal:
    return PlanProposal(
        title=title,
        goal_text="Get stronger",
        weeks_count=4,
        start_date=START,
        assumptions=("One day a week",),
        why_summary="One full-body day.",
        phases=(
            PlanPhase(name="Learn", start_week=1, end_week=2, focus_summary="Technique"),
            PlanPhase(name="Build", start_week=3, end_week=4, focus_summary="More weight"),
        ),
        sessions=tuple(
            ProposedSession(
                week_number=week,
                scheduled_date=START + timedelta(weeks=week - 1),
                title=f"Full body {week}",
                duration_min=45,
                effort_label="Easy",
                why_line="Practise the lifts.",
                workout={"steps": [{"name": "Squat", "sets": 3}]},
                citations=({"source": "s1"},),
            )
            for week in range(1, 5)
        ),
    )


def session(
    day: date,
    *,
    sport_id: str = "gym",
    week_number: int = 1,
    status: PlanSessionStatus = "planned",
    heavy: list[str] | None = None,
) -> PlanSession:
    return PlanSession(
        id=uuid4(),
        phase_id=uuid4(),
        sport_id=sport_id,
        status=status,
        difficulty_feedback=None,
        week_number=week_number,
        scheduled_date=day,
        title="Session",
        duration_min=45,
        effort_label="Easy",
        why_line="Practise.",
        workout={} if heavy is None else {"heavy": list(heavy)},
    )


def training_plan(
    sport_id: str, *sessions: PlanSession, status: PlanStatus = "active"
) -> TrainingPlan:
    """A stored 4-week plan from `START`, in two phases."""
    stored = proposal()
    return TrainingPlan(
        **stored.model_dump(exclude={"phases", "sessions"}),
        id=uuid4(),
        sport_id=sport_id,
        status=status,
        version=1,
        parent_plan_id=None,
        created_at=CREATED,
        updated_at=CREATED,
        phases=tuple(StoredPhase(id=uuid4(), **phase.model_dump()) for phase in stored.phases),
        sessions=sessions,
    )


def cited_source(title: str = "Strength twice a week") -> CitedSource:
    return CitedSource(
        source_id=uuid4(),
        title=title,
        author=None,
        evidence_tier=EvidenceTier.PEER_REVIEWED,
        source_type=SourceType.RESEARCH_PAPER,
        attribution=None,
        locator=PageLocator(page=1),
    )


def sports_without_cycling_plans() -> SportRegistry:
    """The real sports, with cycling as a sport that has no plans yet."""
    return SportRegistry(
        sport.model_copy(update={"plan": None}) if sport.id == "cycling" else sport
        for sport in default_sport_registry().all()
    )


def planned_workout(exercise: str | None = "Goblet Squat") -> PlannedWorkout:
    """A generated session's own steps and reasons (#1079)."""
    return PlannedWorkout(
        heavy=(),
        steps=(
            PlannedStep(
                kind="main",
                what_to_do="Sit between your heels.",
                amount="3 sets of 8",
                exercise=ExerciseLink(exercise_id=uuid4(), name=exercise) if exercise else None,
                difficulty_guidance="",
                effort_feel="",
                rest="",
                stop_cue="",
                alternatives=(),
                intervals=None,
            ),
        ),
        what="Legs.",
        why="It builds your base.",
        personal_tailoring="Two days fit your week.",
        science=PlannedScience(
            evidence="supported",
            claims=("Twice a week builds more strength.",),
            uncertainty_or_conflict="Little is known past 60.",
        ),
    )


def explained_plan(
    title: str = "Gym base", *, offsets: tuple[int, ...] = (1, 5), exercise: str | None = None
) -> PlanProposal:
    """Four weeks from Monday `START`, with a generated session at each day offset of a week:
    Tuesday and Saturday unless told, so Thursday is a rest day."""
    workout = planned_workout(exercise or "Goblet Squat").model_dump(mode="json")
    citation = PlanCitation(claim="Twice a week builds more strength.", source=cited_source())
    return proposal(title).model_copy(
        update={
            "why_summary": "Rest days sit between hard days.",
            "sessions": tuple(
                ProposedSession(
                    week_number=week,
                    scheduled_date=START + timedelta(weeks=week - 1, days=offset),
                    title=f"{title} session",
                    duration_min=45,
                    effort_label="Moderate",
                    why_line="It builds your base.",
                    workout=workout,
                    citations=(citation.model_dump(mode="json"),),
                )
                for week in range(1, 5)
                for offset in offsets
            ),
        }
    )


class FixedPlans:
    """Implements the one read of `PlansRepositoryPort` the chat uses, over each user's plans."""

    def __init__(self, plans: Mapping[UUID, Sequence[TrainingPlan]]) -> None:
        self._plans = plans

    async def active_plan(self, user_id: UUID, sport_id: str) -> TrainingPlan | None:
        return next(
            (
                plan
                for plan in self._plans.get(user_id, ())
                if plan.sport_id == sport_id and plan.status == "active"
            ),
            None,
        )


def stored_plan(sport_id: str, proposed: PlanProposal) -> TrainingPlan:
    """`proposed` as the repository returns it once confirmed."""
    return training_plan(sport_id).model_copy(
        update=proposed.model_dump(include={"title", "why_summary", "assumptions"})
        | {
            "sessions": tuple(
                PlanSession(
                    **item.model_dump(),
                    id=uuid4(),
                    phase_id=uuid4(),
                    sport_id=sport_id,
                    status="planned",
                    difficulty_feedback=None,
                )
                for item in proposed.sessions
            )
        }
    )
