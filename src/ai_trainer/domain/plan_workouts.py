"""A generated plan's content (ADR-0043 *Decision* 2, PRD 0019 B10, B58, #1079): what the model is
given, what it writes, and what a proposed session keeps. `plan_checks.py` checks the content and
lays it out."""

from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from ai_trainer.domain.knowledge_search import CitedSource
from ai_trainer.domain.plan_scheduler import BodyLoad
from ai_trainer.domain.sports.base import StepField

type StepKind = Literal["warm_up", "main", "cool_down"]
type RideEffort = Literal["very_easy", "easy", "steady", "hard", "very_hard"]
type EvidenceLevel = Literal["supported", "conflicting", "insufficient"]
type ProblemCode = Literal[
    "missing",
    "no_main_step",
    "warm_up_not_first",
    "no_digit",
    "wrong_count",
    "unknown_exercise",
    "own_alternative",
    "interval_mismatch",
    "over_time",
    "uncited_science",
    "unsupported_claim",
    "jargon",
    "too_long",
]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True)


# What the model is given.


class PhaseSpan(_Frozen):
    start_week: int
    end_week: int


class PlanExercise(_Frozen):
    """A catalogue exercise the model may pick by its `key`."""

    key: str
    id: UUID
    name: str
    equipment: str | None = None
    target: str | None = None


class PlanPassage(_Frozen):
    """A knowledge passage the model may cite by its `key`. Untrusted text (ADR-0036)."""

    key: str
    text: str
    source: CitedSource


class PlanBrief(_Frozen):
    """Everything one plan is written from. It names no user."""

    today: date
    now_local: datetime
    timezone: str
    sport_id: str
    goal_text: str
    goal_target_date: date | None = None
    level: str
    limits: str
    equipment: str | None = None
    weeks_count: int
    sessions_per_week: int
    session_minutes: int
    phases: tuple[PhaseSpan, ...]
    required_fields: tuple[StepField, ...]
    jargon: tuple[str, ...]
    timed_steps: bool = False
    exercises: tuple[PlanExercise, ...] = ()
    passages: tuple[PlanPassage, ...] = ()


# What the model writes.


class StepInterval(_Frozen):
    """A timed step as numbers, for a device: `repeats` times `work_seconds`, each followed by
    `recovery_seconds` of very easy riding."""

    repeats: int = Field(ge=1, le=20)
    work_seconds: int = Field(gt=0)
    effort: RideEffort
    recovery_seconds: int = Field(ge=0)


# Every field is required, empty where the step doesn't need it: a model skips what its schema
# calls optional (#1079's first smoke run).
class StepDraft(_Frozen):
    kind: StepKind
    what_to_do: str
    amounts: tuple[str, ...]
    exercise_key: str | None
    difficulty_guidance: str
    effort_feel: str
    rest: str
    stop_cue: str
    alternative_keys: tuple[str, ...]
    # One for each phase in a sport with `timed_steps`; the others are never asked for it.
    intervals: tuple[StepInterval, ...] = ()


class ClaimDraft(_Frozen):
    claim: str
    passage_key: str
    quote: str


class WorkoutDraft(_Frozen):
    title: str
    effort_label: Literal["Easy", "Moderate", "Hard"]
    steps: tuple[StepDraft, ...]
    heavy: tuple[BodyLoad, ...]
    what: str
    why: str
    personal_tailoring: str
    scientific_basis: tuple[ClaimDraft, ...]
    sources_conflict: bool
    uncertainty_or_conflict: str


class PhaseDraft(_Frozen):
    name: str
    focus_summary: str


class PlanContent(_Frozen):
    """The plan's content, one workout for each session of a week."""

    title: str
    why_summary: str
    assumptions: tuple[str, ...] = ()
    phases: tuple[PhaseDraft, ...]
    workouts: tuple[WorkoutDraft, ...]


class PlanProblem(_Frozen):
    code: ProblemCode
    where: str
    detail: str


# What a proposed session keeps.


class ExerciseLink(_Frozen):
    exercise_id: UUID
    name: str


class PlannedStep(_Frozen):
    kind: StepKind
    what_to_do: str
    amount: str
    exercise: ExerciseLink | None
    difficulty_guidance: str
    effort_feel: str
    rest: str
    stop_cue: str
    alternatives: tuple[ExerciseLink, ...]
    # Only in a sport with `timed_steps`; steps stored before #1080 have none.
    intervals: StepInterval | None = None


class PlannedScience(_Frozen):
    evidence: EvidenceLevel
    claims: tuple[str, ...]
    uncertainty_or_conflict: str


class PlannedWorkout(_Frozen):
    """`ProposedSession.workout` for a generated plan. `heavy` is what the scheduler reads."""

    heavy: tuple[BodyLoad, ...]
    steps: tuple[PlannedStep, ...]
    what: str
    why: str
    personal_tailoring: str
    science: PlannedScience


class PlanCitation(_Frozen):
    """One entry of `ProposedSession.citations`: a claim and the source that supports it, with no
    passage text."""

    claim: str
    source: CitedSource
