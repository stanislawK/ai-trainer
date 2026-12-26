import uuid
from datetime import datetime

from pydantic import JsonValue
from sqlalchemy import (
    TIMESTAMP,
    CheckConstraint,
    ForeignKey,
    Index,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from ai_trainer.adapters.orm.base import Base

VENUE_NAME_KEY = "athlete_venues_user_id_lower_name_key"


class AthleteVenueOrm(Base):
    """An athlete's own climbing gym (ADR-0027), gone with their account (G7). Its unique name
    index leads with `user_id`, so it serves lookups by user too; `(id, user_id)` is what a
    session's venue will reference."""

    __tablename__ = "athlete_venues"
    __table_args__ = (
        CheckConstraint(
            "btrim(name) <> '' AND char_length(name) <= 80", name="athlete_venues_name"
        ),
        CheckConstraint(
            "disciplines <@ ARRAY['boulder', 'lead', 'top_rope']::text[]",
            name="athlete_venues_disciplines",
        ),
        CheckConstraint(
            "jsonb_typeof(boulder_grading) = 'object'", name="athlete_venues_boulder_grading"
        ),
        CheckConstraint(
            "jsonb_typeof(route_grading) = 'object'", name="athlete_venues_route_grading"
        ),
        UniqueConstraint("id", "user_id", name="athlete_venues_id_user_id_key"),
        Index(VENUE_NAME_KEY, "user_id", text("lower(name)"), unique=True),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    disciplines: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False)
    # A `VenueGrading`; SQL NULL until the athlete says how the gym grades.
    boulder_grading: Mapped[dict[str, JsonValue] | None] = mapped_column(
        JSONB(none_as_null=True), nullable=True
    )
    route_grading: Mapped[dict[str, JsonValue] | None] = mapped_column(
        JSONB(none_as_null=True), nullable=True
    )
    # timestamptz, UTC (ADR-0004 invariant 5).
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
