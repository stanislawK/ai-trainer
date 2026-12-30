"""What a new draft is to the athlete's latest session in its sport (ADR-0014, B16) and what
its card asks: the same-session question (ticket #166) or a name's (ticket #397), and the gym it
is at (#976)."""

from uuid import UUID
from zoneinfo import ZoneInfo

from ai_trainer.application.reply.shared import ReplyServices
from ai_trainer.domain.chat import ChatMessage
from ai_trainer.domain.clarification import (
    NEW_SESSION_OPTION,
    SAME_SESSION_ADD_COPY_KEY,
    SAME_SESSION_NEW_COPY_KEY,
    ChoiceOption,
    Clarification,
)
from ai_trainer.domain.conversation import LOG_KIND
from ai_trainer.domain.training import (
    Continuity,
    SessionDraft,
    SessionSpan,
    continuity,
)


async def session_continuity(
    user_id: UUID,
    message: ChatMessage,
    sport_id: str,
    draft: SessionDraft,
    services: ReplyServices,
    *,
    venue_id: UUID | None = None,
) -> tuple[Continuity, SessionSpan | None]:
    """What the log is to the athlete's latest session in the sport (ADR-0014): an addition to
    it when sent within the merge window of its latest log, on a day and at a gym the draft can
    belong to (B16); a question when sent later on its day (ticket #166); else a session of its
    own."""
    latest = await services.sessions.latest_in_sport(user_id, sport_id)
    if latest is None:
        return "new", None
    return (
        continuity(draft, message.created_at, latest, services.merge_window, venue_id=venue_id),
        latest,
    )


async def settle_draft(
    user_id: UUID,
    sport_id: str,
    draft: SessionDraft,
    *,
    kind: Continuity,
    latest: SessionSpan | None,
    services: ReplyServices,
) -> tuple[SessionDraft, Clarification | None]:
    """The draft with what its sport's settler knows filled in (ticket #397), and the first
    question its card asks. One at a time (ADR-0015 invariant 1): the same-session one first,
    and a name's when its answer comes, so no shortlist is read and Jev isn't asked for a name
    then (ticket #399)."""
    settler = services.settlers.get(sport_id)
    same_session_first = kind == "ask" and latest is not None
    settled = (
        draft
        if settler is None
        else await settler.settle(user_id, draft, pick=not same_session_first)
    )
    if same_session_first and latest is not None:
        return settled, same_session_question(draft, latest, services)
    if settler is None:
        return settled, None
    return settled, await settler.next_question(user_id, settled)


def same_session_question(
    draft: SessionDraft, session: SessionSpan, services: ReplyServices
) -> Clarification:
    """The question on the draft's card (ticket #166): "Add to the session at HH:MM", the
    session's first log in the draft's own timezone, or "New session". The card's Discard is
    the way out, so there is no "let me type instead"."""
    question = services.conversation.same_session_question()
    started = session.first_logged_at.astimezone(ZoneInfo(draft.timezone))
    return Clarification(
        question=question.text,
        options=(
            ChoiceOption(
                id=str(session.id),
                copy_key=SAME_SESSION_ADD_COPY_KEY,
                params={"time": f"{started:%H:%M}"},
            ),
            ChoiceOption(id=NEW_SESSION_OPTION, copy_key=SAME_SESSION_NEW_COPY_KEY),
        ),
        allow_free_text=False,
        pending=LOG_KIND,
    )


def draft_gym(
    draft: SessionDraft,
    *,
    named: UUID | None,
    kind: Continuity,
    latest: SessionSpan | None,
) -> UUID | None:
    """The gym a new draft is at (ADR-0027): the athlete's own gym its log names, else the one
    of the session it joins, unless it is outdoors or names a gym not saved yet (#976)."""
    if named is not None:
        return named
    if kind != "join" or latest is None or draft.outdoors or draft.new_gym_name is not None:
        return None
    return latest.athlete_venue_id


async def reread_for_gym(
    user_id: UUID,
    sport_id: str,
    draft: SessionDraft,
    athlete_venue_id: UUID | None,
    services: ReplyServices,
) -> SessionDraft:
    """Rereads venue-dependent payload fields for the gym a draft is at (#974, #976)."""
    if athlete_venue_id is None or services.gyms is None:
        return draft
    spec = services.sports.get(sport_id).extraction
    if spec is None or spec.reread_for_venue is None:
        return draft
    saved_gyms = await services.gyms.list(user_id)
    venue = next((gym for gym in saved_gyms if gym.id == athlete_venue_id), None)
    reread = spec.reread_for_venue(draft.payload, venue)
    return draft.model_copy(update={"payload": reread.model_dump(mode="json")})


async def only_gym_for_draft(
    user_id: UUID,
    sport_id: str,
    draft: SessionDraft,
    services: ReplyServices,
) -> UUID | None:
    """Returns the athlete's only gym that fits `draft` via its sport's settler (#980)."""
    if draft.outdoors or draft.new_gym_name is not None:
        return None
    settler = services.venue_settlers.get(sport_id)
    if settler is None:
        return None
    return await settler.only_gym(user_id, draft)
