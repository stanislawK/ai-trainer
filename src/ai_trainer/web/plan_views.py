"""Frozen view models for `/plans` and `/plans/sessions/{id}` (PRD 0019 F4, F27, ADR-0043)."""

from datetime import date
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from ai_trainer.application.exercise_card_media import CardPicture
from ai_trainer.domain.plans import DifficultyFeedback, LinkableSession, PlanSessionStatus

type WeekRowStatus = Literal["planned", "completed", "skipped", "rest"]
type DisclosureTab = Literal["what", "why", "science"]


class _View(BaseModel):
    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)


class SportFilterView(_View):
    id: str
    label_key: str | None
    icon: str | None
    active: bool


class TodayCardView(_View):
    is_rest_day: bool
    is_skipped: bool = False
    today: date
    session_id: UUID | None = None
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
    session_id: UUID | None = None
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


class WorkoutStepView(_View):
    kind: str
    index: int | None = None
    title: str
    what_to_do: str = ""
    amount: str = ""
    rest: str = ""
    difficulty_guidance: str = ""
    effort_feel: str = ""
    stop_cue: str = ""
    alternatives: tuple[str, ...] = ()
    picture: CardPicture | None = None
    howto_text: str | None = None
    is_ai_howto: bool = False


class CitationView(_View):
    index: int
    claim: str
    title: str
    authors: str | None = None
    year: int | None = None
    url: str | None = None


class ScienceView(_View):
    evidence: str = ""
    claims: tuple[str, ...] = ()
    uncertainty_or_conflict: str = ""
    citations: tuple[CitationView, ...] = ()
    evidence_notes: str = ""


class WorkoutDetailView(_View):
    plan_id: UUID
    plan_title: str
    weeks_count: int
    session_id: UUID
    week_number: int
    scheduled_date: date
    sport_id: str
    sport_label_key: str
    sport_icon: str
    title: str
    duration_min: int
    effort_label: str
    status: PlanSessionStatus
    difficulty_feedback: DifficultyFeedback | None = None
    active_tab: DisclosureTab = "what"
    what_summary: str = ""
    why_summary: str = ""
    why_line: str = ""
    personal_tailoring: str = ""
    plan_why_summary: str = ""
    steps: tuple[WorkoutStepView, ...] = ()
    science: ScienceView = ScienceView()
    linked_session: LinkableSession | None = None
    show_link_picker: bool = False
    linkable_sessions: tuple[LinkableSession, ...] = ()
