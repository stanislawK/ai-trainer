"""A sport's extraction and the save of a reply's parts: the pending draft the athlete confirms
later (PRD-0004 B1, F2, ADR-0022), offered as an addition to their latest session in its sport
when it came close after it (B16, ADR-0014) or asking whether it is that session when it came
later that day (ticket #166), or the question of its readings when the extraction can't read
the log safely (B17, ticket #164)."""

from collections.abc import Sequence
from uuid import UUID
from zoneinfo import ZoneInfo

from ai_trainer.application.ports.conversation import ReplyContext
from ai_trainer.application.reply.copy_session import copy_past_session
from ai_trainer.application.reply.photo_fill import fill_empty_photo_draft
from ai_trainer.application.reply.save import draft_failed, save
from ai_trainer.application.reply.settle import (
    same_session_question,
    session_continuity,
    settle_draft,
)
from ai_trainer.application.reply.shared import (
    Answer,
    ReplyFailed,
    ReplyServices,
)
from ai_trainer.application.reply.store_draft import store_draft
from ai_trainer.application.reply.venue_proposal import confirmed_arrival
from ai_trainer.domain.chat import ChatRole
from ai_trainer.domain.clarification import ChoiceOption, Clarification
from ai_trainer.domain.conversation import LOG_KIND
from ai_trainer.domain.copy_request import parse_copy_session_request
from ai_trainer.domain.sports.base import ExtractionQuestion
from ai_trainer.domain.training import SessionDraft
from ai_trainer.domain.venues import Venue, match_gym

__all__ = [
    "copy_past_session",
    "draft_failed",
    "extract",
    "fill_empty_photo_draft",
    "recent_context",
    "same_session_question",
    "save",
    "session_continuity",
    "settle_draft",
    "store_draft",
]


async def recent_context(user_id: UUID, sport_id: str, services: ReplyServices) -> tuple[str, ...]:
    """The sport's context from the athlete's latest sessions in it, as its plugin reads it
    (ticket #164); none for a plugin that reads none."""
    spec = services.sports.get(sport_id).extraction
    if spec is None or spec.recent is None:
        return ()
    return spec.recent(
        await services.sessions.recent_payloads(user_id, sport_id, services.recent_sessions)
    )


async def _own_gyms(user_id: UUID, sport_id: str, services: ReplyServices) -> Sequence[Venue]:
    """The athlete's gyms, for a sport done at one (ADR-0027, #976)."""
    if services.gyms is None or not services.sports.get(sport_id).has_venue:
        return ()
    return await services.gyms.list(user_id)


async def extract(
    context: ReplyContext,
    sport_id: str,
    services: ReplyServices,
    *,
    answer: ChoiceOption | None = None,
    may_ask: bool = True,
) -> Answer | ReplyFailed:
    """The sport's extraction, as a draft in the athlete's timezone (ADR-0014, ADR-0022) under
    a fixed intro line, or as the question it asks instead, unless it `may_ask` not or carries
    the option the athlete picked on it (`answer`, ticket #164). The first log after a confirmed
    arrival is at its gym and in its discipline, unless its message says otherwise (#1026). A
    failed call ends the reply; nothing of it is kept."""
    if answer is None and may_ask:
        tz = ZoneInfo(context.timezone)
        local_today = context.now.astimezone(tz).date()
        copy_req = parse_copy_session_request(
            context.message,
            today=local_today,
            has_open_clarification=context.has_open_copy_card and sport_id in services.copiers,
            inherited_target=context.open_copy_target,
            history_user_turns=tuple(
                (msg.text, msg.created_at.astimezone(tz).date())
                for msg in context.history
                if msg.role is ChatRole.USER
            ),
        )
        if copy_req is not None:
            return await copy_past_session(
                context,
                sport_id=sport_id,
                source_date=copy_req.source_date,
                target_date=copy_req.target_date,
                date_source=copy_req.date_source,
                filter_hint=copy_req.filter_hint,
                services=services,
            )
    gyms = await _own_gyms(context.user_id, sport_id, services)
    arrival = await confirmed_arrival(context, sport_id, gyms, services)
    # The athlete's own answer about this log comes before what they said on arriving (#1026).
    discipline = arrival.discipline if answer is None else None
    answers = () if answer is None else (answer.id,)
    if discipline is not None:
        answers = (discipline.value,)
    extraction = await services.conversation.extract(
        context,
        sport_id,
        recent=await recent_context(context.user_id, sport_id, services),
        answers=answers,
        may_ask=may_ask,
        gyms=gyms,
    )
    if extraction.output is None:
        return ReplyFailed(outcome=extraction.outcome)
    if isinstance(extraction.output, ExtractionQuestion):
        # The template can only draft when it may not ask or carries the athlete's answer.
        assert may_ask
        assert not answers
        return _reading_question(sport_id, extraction.output, services)
    spec = services.sports.get(sport_id).extraction
    assert spec is not None  # the plan only sends sports that name an extraction
    # The athlete's pick holds whatever the model made of it (ADR-0015 invariant 4).
    output = extraction.output if answer is None else extraction.output.answered(answer)
    if discipline is not None:
        output = output.at_discipline(discipline)
    # The session's own length and effort, as its plugin reads them (ticket #622).
    envelope = output.envelope()
    named = output.gym_name()
    gym = arrival.gym_for(named, match_gym(named, gyms, context.message))
    draft = SessionDraft(
        occurred_on=output.occurred_on,
        date_source=output.date_source,
        timezone=context.timezone,
        duration_min=envelope.duration_min,
        rpe=envelope.rpe,
        new_gym_name=gym if isinstance(gym, str) else None,
        payload=output.to_payload().model_dump(mode="json"),
    )
    intro = services.conversation.draft_ready()
    return Answer(
        intro.text,
        extraction.template,
        (sport_id,),
        draft=(sport_id, draft, spec.payload_version),
        venue_id=gym.id if isinstance(gym, Venue) else None,
    )


def _reading_question(
    sport_id: str, question: ExtractionQuestion, services: ReplyServices
) -> Answer:
    """The question's fixed line, and the question with one option per reading, likeliest
    first, cut to `max_clarification_options` (ADR-0015). Nothing but the question is written
    before the tap (invariant 3)."""
    fixed = services.conversation.reading_question()
    return Answer(
        fixed.text,
        fixed.template,
        (sport_id,),
        question=Clarification(
            question=fixed.text,
            options=question.options()[: services.max_clarification_options],
            pending=LOG_KIND,
            sport=sport_id,
        ),
    )
