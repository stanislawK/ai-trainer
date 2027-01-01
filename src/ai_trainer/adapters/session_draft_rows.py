"""Shared draft lifecycle constants, row-to-domain conversion, row locks, and clarification
card helpers (ADR-0022, tickets #166, #397)."""

from collections.abc import Callable, Mapping
from datetime import datetime
from uuid import UUID

from pydantic import JsonValue
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.orm import (
    AthleteVenueOrm,
    ClarificationOrm,
    PlanSessionOrm,
    SessionDraftOrm,
    TrainingSessionOrm,
    UserOrm,
)
from ai_trainer.adapters.training_session_repository import spans_of
from ai_trainer.adapters.venue_repository import _to_domain as venue_to_domain
from ai_trainer.domain.clarification import Clarification, ClarificationResolvedError
from ai_trainer.domain.sports.base import ExtractionSpec
from ai_trainer.domain.training import (
    DraftConfirmedError,
    DraftDiscardedError,
    DraftNotFoundError,
    DraftStatus,
    SessionDraft,
    SessionSpan,
    StoredDraft,
)
from ai_trainer.domain.venues import Venue

PENDING: DraftStatus = "pending"
CONFIRMED: DraftStatus = "confirmed"
DISCARDED: DraftStatus = "discarded"
# A question on a draft's card is open until the athlete picks (ticket #166).
OPEN = "open"
# "Let me type instead" on a card's question: answered with no option (ticket #397).
SKIPPED: list[str] = []


def to_domain(row: SessionDraftOrm, spans: Mapping[UUID, SessionSpan]) -> StoredDraft:
    extends = None if row.extends_session_id is None else spans.get(row.extends_session_id)
    return StoredDraft.model_validate(
        {
            "id": row.id,
            "conversation_id": row.conversation_id,
            "message_id": row.message_id,
            "sport_id": row.sport_id,
            "draft": SessionDraft.model_validate(row.draft),
            "payload_version": row.payload_version,
            "status": row.status,
            "session_id": row.session_id,
            "extends": extends,
            "template_id": row.template_id,
            "template_version": row.template_version,
            "athlete_venue_id": row.athlete_venue_id,
            "plan_session_id": row.plan_session_id,
            "created_at": row.created_at,
        }
    )


async def with_span(session: AsyncSession, user_id: UUID, row: SessionDraftOrm) -> StoredDraft:
    ids = [] if row.extends_session_id is None else [row.extends_session_id]
    return to_domain(row, await spans_of(session, user_id, ids))


async def locked_draft(session: AsyncSession, user_id: UUID, draft_id: UUID) -> SessionDraftOrm:
    row = await session.scalar(
        select(SessionDraftOrm)
        .where(SessionDraftOrm.id == draft_id, SessionDraftOrm.user_id == user_id)
        .with_for_update()
    )
    if row is None:
        raise DraftNotFoundError(draft_id)
    return row


async def locked_pending(session: AsyncSession, user_id: UUID, draft_id: UUID) -> SessionDraftOrm:
    row = await locked_draft(session, user_id, draft_id)
    if row.status == CONFIRMED:
        raise DraftConfirmedError(draft_id)
    if row.status == DISCARDED:
        raise DraftDiscardedError(draft_id)
    return row


def ask(
    session: AsyncSession, row: SessionDraftOrm, asks: Clarification | None, at: datetime
) -> None:
    """A question on the draft's card, added in the draft's own transaction (ticket #166)."""
    if asks is None:
        return
    session.add(
        ClarificationOrm(
            user_id=row.user_id,
            conversation_id=row.conversation_id,
            message_id=row.message_id,
            draft_id=row.id,
            purpose=asks.card_purpose,
            clarification=asks.model_dump(mode="json"),
            status=OPEN,
            created_at=at,
        )
    )


async def close_question(
    session: AsyncSession,
    user_id: UUID,
    draft_id: UUID,
    clarification_id: UUID,
    option_id: str | None,
    *,
    closed_at: datetime,
) -> None:
    """Moves the question off `open` with one conditional UPDATE, so two taps at once close it
    once: answered with `option_id`, or abandoned with `None`. The athlete's own skip stores an
    empty answer, which a question dropped by an edit or a sport change (no answer) never has,
    so only a skip keeps its name from being asked again on the card (ticket #397)."""
    closed = await session.scalar(
        update(ClarificationOrm)
        .where(
            ClarificationOrm.user_id == user_id,
            ClarificationOrm.id == clarification_id,
            ClarificationOrm.draft_id == draft_id,
            ClarificationOrm.status == OPEN,
        )
        .values(
            status="abandoned" if option_id is None else "answered",
            answer_option_ids=SKIPPED if option_id is None else [option_id],
            answered_at=closed_at,
        )
        .returning(ClarificationOrm.id)
    )
    if closed is None:
        raise ClarificationResolvedError(clarification_id)


async def flush_with_venue_fallback(
    session: AsyncSession,
    row: SessionDraftOrm,
    *,
    spec_of: Callable[[str], ExtractionSpec] | None = None,
) -> None:
    """Flushes `row`, acquiring FK locks in `users` -> `training_sessions` -> `athlete_venues`
    order (matching `users.delete` and `venues.remove`) before clearing a gone inherited gym.
    Callers must not hold a `session_drafts` lock unless `users` is already locked."""
    if row.athlete_venue_id is not None:
        with session.no_autoflush:
            await session.scalar(
                select(UserOrm.id).where(UserOrm.id == row.user_id).with_for_update(key_share=True)
            )
            if row.extends_session_id is not None:
                await session.scalar(
                    select(TrainingSessionOrm.id)
                    .where(
                        TrainingSessionOrm.id == row.extends_session_id,
                        TrainingSessionOrm.user_id == row.user_id,
                    )
                    .with_for_update(key_share=True)
                )
            still_there = await session.scalar(
                select(AthleteVenueOrm.id)
                .where(
                    AthleteVenueOrm.id == row.athlete_venue_id,
                    AthleteVenueOrm.user_id == row.user_id,
                )
                .with_for_update(key_share=True)
            )
        if still_there is None:
            row.athlete_venue_id = None
            if spec_of is not None:
                spec = spec_of(row.sport_id)
                reread = reread_draft_payload(row.draft, None, spec)
                if reread is not None:
                    row.draft = reread
                    row.payload_version = spec.payload_version
    await session.flush()


async def load_venue(session: AsyncSession, user_id: UUID, venue_id: UUID | None) -> Venue | None:
    """Reads `user_id`'s venue with a plain SELECT (no row lock), or `None` if absent."""
    if venue_id is None:
        return None
    with session.no_autoflush:
        row = await session.scalar(
            select(AthleteVenueOrm).where(
                AthleteVenueOrm.id == venue_id,
                AthleteVenueOrm.user_id == user_id,
            )
        )
    return None if row is None else venue_to_domain(row)


def reread_draft_payload(
    draft_json: Mapping[str, JsonValue], venue: Venue | None, spec: ExtractionSpec
) -> dict[str, JsonValue] | None:
    """Returns a copy of `draft_json` with venue-dependent fields reread, when the sport has one."""
    if spec.reread_for_venue is None:
        return None
    raw_payload = draft_json.get("payload")
    if not isinstance(raw_payload, Mapping):
        return None
    reread = spec.reread_for_venue(raw_payload, venue)
    return {**draft_json, "payload": reread.model_dump(mode="json")}


async def complete_plan_session(
    session: AsyncSession, user_id: UUID, plan_session_id: UUID | None
) -> None:
    """Marks the athlete's planned session completed when a linked draft confirms (ADR-0043)."""
    if plan_session_id is None:
        return
    plan_row = await session.scalar(
        select(PlanSessionOrm)
        .where(PlanSessionOrm.id == plan_session_id, PlanSessionOrm.user_id == user_id)
        .with_for_update()
    )
    if plan_row is not None:
        plan_row.status = "completed"
