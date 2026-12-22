"""The cycling plugin's own table (ADR-0032, ADR-0040, ticket #851): one row per ride in a
confirmed cycling session. Every reference is keyed with `user_id`, so a row can't point at
another user's data, and every missing measure is stored as `NULL`, never estimated. Only
`SqlAlchemyCyclingActivityStore` writes it."""

import uuid
from decimal import Decimal

from pydantic import JsonValue
from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from ai_trainer.adapters.orm.base import Base


class CyclingRideOrm(Base):
    """One ride in a confirmed cycling session, with the log (`source_id`) that brought it so
    undoing that log removes only its own rows (B4, B16). `source_id` is null only on legacy
    sessions migrated on edit."""

    __tablename__ = "cycling_rides"
    __table_args__ = (
        CheckConstraint("position >= 1", name="cycling_rides_position_positive"),
        CheckConstraint("distance_km >= 0", name="cycling_rides_distance_km_nonneg"),
        CheckConstraint(
            "moving_time_min BETWEEN 1 AND 1440", name="cycling_rides_moving_time_min_range"
        ),
        CheckConstraint("elevation_m >= 0", name="cycling_rides_elevation_m_nonneg"),
        CheckConstraint("avg_watts >= 0", name="cycling_rides_avg_watts_nonneg"),
        CheckConstraint("weighted_watts >= 0", name="cycling_rides_weighted_watts_nonneg"),
        CheckConstraint("avg_hr BETWEEN 20 AND 260", name="cycling_rides_avg_hr_range"),
        CheckConstraint("training_load >= 0", name="cycling_rides_training_load_nonneg"),
        CheckConstraint("intensity >= 0", name="cycling_rides_intensity_nonneg"),
        CheckConstraint("jsonb_typeof(zones) = 'array'", name="cycling_rides_zones_array"),
        CheckConstraint(
            "(external_provider IS NULL) = (external_activity_id IS NULL)",
            name="cycling_rides_external_source_pair",
        ),
        CheckConstraint(
            "external_provider IS NULL OR btrim(external_provider) <> ''",
            name="cycling_rides_external_provider_nonblank",
        ),
        CheckConstraint(
            "external_activity_id IS NULL OR btrim(external_activity_id) <> ''",
            name="cycling_rides_external_activity_id_nonblank",
        ),
        UniqueConstraint(
            "training_session_id",
            "position",
            name="cycling_rides_training_session_id_position_key",
        ),
        ForeignKeyConstraint(
            ["training_session_id", "user_id"],
            ["training_sessions.id", "training_sessions.user_id"],
            name="cycling_rides_training_session_id_user_id_fkey",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["source_id", "user_id"],
            ["training_session_sources.id", "training_session_sources.user_id"],
            name="cycling_rides_source_id_user_id_fkey",
            ondelete="CASCADE",
        ),
        # Leads with `user_id`, so it indexes per-user lookups and account deletion too.
        Index("ix_cycling_rides_user_id_training_session_id", "user_id", "training_session_id"),
        Index(
            "ix_cycling_rides_user_id_source_id",
            "user_id",
            "source_id",
            postgresql_where=text("source_id IS NOT NULL"),
        ),
        # Deduplicates externally imported rides per athlete (ADR-0040, B52).
        Index(
            "uq_cycling_rides_user_external",
            "user_id",
            "external_provider",
            "external_activity_id",
            unique=True,
            postgresql_where=text(
                "external_provider IS NOT NULL AND external_activity_id IS NOT NULL"
            ),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    training_session_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    source_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    position: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    distance_km: Mapped[Decimal | None] = mapped_column(Numeric(7, 2), nullable=True)
    distance_original: Mapped[str | None] = mapped_column(Text, nullable=True)
    moving_time_min: Mapped[int | None] = mapped_column(Integer, nullable=True)
    elevation_m: Mapped[int | None] = mapped_column(Integer, nullable=True)
    elevation_original: Mapped[str | None] = mapped_column(Text, nullable=True)
    avg_watts: Mapped[int | None] = mapped_column(Integer, nullable=True)
    weighted_watts: Mapped[int | None] = mapped_column(Integer, nullable=True)
    avg_hr: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    training_load: Mapped[Decimal | None] = mapped_column(Numeric(6, 1), nullable=True)
    intensity: Mapped[Decimal | None] = mapped_column(Numeric(5, 3), nullable=True)
    zones: Mapped[list[dict[str, JsonValue]]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    external_provider: Mapped[str | None] = mapped_column(Text, nullable=True)
    external_activity_id: Mapped[str | None] = mapped_column(Text, nullable=True)
