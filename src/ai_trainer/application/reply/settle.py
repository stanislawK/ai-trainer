"""What a new draft is to the athlete's latest session in its sport (ADR-0014, B16) and what
its card asks: the same-session question (ticket #166), a name's (ticket #397) or which gym it
was at (#981), and the gym it is at (#976)."""

from collections.abc import Iterable, Sequence
from uuid import UUID
from zoneinfo import ZoneInfo

from ai_trainer.application.reply.shared import ReplyServices
from ai_trainer.domain.chat import ChatMessage
from ai_trainer.domain.clarification import (
    ANOTHER_GYM_OPTION,
    NEW_SESSION_OPTION,
    OUTDOORS_OPTION,
    SAME_SESSION_ADD_COPY_KEY,
    SAME_SESSION_NEW_COPY_KEY,
    VENUE_ANOTHER_GYM_COPY_KEY,
    VENUE_GYM_COPY_KEY,
    VENUE_OUTDOORS_COPY_KEY,
    VENUE_PURPOSE,
    ChoiceOption,
    Clarification,
    StoredClarification,
)
from ai_trainer.domain.conversation import LOG_KIND
from ai_trainer.domain.training import (
    Continuity,
    SessionDraft,
    SessionSpan,
    continuity,
)
from ai_trainer.domain.venues import Venue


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


def venue_question(gyms: Sequence[Venue], services: ReplyServices) -> Clarification | None:
    """The question on the draft's card (B29, ADR-0015, ticket #981): the gyms that fit, cut so
    that with "Outdoors" and "Another gym" they stay within the option limit; `None` when that
    leaves no gym to offer."""
    offered = gyms[: max(services.max_clarification_options - 2, 0)]
    if not offered:
        return None
    return Clarification(
        question=services.conversation.venue_question().text,
        options=(
            *(ChoiceOption(id=str(gym.id), copy_key=VENUE_GYM_COPY_KEY) for gym in offered),
            ChoiceOption(id=OUTDOORS_OPTION, copy_key=VENUE_OUTDOORS_COPY_KEY),
            ChoiceOption(id=ANOTHER_GYM_OPTION, copy_key=VENUE_ANOTHER_GYM_COPY_KEY),
        ),
        pending=LOG_KIND,
        on_card=VENUE_PURPOSE,
    )


def gym_answered(questions: Iterable[StoredClarification], draft_id: UUID) -> bool:
    """Whether the athlete closed a gym question on this draft's card, which isn't asked again
    (ADR-0015, #981). One dropped by an edit or a sport change has no answer, so it may be."""
    return any(
        question.draft_id == draft_id
        and question.purpose == VENUE_PURPOSE
        and question.answer_option_ids is not None
        for question in questions
    )


async def settle_gym(
    user_id: UUID,
    sport_id: str,
    draft: SessionDraft,
    *,
    named: UUID | None,
    kind: Continuity,
    latest: SessionSpan | None,
    asks: Clarification | None,
    services: ReplyServices,
    may_ask: bool = True,
) -> tuple[SessionDraft, UUID | None, Clarification | None]:
    """The draft reread for the gym it is at, that gym, and the question its card asks: `asks`,
    or, for a session of its own that several gyms fit, which one it was at (#981). One question
    at a time (ADR-0015 invariant 1), so a draft that already asks one doesn't ask this."""
    venue_id = draft_gym(draft, named=named, kind=kind, latest=latest)
    settler = services.venue_settlers.get(sport_id)
    if venue_id is None and kind == "new" and settler is not None:
        venue_id = await settler.only_gym(user_id, draft)
        if venue_id is None and asks is None and may_ask:
            asks = venue_question(await settler.several_gyms(user_id, draft), services)
    return await reread_for_gym(user_id, sport_id, draft, venue_id, services), venue_id, asks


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
