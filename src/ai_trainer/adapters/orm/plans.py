import uuid
from datetime import date, datetime

from pydantic import JsonValue
from sqlalchemy import (
    TIMESTAMP,
    CheckConstraint,
    Date,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    SmallInteger,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from ai_trainer.adapters.orm.base import Base


class TrainingPlanOrm(Base):
    """One version of a confirmed plan (ADR-0043). An adjusted plan is a new row that names the
    version before it in `parent_plan_id` (B11)."""

    __tablename__ = "training_plans"
    __table_args__ = (
        CheckConstraint("status IN ('active', 'paused', 'archived')", name="training_plans_status"),
        CheckConstraint("version >= 1", name="training_plans_version"),
        CheckConstraint("weeks_count BETWEEN 4 AND 12", name="training_plans_weeks_count_range"),
        CheckConstraint(
            "jsonb_typeof(assumptions_json) = 'array'", name="training_plans_assumptions_array"
        ),
        UniqueConstraint("id", "user_id", name="training_plans_id_user_id_key"),
        ForeignKeyConstraint(
            ["parent_plan_id", "user_id"],
            ["training_plans.id", "training_plans.user_id"],
            name="training_plans_parent_plan_id_user_id_fkey",
            ondelete="SET NULL (parent_plan_id)",
        ),
        Index(
            "training_plans_one_active_key",
            "user_id",
            "sport_id",
            unique=True,
            postgresql_where=text("status = 'active'"),
        ),
        Index("ix_training_plans_user_id_sport_id", "user_id", "sport_id"),
        Index(
            "ix_training_plans_user_id_parent_plan_id",
            "user_id",
            "parent_plan_id",
            postgresql_where=text("parent_plan_id IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    # A `SportRegistry` ID, checked in the application layer, never a database enum (ADR-0006).
    sport_id: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    version: Mapped[int] = mapped_column(nullable=False)
    parent_plan_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    goal_text: Mapped[str] = mapped_column(Text, nullable=False)
    goal_target_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    weeks_count: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    # The athlete's local calendar day, not a moment (ADR-0014).
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    assumptions_json: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    why_summary: Mapped[str] = mapped_column(Text, nullable=False)
    evidence_notes: Mapped[str] = mapped_column(Text, nullable=False)
    # timestamptz, UTC, set from the `Clock` port (ADR-0014).
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)


class PlanPhaseOrm(Base):
    """A named stage of a plan (B9)."""

    __tablename__ = "plan_phases"
    __table_args__ = (
        CheckConstraint("position >= 1", name="plan_phases_position_positive"),
        CheckConstraint(
            "start_week >= 1 AND start_week <= end_week AND end_week <= 12",
            name="plan_phases_weeks_range",
        ),
        UniqueConstraint("id", "user_id", name="plan_phases_id_user_id_key"),
        UniqueConstraint("plan_id", "position", name="plan_phases_plan_id_position_key"),
        ForeignKeyConstraint(
            ["plan_id", "user_id"],
            ["training_plans.id", "training_plans.user_id"],
            name="plan_phases_plan_id_user_id_fkey",
            ondelete="CASCADE",
        ),
        Index("ix_plan_phases_user_id", "user_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    plan_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    position: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    start_week: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    end_week: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    focus_summary: Mapped[str] = mapped_column(Text, nullable=False)


class PlanSessionOrm(Base):
    """One planned workout. What the athlete did is a `training_sessions` row that may link to
    it, and never a change to this one (ADR-0043 invariant 6)."""

    __tablename__ = "plan_sessions"
    __table_args__ = (
        CheckConstraint(
            "status IN ('planned', 'completed', 'skipped')", name="plan_sessions_status"
        ),
        CheckConstraint(
            "difficulty_feedback IN ('too_easy', 'just_right', 'too_hard')",
            name="plan_sessions_difficulty_feedback",
        ),
        CheckConstraint("week_number BETWEEN 1 AND 12", name="plan_sessions_week_number_range"),
        CheckConstraint("duration_min BETWEEN 1 AND 1440", name="plan_sessions_duration_min_range"),
        CheckConstraint(
            "jsonb_typeof(workout_json) = 'object'", name="plan_sessions_workout_object"
        ),
        CheckConstraint(
            "jsonb_typeof(citations_json) = 'array'", name="plan_sessions_citations_array"
        ),
        UniqueConstraint("id", "user_id", name="plan_sessions_id_user_id_key"),
        ForeignKeyConstraint(
            ["plan_id", "user_id"],
            ["training_plans.id", "training_plans.user_id"],
            name="plan_sessions_plan_id_user_id_fkey",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["phase_id", "user_id"],
            ["plan_phases.id", "plan_phases.user_id"],
            name="plan_sessions_phase_id_user_id_fkey",
            ondelete="CASCADE",
        ),
        Index("ix_plan_sessions_user_id_scheduled_date", "user_id", "scheduled_date"),
        Index("ix_plan_sessions_plan_id_scheduled_date", "plan_id", "scheduled_date"),
        Index("ix_plan_sessions_phase_id", "phase_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    plan_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    phase_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    week_number: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    scheduled_date: Mapped[date] = mapped_column(Date, nullable=False)
    sport_id: Mapped[str] = mapped_column(Text, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    duration_min: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    effort_label: Mapped[str] = mapped_column(Text, nullable=False)
    why_line: Mapped[str] = mapped_column(Text, nullable=False)
    workout_json: Mapped[dict[str, JsonValue]] = mapped_column(JSONB, nullable=False)
    citations_json: Mapped[list[JsonValue]] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    difficulty_feedback: Mapped[str | None] = mapped_column(Text, nullable=True)


class PlanDraftOrm(Base):
    """A proposed plan the athlete hasn't confirmed (ADR-0043 invariant 2). `create` has no base;
    `adjust` and `replace` name the plan and the version they were made from."""

    __tablename__ = "plan_drafts"
    __table_args__ = (
        CheckConstraint("kind IN ('create', 'adjust', 'replace')", name="plan_drafts_kind"),
        CheckConstraint(
            "status IN ('pending', 'confirmed', 'discarded')", name="plan_drafts_status"
        ),
        CheckConstraint(
            "(kind = 'create') = (base_plan_id IS NULL)"
            " AND (base_plan_id IS NULL) = (base_plan_version IS NULL)",
            name="plan_drafts_base",
        ),
        CheckConstraint("jsonb_typeof(payload_json) = 'object'", name="plan_drafts_payload_object"),
        CheckConstraint(
            "jsonb_typeof(diff_summary_json) = 'array'", name="plan_drafts_diff_summary_array"
        ),
        ForeignKeyConstraint(
            ["base_plan_id", "user_id"],
            ["training_plans.id", "training_plans.user_id"],
            name="plan_drafts_base_plan_id_user_id_fkey",
            ondelete="CASCADE",
        ),
        Index("ix_plan_drafts_user_id_sport_id_status", "user_id", "sport_id", "status"),
        Index(
            "ix_plan_drafts_user_id_base_plan_id",
            "user_id",
            "base_plan_id",
            postgresql_where=text("base_plan_id IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    sport_id: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    base_plan_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    base_plan_version: Mapped[int | None] = mapped_column(nullable=True)
    # The validated `PlanProposal`.
    payload_json: Mapped[dict[str, JsonValue]] = mapped_column(JSONB, nullable=False)
    diff_summary_json: Mapped[list[JsonValue]] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
