from collections.abc import Callable
from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.clarification_repository import _to_domain
from ai_trainer.adapters.orm import AthleteVenueOrm, ClarificationOrm, UserOrm
from ai_trainer.adapters.session_draft_gym import resolve_new_gym
from ai_trainer.adapters.session_draft_rows import OPEN
from ai_trainer.domain.clarification import (
    ANOTHER_GYM_OPTION,
    CONFIRM_OPTION,
    VENUE_PROPOSAL_PURPOSE,
    Clarification,
    ClarificationNotFoundError,
    ClarificationResolvedError,
    StoredClarification,
    UnknownOptionError,
)
from ai_trainer.domain.venues import VenueNotFoundError, VenueProposal


class SqlAlchemyVenueProposalRepository:
    """Implements `VenueProposalsPort` (ADR-0015, ADR-0027, #1026, #1028)."""

    def __init__(self, session_factory: Callable[[], AsyncSession]) -> None:
        self._session_factory = session_factory

    async def confirm(
        self,
        user_id: UUID,
        clarification_id: UUID,
        *,
        confirmed_at: datetime,
        option_id: str = CONFIRM_OPTION,
        gym_name: str | None = None,
    ) -> StoredClarification:
        """The option is checked again on the locked row, which another tab may have changed."""
        async with self._session_factory() as session:
            row = await _locked_open(session, user_id, clarification_id)
            question = Clarification.model_validate(row.clarification)
            offered = {option.id for option in question.options} - {ANOTHER_GYM_OPTION}
            if option_id not in offered:
                raise UnknownOptionError(option_id)
            proposal = VenueProposal.model_validate(question.context)
            if option_id != CONFIRM_OPTION:
                proposal = proposal.picked(option_id)
            elif gym_name is not None and gym_name != proposal.name:
                proposal = proposal.edited(gym_name)
            gym = await _gym_of(session, user_id, proposal, confirmed_at)
            update: dict[str, object] = {"venue_id": gym.id}
            if option_id != CONFIRM_OPTION:
                update["name"] = gym.name
            confirmed = proposal.model_copy(update=update)
            row.clarification = question.model_copy(
                update={"context": confirmed.model_dump(mode="json")}
            ).model_dump(mode="json")
            row.status = "answered"
            row.answer_option_ids = [option_id]
            row.answered_at = confirmed_at
            return await _saved(session, row)

    async def keep_open(
        self, user_id: UUID, clarification_id: UUID, question: Clarification
    ) -> StoredClarification:
        async with self._session_factory() as session:
            row = await _locked_open(session, user_id, clarification_id)
            row.clarification = question.model_dump(mode="json")
            return await _saved(session, row)


async def _locked_open(
    session: AsyncSession, user_id: UUID, clarification_id: UUID
) -> ClarificationOrm:
    """`users` is locked first, as in a draft's confirm, then the question, so a second confirm
    waits and finds it answered."""
    await session.scalar(
        select(UserOrm.id).where(UserOrm.id == user_id).with_for_update(key_share=True)
    )
    row = await session.scalar(
        select(ClarificationOrm)
        .where(
            ClarificationOrm.id == clarification_id,
            ClarificationOrm.user_id == user_id,
            ClarificationOrm.purpose == VENUE_PROPOSAL_PURPOSE,
        )
        .with_for_update()
    )
    if row is None:
        raise ClarificationNotFoundError(clarification_id)
    if row.status != OPEN:
        raise ClarificationResolvedError(clarification_id)
    return row


async def _saved(session: AsyncSession, row: ClarificationOrm) -> StoredClarification:
    # Flushed, not read after the commit: a committed row's attributes expire.
    await session.flush()
    stored = _to_domain(row)
    await session.commit()
    return stored


async def _gym_of(
    session: AsyncSession, user_id: UUID, proposal: VenueProposal, confirmed_at: datetime
) -> AthleteVenueOrm:
    """The athlete's own gym the question matched, or the one of its name, created if new."""
    if proposal.venue_id is None:
        return await resolve_new_gym(
            session,
            user_id,
            proposal.name,
            created_at=confirmed_at,
            disciplines=(proposal.discipline.value,),
        )
    own = await session.scalar(
        select(AthleteVenueOrm)
        .where(AthleteVenueOrm.id == proposal.venue_id, AthleteVenueOrm.user_id == user_id)
        .with_for_update(read=True, key_share=True)
    )
    if own is None:
        raise VenueNotFoundError
    return own
