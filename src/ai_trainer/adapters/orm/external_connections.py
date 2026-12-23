import uuid
from datetime import datetime

from sqlalchemy import TIMESTAMP, CheckConstraint, ForeignKey, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from ai_trainer.adapters.orm.base import Base


class ExternalConnectionOrm(Base):
    """An athlete's account on an outside platform (ADR-0040), one per provider, gone with the
    athlete's own account (G7). The unique constraint leads with `user_id`, so its index serves
    lookups by user too. Both tokens are stored encrypted, never as plain text."""

    __tablename__ = "external_connections"
    __table_args__ = (
        CheckConstraint("btrim(provider) <> ''", name="external_connections_provider"),
        CheckConstraint(
            "btrim(external_athlete_id) <> ''", name="external_connections_external_athlete_id"
        ),
        UniqueConstraint("user_id", "provider", name="external_connections_user_id_provider_key"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    provider: Mapped[str] = mapped_column(Text, nullable=False)
    external_athlete_id: Mapped[str] = mapped_column(Text, nullable=False)
    # Fernet ciphertext; Intervals.icu gives no refresh token today.
    access_token: Mapped[str] = mapped_column(Text, nullable=False)
    refresh_token: Mapped[str | None] = mapped_column(Text, nullable=True)
    scopes: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False)
    # timestamptz, UTC (ADR-0004 invariant 5); null when the provider names no expiry.
    expires_at: Mapped[datetime | None] = mapped_column(TIMESTAMP(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
