"""Training plans (ADR-0043, PRD 0019 B9, B11): what a plan and its drafts hold, the status
changes they allow, and the errors a refused one raises."""

from collections.abc import Mapping
from datetime import date, datetime
from typing import ClassVar, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

from ai_trainer.domain.plan_inputs import MAX_WEEKS, MIN_WEEKS, PlanInputs

type PlanStatus = Literal["active", "paused", "archived"]
type PlanSessionStatus = Literal["planned", "completed", "skipped"]
type PlanDraftKind = Literal["create", "adjust", "replace"]
type PlanDraftStatus = Literal["pending", "confirmed", "discarded"]
type DifficultyFeedback = Literal["too_easy", "just_right", "too_hard"]
type PlanAction = Literal["pause", "resume", "archive"]
type PlanCapScope = Literal["athlete", "app"]

# Each action, the statuses it starts from and the one it leaves.
_TRANSITIONS: Mapping[PlanAction, tuple[frozenset[PlanStatus], PlanStatus]] = {
    "pause": (frozenset({"active"}), "paused"),
    "resume": (frozenset({"paused"}), "active"),
    "archive": (frozenset({"active", "paused"}), "archived"),
}


class PlanNotFoundError(Exception):
    """No such plan, or it belongs to another athlete."""


class PlanSessionNotFoundError(Exception):
    """No such planned session, or it belongs to another athlete."""


class PlanDraftNotFoundError(Exception):
    """No such plan draft, or it belongs to another athlete."""


class PlanDraftResolvedError(Exception):
    """The draft was already confirmed or discarded."""


class StalePlanDraftError(Exception):
    """The plan changed after this draft was made from it (ADR-0043 invariant 2)."""


class ActivePlanExistsError(Exception):
    """The athlete already has an active plan in this sport."""


class InvalidPlanTransitionError(Exception):
    """The plan's status doesn't allow this change."""


class PlanAssumptionsNotConfirmedError(Exception):
    """The athlete didn't confirm exactly what the draft assumes about them (B57)."""


class PlanDraftOutdatedError(Exception):
    """The draft's first day has passed."""


class PlanSpendError(Exception):
    """A plan call that gave no plan. `code` is one of ADR-0043's three failure classes."""

    code: ClassVar[Literal["daily_cap_reached", "provider_credit_exhausted", "temporary_error"]]


class PlanDailyCapReachedError(PlanSpendError):
    """The day's limit: the athlete's own requests, or what the app may spend on plans."""

    code = "daily_cap_reached"

    def __init__(self, scope: PlanCapScope) -> None:
        super().__init__(scope)
        self.scope: PlanCapScope = scope


class PlanCreditExhaustedError(PlanSpendError):
    """The provider answered HTTP 402: the app's credit is used up."""

    code = "provider_credit_exhausted"


class PlanTemporaryError(PlanSpendError):
    """Any other failed call, which the athlete may try again."""

    code = "temporary_error"


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True)


class PlanPhase(_Frozen):
    """A named stage of the plan, from `start_week` to `end_week`, both included."""

    name: str = Field(min_length=1)
    start_week: int = Field(ge=1, le=MAX_WEEKS)
    end_week: int = Field(ge=1, le=MAX_WEEKS)
    focus_summary: str


class ProposedSession(_Frozen):
    """One planned workout. `workout` is the sport's own steps, opaque here."""

    week_number: int = Field(ge=1, le=MAX_WEEKS)
    scheduled_date: date
    title: str = Field(min_length=1)
    duration_min: int = Field(ge=1, le=24 * 60)
    effort_label: str
    why_line: str
    workout: dict[str, JsonValue]
    citations: tuple[dict[str, JsonValue], ...] = ()


class PlanDetails(_Frozen):
    """What a plan says about itself, before and after it is confirmed."""

    title: str = Field(min_length=1)
    goal_text: str
    goal_target_date: date | None = None
    weeks_count: int = Field(ge=MIN_WEEKS, le=MAX_WEEKS)
    start_date: date
    assumptions: tuple[str, ...] = ()
    why_summary: str
    # Where the sources are thin or disagree; empty when there is nothing to say.
    evidence_notes: str = ""


class PlanProposal(PlanDetails):
    """A whole plan the athlete is asked to confirm."""

    phases: tuple[PlanPhase, ...]
    sessions: tuple[ProposedSession, ...]
    # What it was made from, for a draft the athlete asked for; kept to edit it again (#1081).
    inputs: PlanInputs | None = None

    @model_validator(mode="after")
    def _phases_cover_the_weeks(self) -> Self:
        """Every week is in exactly one phase, so a session's week names its phase."""
        next_week = 1
        for phase in self.phases:
            if phase.start_week != next_week or phase.end_week < phase.start_week:
                raise ValueError("phases must follow each other with no gap or overlap")
            next_week = phase.end_week + 1
        if next_week != self.weeks_count + 1:
            raise ValueError("phases must cover every week of the plan")
        if any(session.week_number > self.weeks_count for session in self.sessions):
            raise ValueError("a session is in a week after the plan's last")
        return self

    def phase_index(self, week_number: int) -> int:
        """Which of `phases` the week belongs to."""
        return next(i for i, phase in enumerate(self.phases) if week_number <= phase.end_week)


class PlanBase(_Frozen):
    """The plan, and the version of it, that a draft was made from."""

    plan_id: UUID
    version: int = Field(ge=1)


class NewPlanDraft(_Frozen):
    sport_id: str
    kind: PlanDraftKind
    base: PlanBase | None = None
    proposal: PlanProposal
    diff_summary: tuple[JsonValue, ...] = ()

    @model_validator(mode="after")
    def _only_a_change_has_a_base(self) -> Self:
        if (self.kind == "create") != (self.base is None):
            raise ValueError("a new plan has no base, and a change to one names it")
        return self


class PlanDraft(NewPlanDraft):
    id: UUID
    status: PlanDraftStatus
    created_at: datetime


class PlanSession(ProposedSession):
    id: UUID
    phase_id: UUID
    sport_id: str
    status: PlanSessionStatus
    difficulty_feedback: DifficultyFeedback | None


class StoredPhase(PlanPhase):
    id: UUID


class PlanVersion(PlanDetails):
    """One version of a plan, without its weeks: a line of its history (B11)."""

    id: UUID
    sport_id: str
    status: PlanStatus
    version: int
    parent_plan_id: UUID | None
    created_at: datetime
    updated_at: datetime


class TrainingPlan(PlanVersion):
    phases: tuple[StoredPhase, ...]
    sessions: tuple[PlanSession, ...]


class LinkableSession(_Frozen):
    """An athlete's own saved session that can be linked to, or is linked to, a planned session."""

    id: UUID
    sport_id: str
    occurred_on: date
    duration_min: int | None = None
    rpe: int | None = None
    feeling: str | None = None
    notes: str | None = None
    summary_label: str = ""


class PlanSessionDetail(_Frozen):
    """One planned workout with its plan context and any manually or draft-linked saved session."""

    plan_id: UUID
    plan_title: str = Field(min_length=1)
    weeks_count: int = Field(ge=MIN_WEEKS, le=MAX_WEEKS)
    plan_why_summary: str
    plan_evidence_notes: str = ""
    session: PlanSession
    linked_session: LinkableSession | None = None


def next_status(action: PlanAction, status: PlanStatus) -> PlanStatus:
    """The status `action` leaves, or `InvalidPlanTransitionError`."""
    allowed, after = _TRANSITIONS[action]
    if status not in allowed:
        raise InvalidPlanTransitionError(f"{action} from {status}")
    return after


def check_base(base: PlanBase, *, status: PlanStatus, version: int) -> None:
    """A change is confirmed only on the version it was made from, while that is active."""
    if status == "archived" or version != base.version:
        raise StalePlanDraftError
    if status != "active":
        raise InvalidPlanTransitionError(f"change from {status}")
