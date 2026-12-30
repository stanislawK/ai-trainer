"""The athlete's gym pick on a pending draft's card (ADR-0027, ADR-0014's 2026-12-26 table,
#970). One transaction on the `AsyncSession` it is given, locked draft first as every draft
change is (`session_draft_lifecycle`)."""

from collections.abc import Callable, Sequence
from datetime import datetime
from uuid import UUID

import psycopg
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.orm import (
    AthleteVenueOrm,
    ClarificationOrm,
    SessionDraftOrm,
    TrainingSessionOrm,
    UserOrm,
)
from ai_trainer.adapters.orm.training import DRAFT_VENUE_KEY
from ai_trainer.adapters.orm.venues import VENUE_NAME_KEY
from ai_trainer.adapters.session_draft_rows import (
    OPEN,
    close_question,
    load_venue,
    locked_pending,
    reread_draft_payload,
    with_span,
)
from ai_trainer.adapters.venue_repository import _to_domain as venue_to_domain
from ai_trainer.application.ports.drafts import GymAnswer, GymSettle
from ai_trainer.domain.clarification import (
    NEW_SESSION_OPTION,
    SAME_SESSION_PURPOSE,
    VENUE_PURPOSE,
    Clarification,
)
from ai_trainer.domain.sports.base import ExtractionSpec
from ai_trainer.domain.training import SessionDraft, StoredDraft, gym_fits
from ai_trainer.domain.venues import VenueNotFoundError


async def resolve_new_gym(
    session: AsyncSession,
    user_id: UUID,
    name: str,
    *,
    created_at: datetime,
    disciplines: Sequence[str] = (),
) -> AthleteVenueOrm:
    """Returns the athlete's existing gym matching `name` (case-insensitive) or inserts a new
    one with `disciplines` and empty grading inside a savepoint so a racing insert never aborts
    the confirm transaction (#975, ADR-0027). Existing matches take `FOR KEY SHARE` so a concurrent
    `venues.remove` waits instead of deleting the gym before confirm flushes."""
    for _attempt in range(2):
        existing = await _find_by_name(session, user_id, name, for_key_share=True)
        if existing is not None:
            return existing
        venue = AthleteVenueOrm(
            user_id=user_id,
            name=name,
            disciplines=list(disciplines),
            boulder_grading=None,
            route_grading=None,
            created_at=created_at,
            updated_at=created_at,
        )
        try:
            async with session.begin_nested():
                session.add(venue)
                await session.flush()
        except IntegrityError as error:
            cause = error.orig
            if isinstance(cause, psycopg.Error) and cause.diag.constraint_name == VENUE_NAME_KEY:
                existing = await _find_by_name(session, user_id, name, for_key_share=True)
                if existing is not None:
                    return existing
                continue
            raise
        return venue
    raise RuntimeError("Could not resolve gym")  # pragma: no cover -- race guard


async def set_gym(
    session: AsyncSession,
    user_id: UUID,
    draft_id: UUID,
    venue_id: UUID | None,
    *,
    outdoors: bool,
    new_gym_name: str | None = None,
    answers: GymAnswer | None = None,
    spec_of: Callable[[str], ExtractionSpec] | None = None,
) -> StoredDraft:
    """A join the pick made wrong ends in the same transaction, so the card never offers to add
    to a session its confirm wouldn't join, and an open same-session question whose offered
    session no longer fits is abandoned too (#973). When the sport rereads grades by venue
    (#974), the draft's payload is reread against the picked gym (or `None` outdoors / pending
    new gym). A `new_gym_name` matching a saved gym (ignoring case) reuses it immediately
    (#975). The draft's open gym question closes with the pick, answered by the tap it
    `answers` or abandoned (#981). `users` is locked first, as in `confirm`: closing the question
    rewrites a row under the draft's lock, and `users.delete` goes the other way."""
    await session.scalar(
        select(UserOrm.id).where(UserOrm.id == user_id).with_for_update(key_share=True)
    )
    row = await locked_pending(session, user_id, draft_id)
    await _close_gym_question(session, user_id, draft_id, answers)
    pending_name: str | None = None
    if new_gym_name is not None:
        existing = await _find_by_name(session, user_id, new_gym_name)
        if existing is not None:
            venue_id, outdoors = existing.id, False
        else:
            venue_id, outdoors, pending_name = None, False, new_gym_name
    elif venue_id is not None:
        await _check_own(session, user_id, venue_id)
    row.athlete_venue_id = venue_id
    row.draft = {**row.draft, "outdoors": outdoors, "new_gym_name": pending_name}
    if spec_of is not None:
        spec = spec_of(row.sport_id)
        if spec.reread_for_venue is not None:
            venue = (
                None
                if outdoors or pending_name is not None
                else await load_venue(session, user_id, venue_id)
            )
            updated = reread_draft_payload(row.draft, venue, spec)
            if updated is not None:
                row.draft = updated
                row.payload_version = spec.payload_version
    if outdoors or pending_name is not None or await _is_elsewhere(session, user_id, row):
        row.extends_session_id = None
    await _abandon_unfitting_same_session(
        session, user_id, draft_id, venue_id, outdoors=outdoors, drop_all=pending_name is not None
    )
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


async def _close_gym_question(
    session: AsyncSession, user_id: UUID, draft_id: UUID, answers: GymAnswer | None
) -> None:
    if answers is not None:
        await close_question(
            session,
            user_id,
            draft_id,
            answers.clarification_id,
            answers.option_id,
            closed_at=answers.answered_at,
        )
        return
    await session.execute(
        update(ClarificationOrm)
        .where(
            ClarificationOrm.user_id == user_id,
            ClarificationOrm.draft_id == draft_id,
            ClarificationOrm.purpose == VENUE_PURPOSE,
            ClarificationOrm.status == OPEN,
        )
        .values(status="abandoned", answered_at=None)
    )


async def apply_settled_gym(
    session: AsyncSession,
    user_id: UUID,
    row: SessionDraftOrm,
    settle_gym: GymSettle,
    *,
    spec_of: Callable[[str], ExtractionSpec] | None = None,
) -> Clarification | None:
    """Runs `settle_gym` on the locked draft and current `athlete_venues` rows on a "New session"
    settle: sets the only gym that fits (#980), or returns the question to ask (#981). Takes
    `FOR KEY SHARE` scoped to `user_id` ordered by `id`; caller must already hold `users`
    (`FOR KEY SHARE`) before `session_drafts` (`FOR UPDATE`)."""
    draft = SessionDraft.model_validate(row.draft)
    if row.athlete_venue_id is not None or draft.outdoors or draft.new_gym_name is not None:
        return None
    with session.no_autoflush:
        venue_rows = (
            await session.scalars(
                select(AthleteVenueOrm)
                .where(AthleteVenueOrm.user_id == user_id)
                .order_by(AthleteVenueOrm.id)
                .with_for_update(key_share=True)
            )
        ).all()
    venue = settle_gym(draft, [venue_to_domain(venue_row) for venue_row in venue_rows])
    if venue is None or isinstance(venue, Clarification):
        return venue
    row.athlete_venue_id = venue.id
    if spec_of is not None:
        spec = spec_of(row.sport_id)
        updated = reread_draft_payload(row.draft, venue, spec)
        if updated is not None:
            row.draft = updated
            row.payload_version = spec.payload_version
    return None


async def apply_joined_gym(
    session: AsyncSession,
    user_id: UUID,
    row: SessionDraftOrm,
    draft: SessionDraft,
    session_venue_id: UUID | None,
    *,
    spec_of: Callable[[str], ExtractionSpec] | None = None,
) -> None:
    """Inherits the joined session's gym when the draft has none and names no new gym (#976)."""
    if (
        row.athlete_venue_id is not None
        or draft.new_gym_name is not None
        or session_venue_id is None
    ):
        return
    row.athlete_venue_id = session_venue_id
    if spec_of is not None:
        spec = spec_of(row.sport_id)
        if spec.reread_for_venue is not None and not draft.outdoors:
            venue = await load_venue(session, user_id, row.athlete_venue_id)
            updated = reread_draft_payload(row.draft, venue, spec)
            if updated is not None:
                row.draft = updated
                row.payload_version = spec.payload_version


async def fits_session_gym(
    session: AsyncSession,
    user_id: UUID,
    venue_id: UUID | None,
    draft: SessionDraft,
    session_venue_id: UUID | None,
) -> bool:
    """`gym_fits` for a draft that may name a new gym: at a session's gym only when that gym has
    taken the same name since, which is the one its confirm would use (#976)."""
    if draft.new_gym_name is None or session_venue_id is None:
        return gym_fits(venue_id, draft.outdoors, session_venue_id)
    named = await _find_by_name(session, user_id, draft.new_gym_name)
    return named is not None and named.id == session_venue_id


async def _find_by_name(
    session: AsyncSession, user_id: UUID, name: str, *, for_key_share: bool = False
) -> AthleteVenueOrm | None:
    statement = select(AthleteVenueOrm).where(
        AthleteVenueOrm.user_id == user_id,
        func.lower(AthleteVenueOrm.name) == func.lower(name),
    )
    if for_key_share:
        statement = statement.with_for_update(key_share=True)
    return await session.scalar(statement)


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
    drop_all: bool = False,
) -> None:
    """Abandons any open same-session question on `draft_id` whose offered session is gone or
    no longer fits the picked gym (ADR-0014, #973), or all of them for a pending new gym
    (#975)."""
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
            if drop_all or outdoors:
                question.status = "abandoned"
                question.answered_at = None
                continue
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
            if found is None or not gym_fits(venue_id, outdoors, found[0]):
                question.status = "abandoned"
                question.answered_at = None
