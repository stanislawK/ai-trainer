"""The athlete's gym pick on a pending draft's card (ADR-0027, ADR-0014's 2026-12-26 table,
#970). One transaction on the `AsyncSession` it is given, locked draft first as every draft
change is (`session_draft_lifecycle`)."""

from uuid import UUID

import psycopg
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.orm import AthleteVenueOrm, SessionDraftOrm, TrainingSessionOrm
from ai_trainer.adapters.orm.training import DRAFT_VENUE_KEY
from ai_trainer.adapters.session_draft_rows import locked_pending, with_span
from ai_trainer.domain.training import StoredDraft
from ai_trainer.domain.venues import VenueNotFoundError


async def set_gym(
    session: AsyncSession,
    user_id: UUID,
    draft_id: UUID,
    venue_id: UUID | None,
    *,
    outdoors: bool,
) -> StoredDraft:
    """A join the pick made wrong ends in the same transaction, so the card never offers to add
    to a session its confirm wouldn't join."""
    row = await locked_pending(session, user_id, draft_id)
    if venue_id is not None:
        await _check_own(session, user_id, venue_id)
    row.athlete_venue_id = venue_id
    row.draft = {**row.draft, "outdoors": outdoors}
    if outdoors or await _is_elsewhere(session, user_id, row):
        row.extends_session_id = None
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
