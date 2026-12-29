"""The athlete's gym pick on a pending draft's card (ADR-0027, ADR-0014's 2026-12-26 table,
#970). One transaction on the `AsyncSession` it is given, locked draft first as every draft
change is (`session_draft_lifecycle`)."""

from collections.abc import Callable
from uuid import UUID

import psycopg
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.orm import (
    AthleteVenueOrm,
    ClarificationOrm,
    SessionDraftOrm,
    TrainingSessionOrm,
)
from ai_trainer.adapters.orm.training import DRAFT_VENUE_KEY
from ai_trainer.adapters.session_draft_rows import (
    OPEN,
    load_venue,
    locked_pending,
    reread_draft_payload,
    with_span,
)
from ai_trainer.domain.clarification import (
    NEW_SESSION_OPTION,
    SAME_SESSION_PURPOSE,
    Clarification,
)
from ai_trainer.domain.sports.base import ExtractionSpec
from ai_trainer.domain.training import StoredDraft, gym_fits
from ai_trainer.domain.venues import VenueNotFoundError


async def set_gym(
    session: AsyncSession,
    user_id: UUID,
    draft_id: UUID,
    venue_id: UUID | None,
    *,
    outdoors: bool,
    spec_of: Callable[[str], ExtractionSpec] | None = None,
) -> StoredDraft:
    """A join the pick made wrong ends in the same transaction, so the card never offers to add
    to a session its confirm wouldn't join, and an open same-session question whose offered
    session no longer fits is abandoned too (#973). When the sport rereads grades by venue
    (#974), the draft's payload is reread against the picked gym (or `None` outdoors)."""
    row = await locked_pending(session, user_id, draft_id)
    if venue_id is not None:
        await _check_own(session, user_id, venue_id)
    row.athlete_venue_id = venue_id
    row.draft = {**row.draft, "outdoors": outdoors}
    if spec_of is not None:
        spec = spec_of(row.sport_id)
        if spec.reread_for_venue is not None:
            venue = None if outdoors else await load_venue(session, user_id, venue_id)
            updated = reread_draft_payload(row.draft, venue, spec)
            if updated is not None:
                row.draft = updated
                row.payload_version = spec.payload_version
    if outdoors or await _is_elsewhere(session, user_id, row):
        row.extends_session_id = None
    await _abandon_unfitting_same_session(session, user_id, draft_id, venue_id, outdoors=outdoors)
    try:
        await session.flush()
    except IntegrityError as error:
        await session.rollback()
        cause = error.orig
        # The gym was removed after the read above.
        if isinstance(cause, psycopg.Error) and cause.diag.constraint_name == DRAFT_VENUE_KEY:
            raise VenueNotFoundError from None
        raise
    picked = await with_span(session, user_id, row)
    await session.commit()
    return picked


async def _check_own(session: AsyncSession, user_id: UUID, venue_id: UUID) -> None:
    own = await session.scalar(
        select(AthleteVenueOrm.id).where(
            AthleteVenueOrm.id == venue_id, AthleteVenueOrm.user_id == user_id
        )
    )
    if own is None:
        raise VenueNotFoundError


async def _is_elsewhere(session: AsyncSession, user_id: UUID, row: SessionDraftOrm) -> bool:
    """Whether the session the draft extends is at another gym than the one picked."""
    if row.extends_session_id is None:
        return False
    with session.no_autoflush:
        at = await session.scalar(
            select(TrainingSessionOrm.athlete_venue_id).where(
                TrainingSessionOrm.id == row.extends_session_id,
                TrainingSessionOrm.user_id == user_id,
            )
        )
    return at is not None and at != row.athlete_venue_id


async def _abandon_unfitting_same_session(
    session: AsyncSession,
    user_id: UUID,
    draft_id: UUID,
    venue_id: UUID | None,
    *,
    outdoors: bool,
) -> None:
    """Abandons any open same-session question on `draft_id` whose offered session is gone or
    no longer fits the picked gym (ADR-0014, #973)."""
    with session.no_autoflush:
        questions = (
            await session.scalars(
                select(ClarificationOrm).where(
                    ClarificationOrm.user_id == user_id,
                    ClarificationOrm.draft_id == draft_id,
                    ClarificationOrm.purpose == SAME_SESSION_PURPOSE,
                    ClarificationOrm.status == OPEN,
                )
            )
        ).all()
        for question in questions:
            doc = Clarification.model_validate(question.clarification)
            offered = next(
                (UUID(option.id) for option in doc.options if option.id != NEW_SESSION_OPTION),
                None,
            )
            found = (
                None
                if offered is None
                else (
                    await session.execute(
                        select(TrainingSessionOrm.athlete_venue_id).where(
                            TrainingSessionOrm.id == offered,
                            TrainingSessionOrm.user_id == user_id,
                        )
                    )
                ).one_or_none()
            )
            if outdoors or found is None or not gym_fits(venue_id, outdoors, found[0]):
                question.status = "abandoned"
                question.answered_at = None
