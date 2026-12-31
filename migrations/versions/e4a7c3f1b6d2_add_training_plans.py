"""add training plans

Revision ID: e4a7c3f1b6d2
Revises: d8f2b1c4e9a3
Create Date: 2026-12-31 16:00:00.000000

Training plans (ADR-0043, PRD 0019 B9, B11, B59, #1077), first of two: `training_plans`,
`plan_phases`, `plan_sessions` and `plan_drafts`, each user-owned and keyed with `user_id` so no
row can point at another athlete's plan. A partial unique index keeps one active plan per athlete
and sport. `training_sessions` and `session_drafts` gain `plan_session_id`; removing a planned
session clears only that link: `ON DELETE SET NULL (plan_session_id)`.

Expand only (ADR-0024): four new, empty tables and two nullable columns. The foreign keys on the
two existing tables are added NOT VALID, so the ALTER scans no existing row under its lock;
`f5b8d4a2c7e3` validates them and builds their indexes concurrently. Every existing row reads
NULL, which the keys accept, and none is rewritten. Release N-1 never reads the columns, so an app
rollback stays safe.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "e4a7c3f1b6d2"
down_revision: str | Sequence[str] | None = "d8f2b1c4e9a3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# squawk-ignore prefer-bigint-over-smallint, prefer-bigint-over-int: ADR-0043 types (#1077)
# The smallints are weeks, minutes and positions, bounded by their CHECKs or the twelve weeks of a
# plan; `version` is an int in ADR-0043 and grows by one per confirmed change.
_LINKED = ("training_sessions", "session_drafts")


def upgrade() -> None:
    op.create_table(
        "training_plans",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("sport_id", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("parent_plan_id", sa.Uuid(), nullable=True),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("goal_text", sa.Text(), nullable=False),
        sa.Column("goal_target_date", sa.Date(), nullable=True),
        sa.Column("weeks_count", sa.SmallInteger(), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("assumptions_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("why_summary", sa.Text(), nullable=False),
        sa.Column("evidence_notes", sa.Text(), nullable=False),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("updated_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.CheckConstraint(
            "jsonb_typeof(assumptions_json) = 'array'", name="training_plans_assumptions_array"
        ),
        sa.CheckConstraint(
            "status IN ('active', 'paused', 'archived')", name="training_plans_status"
        ),
        sa.CheckConstraint("version >= 1", name="training_plans_version"),
        sa.CheckConstraint("weeks_count BETWEEN 4 AND 12", name="training_plans_weeks_count_range"),
        sa.ForeignKeyConstraint(
            ["parent_plan_id", "user_id"],
            ["training_plans.id", "training_plans.user_id"],
            name="training_plans_parent_plan_id_user_id_fkey",
            ondelete="SET NULL (parent_plan_id)",
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "user_id", name="training_plans_id_user_id_key"),
    )
    op.create_index(
        "ix_training_plans_user_id_parent_plan_id",
        "training_plans",
        ["user_id", "parent_plan_id"],
        unique=False,
        postgresql_where=sa.text("parent_plan_id IS NOT NULL"),
    )
    op.create_index(
        "ix_training_plans_user_id_sport_id",
        "training_plans",
        ["user_id", "sport_id"],
        unique=False,
    )
    op.create_index(
        "training_plans_one_active_key",
        "training_plans",
        ["user_id", "sport_id"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
    )
    op.create_table(
        "plan_phases",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("plan_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("start_week", sa.SmallInteger(), nullable=False),
        sa.Column("end_week", sa.SmallInteger(), nullable=False),
        sa.Column("focus_summary", sa.Text(), nullable=False),
        sa.CheckConstraint("position >= 1", name="plan_phases_position_positive"),
        sa.CheckConstraint(
            "start_week >= 1 AND start_week <= end_week AND end_week <= 12",
            name="plan_phases_weeks_range",
        ),
        sa.ForeignKeyConstraint(
            ["plan_id", "user_id"],
            ["training_plans.id", "training_plans.user_id"],
            name="plan_phases_plan_id_user_id_fkey",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "user_id", name="plan_phases_id_user_id_key"),
        sa.UniqueConstraint("plan_id", "position", name="plan_phases_plan_id_position_key"),
    )
    op.create_index("ix_plan_phases_user_id", "plan_phases", ["user_id"], unique=False)
    op.create_table(
        "plan_sessions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("plan_id", sa.Uuid(), nullable=False),
        sa.Column("phase_id", sa.Uuid(), nullable=False),
        sa.Column("week_number", sa.SmallInteger(), nullable=False),
        sa.Column("scheduled_date", sa.Date(), nullable=False),
        sa.Column("sport_id", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("duration_min", sa.SmallInteger(), nullable=False),
        sa.Column("effort_label", sa.Text(), nullable=False),
        sa.Column("why_line", sa.Text(), nullable=False),
        sa.Column("workout_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("citations_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("difficulty_feedback", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "difficulty_feedback IN ('too_easy', 'just_right', 'too_hard')",
            name="plan_sessions_difficulty_feedback",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(citations_json) = 'array'", name="plan_sessions_citations_array"
        ),
        sa.CheckConstraint(
            "jsonb_typeof(workout_json) = 'object'", name="plan_sessions_workout_object"
        ),
        sa.CheckConstraint(
            "status IN ('planned', 'completed', 'skipped')", name="plan_sessions_status"
        ),
        sa.CheckConstraint(
            "duration_min BETWEEN 1 AND 1440", name="plan_sessions_duration_min_range"
        ),
        sa.CheckConstraint("week_number BETWEEN 1 AND 12", name="plan_sessions_week_number_range"),
        sa.ForeignKeyConstraint(
            ["phase_id", "user_id"],
            ["plan_phases.id", "plan_phases.user_id"],
            name="plan_sessions_phase_id_user_id_fkey",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["plan_id", "user_id"],
            ["training_plans.id", "training_plans.user_id"],
            name="plan_sessions_plan_id_user_id_fkey",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "user_id", name="plan_sessions_id_user_id_key"),
    )
    op.create_index("ix_plan_sessions_phase_id", "plan_sessions", ["phase_id"], unique=False)
    op.create_index(
        "ix_plan_sessions_plan_id_scheduled_date",
        "plan_sessions",
        ["plan_id", "scheduled_date"],
        unique=False,
    )
    op.create_index(
        "ix_plan_sessions_user_id_scheduled_date",
        "plan_sessions",
        ["user_id", "scheduled_date"],
        unique=False,
    )
    op.create_table(
        "plan_drafts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("sport_id", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("base_plan_id", sa.Uuid(), nullable=True),
        sa.Column("base_plan_version", sa.Integer(), nullable=True),
        sa.Column("payload_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("diff_summary_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.CheckConstraint(
            "(kind = 'create') = (base_plan_id IS NULL)"
            " AND (base_plan_id IS NULL) = (base_plan_version IS NULL)",
            name="plan_drafts_base",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(diff_summary_json) = 'array'", name="plan_drafts_diff_summary_array"
        ),
        sa.CheckConstraint(
            "jsonb_typeof(payload_json) = 'object'", name="plan_drafts_payload_object"
        ),
        sa.CheckConstraint("kind IN ('create', 'adjust', 'replace')", name="plan_drafts_kind"),
        sa.CheckConstraint(
            "status IN ('pending', 'confirmed', 'discarded')", name="plan_drafts_status"
        ),
        sa.ForeignKeyConstraint(
            ["base_plan_id", "user_id"],
            ["training_plans.id", "training_plans.user_id"],
            name="plan_drafts_base_plan_id_user_id_fkey",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_plan_drafts_user_id_base_plan_id",
        "plan_drafts",
        ["user_id", "base_plan_id"],
        unique=False,
        postgresql_where=sa.text("base_plan_id IS NOT NULL"),
    )
    op.create_index(
        "ix_plan_drafts_user_id_sport_id_status",
        "plan_drafts",
        ["user_id", "sport_id", "status"],
        unique=False,
    )
    for table in _LINKED:
        op.add_column(table, sa.Column("plan_session_id", sa.Uuid(), nullable=True))
        op.execute(
            f"ALTER TABLE {table} ADD CONSTRAINT {table}_plan_session_id_user_id_fkey"
            " FOREIGN KEY (plan_session_id, user_id)"
            " REFERENCES plan_sessions (id, user_id)"
            " ON DELETE SET NULL (plan_session_id) NOT VALID"
        )


def downgrade() -> None:
    # Dev and tests only; production is fixed forward, never downgraded (ADR-0024).
    for table in reversed(_LINKED):
        op.drop_constraint(f"{table}_plan_session_id_user_id_fkey", table, type_="foreignkey")
        op.drop_column(table, "plan_session_id")
    for table in ("plan_drafts", "plan_sessions", "plan_phases", "training_plans"):
        op.drop_table(table)
