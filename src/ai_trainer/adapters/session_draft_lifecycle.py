"""The lifecycle of a stored draft (ADR-0022): confirm, settle the same-session question, discard
and undo. Each function runs one transaction on the `AsyncSession` it is given and commits it;
`SqlAlchemySessionDraftRepository` opens the session and delegates here (ticket #346). Every
function locks the draft row first, then the training session, so two of them on one draft or
one session wait for each other."""

from collections.abc import Callable
from datetime import datetime
from uuid import UUID

from pydantic import JsonValue
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.activity_stores import ActivityStore
from ai_trainer.adapters.orm import (
    ChatMessageOrm,
    ClarificationOrm,
    SessionDraftOrm,
    TrainingSessionOrm,
    TrainingSessionSourceOrm,
    UserOrm,
)
from ai_trainer.adapters.session_draft_gym import (
    apply_joined_gym,
    apply_settled_gym,
    fits_session_gym,
    resolve_new_gym,
)
from ai_trainer.adapters.session_draft_rows import (
    CONFIRMED as CONFIRMED,
)
from ai_trainer.adapters.session_draft_rows import (
    DISCARDED as DISCARDED,
)
from ai_trainer.adapters.session_draft_rows import (
    OPEN as OPEN,
)
from ai_trainer.adapters.session_draft_rows import (
    PENDING as PENDING,
)
from ai_trainer.adapters.session_draft_rows import (
    SKIPPED as SKIPPED,
)
from ai_trainer.adapters.session_draft_rows import (
    ask as ask,
)
from ai_trainer.adapters.session_draft_rows import (
    close_question,
    complete_plan_session,
    load_venue,
    locked_draft,
    locked_pending,
    reread_draft_payload,
)
from ai_trainer.adapters.session_draft_rows import (
    to_domain as to_domain,
)
from ai_trainer.adapters.session_draft_rows import (
    with_span as with_span,
)
from ai_trainer.adapters.session_draft_undo import undo as undo
from ai_trainer.application.ports.activities import LoggedActivities
from ai_trainer.application.ports.drafts import GymSettle
from ai_trainer.domain.clarification import Clarification
from ai_trainer.domain.sports.base import ExtractionSpec
from ai_trainer.domain.training import (
    DraftAwaitingAnswerError,
    DraftConfirmedError,
    DraftDiscardedError,
    SessionDraft,
    StoredDraft,
    gym_fits,
    joins_day,
)

_CHAT_SOURCE = "chat"
# The envelope fields an addition to a session fills when the session has none (ticket #165).
_FILLED_FIELDS = ("started_at", "duration_min", "rpe", "feeling", "notes")


async def _awaits_answer(session: AsyncSession, user_id: UUID, draft_id: UUID) -> bool:
    """Whether a question on the user's draft's card is still open (ticket #166)."""
    open_id = await session.scalar(
        select(ClarificationOrm.id)
        .where(
            ClarificationOrm.user_id == user_id,
            ClarificationOrm.draft_id == draft_id,
            ClarificationOrm.status == OPEN,
        )
        .limit(1)
    )
    return open_id is not None


async def _extended(
    session: AsyncSession, user_id: UUID, row: SessionDraftOrm, draft: SessionDraft
) -> TrainingSessionOrm | None:
    """The session the draft extends, locked, while it exists, is in the draft's sport and
    the draft can still belong to its day (ADR-0014, ticket #165) and to its gym (#970)."""
    if row.extends_session_id is None:
        return None
    training = await session.scalar(
        select(TrainingSessionOrm)
        .where(
            TrainingSessionOrm.id == row.extends_session_id,
            TrainingSessionOrm.user_id == user_id,
        )
        .with_for_update()
    )
    if (
        training is None
        or training.sport_id != row.sport_id
        or not joins_day(draft, training.occurred_on)
        or not gym_fits(row.athlete_venue_id, draft.outdoors, training.athlete_venue_id)
    ):
        return None
    return training


async def _resolve_pending_new_gym(
    session: AsyncSession,
    user_id: UUID,
    row: SessionDraftOrm,
    draft: SessionDraft,
    training: TrainingSessionOrm | None,
    *,
    confirmed_at: datetime,
) -> tuple[SessionDraft, TrainingSessionOrm | None]:
    """Resolves `draft.new_gym_name` inside confirm and drops an unfitting extended session."""
    if draft.new_gym_name is None:
        return draft, training
    venue_row = await resolve_new_gym(session, user_id, draft.new_gym_name, created_at=confirmed_at)
    row.athlete_venue_id = venue_row.id
    row.draft = {**row.draft, "new_gym_name": None, "outdoors": False}
    updated = SessionDraft.model_validate(row.draft)
    if training is not None and not gym_fits(venue_row.id, False, training.athlete_venue_id):
        training = None
    return updated, training


async def confirm(
    session: AsyncSession,
    user_id: UUID,
    draft_id: UUID,
    *,
    confirmed_at: datetime,
    spec_of: Callable[[str], ExtractionSpec],
    store_of: Callable[[str], ActivityStore],
) -> StoredDraft:
    """One transaction (ADR-0022): the session, or the addition to the one the draft
    extends (B16), its source row with the log's original text (B2), the activities in the
    sport's `ActivityStore` (ADR-0032), and the draft's move to `confirmed`. Lock order:
    `users` (`FOR KEY SHARE`), `session_drafts` (`FOR UPDATE`), `training_sessions`
    (`FOR UPDATE`), then `athlete_venues` (savepoint insert for a pending new gym, #975)."""
    await session.scalar(
        select(UserOrm.id).where(UserOrm.id == user_id).with_for_update(key_share=True)
    )
    row = await locked_draft(session, user_id, draft_id)
    if row.status == DISCARDED:
        raise DraftDiscardedError(draft_id)
    if row.status == CONFIRMED:
        return await with_span(session, user_id, row)
    if await _awaits_answer(session, user_id, draft_id):
        raise DraftAwaitingAnswerError(draft_id)
    log = (
        await session.execute(
            select(ChatMessageOrm.text, ChatMessageOrm.created_at).where(
                ChatMessageOrm.id == row.message_id, ChatMessageOrm.user_id == user_id
            )
        )
    ).one()
    draft = SessionDraft.model_validate(row.draft)
    training = await _extended(session, user_id, row, draft)
    draft, training = await _resolve_pending_new_gym(
        session, user_id, row, draft, training, confirmed_at=confirmed_at
    )
    spec = spec_of(row.sport_id)
    if spec.reread_for_venue is not None:
        effective_venue_id = (
            row.athlete_venue_id
            if training is None
            else (training.athlete_venue_id or row.athlete_venue_id)
        )
        venue = None if draft.outdoors else await load_venue(session, user_id, effective_venue_id)
        updated = reread_draft_payload(row.draft, venue, spec)
        if updated is not None:
            row.draft = updated
            row.payload_version = spec.payload_version
            draft = SessionDraft.model_validate(updated)
    session_payload: dict[str, JsonValue] | None = None
    if training is None:
        # The session is gone, or the draft now names another day or gym: a session of its own.
        # Its payload is the sport store's to set, below.
        row.extends_session_id = None
        training = TrainingSessionOrm(
            user_id=user_id,
            sport_id=row.sport_id,
            occurred_on=draft.occurred_on,
            timezone=draft.timezone,
            started_at=draft.started_at,
            duration_min=draft.duration_min,
            rpe=draft.rpe,
            feeling=draft.feeling,
            notes=draft.notes,
            athlete_venue_id=row.athlete_venue_id,
            plan_session_id=row.plan_session_id,
            payload={},
            payload_version=row.payload_version,
            created_at=confirmed_at,
            updated_at=confirmed_at,
        )
        session.add(training)
    else:
        session_payload = training.payload
        training.payload_version = spec_of(row.sport_id).payload_version
        for name in _FILLED_FIELDS:
            if getattr(training, name) is None:
                setattr(training, name, getattr(draft, name))
        # Whichever of the two names the gym gives it to the other, so the row can show it.
        gym = training.athlete_venue_id or row.athlete_venue_id
        training.athlete_venue_id = row.athlete_venue_id = gym
        training.plan_session_id = training.plan_session_id or row.plan_session_id
        training.updated_at = confirmed_at
    await session.flush()
    source = TrainingSessionSourceOrm(
        user_id=user_id,
        session_id=training.id,
        raw_text=log.text,
        source=_CHAT_SOURCE,
        logged_at=log.created_at,
    )
    session.add(source)
    await session.flush()
    # The sport's activities, in its own tables or the payload (ADR-0032), with the source row
    # they came from.
    logged = LoggedActivities(
        session_id=training.id,
        source_id=source.id,
        session_payload=session_payload,
        addition=draft.payload,
    )
    training.payload = await store_of(row.sport_id).add(session, user_id, logged)
    row.status = CONFIRMED
    row.session_id = training.id
    row.resolved_at = confirmed_at
    await complete_plan_session(session, user_id, row.plan_session_id)
    await session.flush()
    await _ask_after_log(session, row, store_of(row.sport_id), logged, confirmed_at)
    confirmed = await with_span(session, user_id, row)
    await session.commit()
    return confirmed


async def _ask_after_log(
    session: AsyncSession,
    row: SessionDraftOrm,
    store: ActivityStore,
    logged: LoggedActivities,
    at: datetime,
) -> None:
    """The question the sport's store leaves after the log (ticket #431), stored in the confirm's
    transaction. It belongs to the athlete's message, not to the draft: the draft is confirmed and
    its card blocks on nothing."""
    asks = await store.ask(session, row.user_id, logged)
    if asks is None:
        return
    session.add(
        ClarificationOrm(
            user_id=row.user_id,
            conversation_id=row.conversation_id,
            message_id=row.message_id,
            draft_id=None,
            purpose=asks.pending,
            clarification=asks.model_dump(mode="json"),
            status=OPEN,
            created_at=at,
        )
    )


async def settle_session(
    session: AsyncSession,
    user_id: UUID,
    draft_id: UUID,
    clarification_id: UUID,
    option_id: str,
    *,
    extends_session_id: UUID | None,
    answered_at: datetime,
    asks: Clarification | None = None,
    spec_of: Callable[[str], ExtractionSpec] | None = None,
    settle_gym: GymSettle | None = None,
) -> StoredDraft:
    """One transaction (ticket #166): locks `users` (`FOR KEY SHARE`) before `session_drafts`
    (`FOR UPDATE`), matching `confirm` and `users.delete`. Moves the question from `open` to
    `answered` with one conditional UPDATE, extends the picked session when it fits (#970), or
    on "New session" applies `settle_gym` under lock when given: the only gym that fits (#980),
    or the question which one it was at (#981)."""
    await session.scalar(
        select(UserOrm.id).where(UserOrm.id == user_id).with_for_update(key_share=True)
    )
    row = await locked_pending(session, user_id, draft_id)
    await close_question(
        session, user_id, draft_id, clarification_id, option_id, closed_at=answered_at
    )
    extended = None
    if extends_session_id is not None:
        found = await session.execute(
            select(TrainingSessionOrm.id, TrainingSessionOrm.athlete_venue_id)
            .where(
                TrainingSessionOrm.id == extends_session_id,
                TrainingSessionOrm.user_id == user_id,
                TrainingSessionOrm.sport_id == row.sport_id,
            )
            .with_for_update()
        )
        picked = found.one_or_none()
        draft = SessionDraft.model_validate(row.draft)
        if picked and await fits_session_gym(
            session, user_id, row.athlete_venue_id, draft, picked.athlete_venue_id
        ):
            extended = picked.id
            await apply_joined_gym(
                session, user_id, row, draft, picked.athlete_venue_id, spec_of=spec_of
            )
    elif settle_gym is not None:
        gym_question = await apply_settled_gym(session, user_id, row, settle_gym, spec_of=spec_of)
        asks = gym_question if asks is None else asks
    ask(session, row, asks, answered_at)
    row.extends_session_id = extended
    await session.flush()
    settled = await with_span(session, user_id, row)
    await session.commit()
    return settled


async def settle_name(
    session: AsyncSession,
    user_id: UUID,
    draft_id: UUID,
    clarification_id: UUID,
    *,
    option_id: str | None,
    settle: Callable[[SessionDraft], SessionDraft],
    asks: Clarification | None,
    answered_at: datetime,
    typed_name: str | None = None,
) -> StoredDraft:
    """One transaction (ticket #397), locked and closed as `settle_session` is: the draft is
    read under the draft row's lock, so an edit racing the tap isn't lost, and the card's next
    question goes in with it. `typed_name` goes on the closed question for its row (#402)."""
    row = await locked_pending(session, user_id, draft_id)
    await close_question(
        session, user_id, draft_id, clarification_id, option_id, closed_at=answered_at
    )
    if typed_name is not None:
        closed = await session.execute(
            select(ClarificationOrm).where(
                ClarificationOrm.user_id == user_id, ClarificationOrm.id == clarification_id
            )
        )
        question = closed.scalar_one()
        question.clarification = {**question.clarification, "typed_name": typed_name}
    draft = SessionDraft.model_validate(row.draft)
    row.draft = settle(draft).model_dump(mode="json")
    ask(session, row, asks, answered_at)
    await session.flush()
    settled = await with_span(session, user_id, row)
    await session.commit()
    return settled


async def discard(
    session: AsyncSession, user_id: UUID, draft_id: UUID, *, discarded_at: datetime
) -> StoredDraft:
    """Marks the draft `discarded`; it writes no session (ADR-0022 invariant 3). The row is
    locked first, so a discard racing a confirm either finds it confirmed and is refused,
    or goes first and makes the confirm refuse."""
    row = await locked_draft(session, user_id, draft_id)
    if row.status == CONFIRMED:
        raise DraftConfirmedError(draft_id)
    if row.status == PENDING:
        row.status = DISCARDED
        row.resolved_at = discarded_at
    await session.flush()
    discarded = await with_span(session, user_id, row)
    await session.commit()
    return discarded
