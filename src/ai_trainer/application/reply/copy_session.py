"""Sport-agnostic reply orchestration for copying a past session by date (ADR-0006, ADR-0015,
ticket #953). Core code never branches on a sport name: it looks up
`services.copiers.get(sport_id)`."""

from collections.abc import Mapping, Sequence
from datetime import date
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import JsonValue

from ai_trainer.application.ports.conversation import ReplyContext, TemplateRef
from ai_trainer.application.ports.past_session_copy import CopyableSession
from ai_trainer.application.reply.shared import Answer, ReplyDone, ReplyServices, find_message
from ai_trainer.domain.chat import ChatMessage
from ai_trainer.domain.clarification import (
    COPY_SESSION_OPTION_COPY_KEY,
    COPY_SESSION_PURPOSE,
    ChoiceOption,
    Clarification,
    ClarificationNotFoundError,
    StoredClarification,
    UnknownOptionError,
)
from ai_trainer.domain.conversation import LOG_KIND
from ai_trainer.domain.copy_date import parse_past_date
from ai_trainer.domain.sports.base import DateSource
from ai_trainer.domain.training import SESSION_COPIED_TEMPLATE_ID

_DATE_SOURCES: Mapping[str, DateSource] = {
    "stated": "stated",
    "relative": "relative",
    "assumed_today": "assumed_today",
}


def _option_for(candidate: CopyableSession, timezone: str) -> ChoiceOption:
    local_start = candidate.first_logged_at.astimezone(ZoneInfo(timezone))
    params: dict[str, str] = {
        "time": f"{local_start:%H:%M}",
        "summary": candidate.summary,
    }
    if candidate.extra_count > 0:
        params["extra"] = str(candidate.extra_count)
    return ChoiceOption(
        id=str(candidate.session_id),
        copy_key=COPY_SESSION_OPTION_COPY_KEY,
        params=params,
    )


_PL_ASCII = str.maketrans("ąćęłńóśźż", "acelnoszz")


def _fold(text: str) -> str:
    return text.casefold().translate(_PL_ASCII)


def _narrow_candidates(
    candidates: Sequence[CopyableSession], filter_hint: str | None
) -> Sequence[CopyableSession]:
    if not filter_hint or len(candidates) <= 1:
        return candidates
    tokens = [token for token in _fold(filter_hint).split() if token]
    matched = [
        candidate
        for candidate in candidates
        if all(
            token in _fold(" ".join(candidate.exercise_names) or candidate.summary)
            for token in tokens
        )
    ]
    return matched if matched else candidates


async def copy_past_session(
    context: ReplyContext,
    *,
    sport_id: str,
    source_date: date | str,
    target_date: date | None = None,
    date_source: DateSource = "assumed_today",
    filter_hint: str | None = None,
    services: ReplyServices,
) -> Answer:
    """Drafts a copy of a saved session from `source_date` (an already-resolved `date` or a
    day-first / natural date expression resolved via `parse_past_date` in the athlete's
    timezone), asks a choice card when multiple sessions match, or returns a fixed fallback
    reply when no session matches or the sport has no copier registered. Makes zero LLM calls."""
    copier = services.copiers.get(sport_id)
    if copier is None:
        fixed = services.conversation.copy_session_gym_only()
        return Answer(fixed.text, fixed.template, (sport_id,))

    local_today = context.now.astimezone(ZoneInfo(context.timezone)).date()
    resolved_source = (
        parse_past_date(source_date, today=local_today)
        if isinstance(source_date, str)
        else source_date
    )
    if resolved_source is None:
        fixed = services.conversation.copy_session_not_found()
        return Answer(fixed.text, fixed.template, (sport_id,))

    candidates = _narrow_candidates(
        await copier.list_on_date(context.user_id, source_date=resolved_source),
        filter_hint,
    )
    if not candidates:
        fixed = services.conversation.copy_session_not_found()
        return Answer(fixed.text, fixed.template, (sport_id,))

    resolved_target = target_date if target_date is not None else local_today
    if len(candidates) == 1:
        copied_draft, payload_version = copier.build_draft(
            candidates[0],
            target_date=resolved_target,
            date_source=date_source,
            timezone=context.timezone,
        )
        intro = services.conversation.draft_ready()
        return Answer(
            intro.text,
            TemplateRef(id=SESSION_COPIED_TEMPLATE_ID, version=intro.template.version),
            (sport_id,),
            draft=(sport_id, copied_draft, payload_version),
            pre_settled=True,
        )

    fixed = services.conversation.copy_session_question()
    options = tuple(
        _option_for(candidate, context.timezone)
        for candidate in candidates[: services.max_clarification_options]
    )
    card_context: dict[str, JsonValue] = {
        "source_date": resolved_source.isoformat(),
        "target_date": resolved_target.isoformat(),
        "date_source": date_source,
    }
    if filter_hint:
        card_context["filter_hint"] = filter_hint
    return Answer(
        fixed.text,
        fixed.template,
        (sport_id,),
        question=Clarification(
            question=fixed.text,
            options=options,
            allow_free_text=True,
            pending=LOG_KIND,
            sport=sport_id,
            context=card_context,
        ),
        question_purpose=COPY_SESSION_PURPOSE,
    )


def _parse_copy_context(question: StoredClarification) -> tuple[date, DateSource]:
    raw_target = question.clarification.context.get("target_date")
    raw_source = question.clarification.context.get("date_source")
    if not isinstance(raw_target, str) or not isinstance(raw_source, str):
        raise ClarificationNotFoundError(question.id)
    date_source = _DATE_SOURCES.get(raw_source)
    if date_source is None:
        raise ClarificationNotFoundError(question.id)
    try:
        target_date = date.fromisoformat(raw_target)
    except ValueError:
        raise ClarificationNotFoundError(question.id) from None
    return target_date, date_source


async def answer_copy_session(
    user_id: UUID,
    question: StoredClarification,
    picked: str,
    *,
    timezone: str,
    services: ReplyServices,
    reply_to: ChatMessage | None = None,
) -> tuple[StoredClarification, ReplyDone]:
    """Resumes a `copy_session` choice card by building a pre-settled copied draft for the
    picked session ID (or returning the fixed not-found reply if deleted meanwhile)."""
    sport_id = question.clarification.sport or ""
    copier = services.copiers.get(sport_id)
    if copier is None:
        raise ClarificationNotFoundError(question.id)
    target_date, date_source = _parse_copy_context(question)
    try:
        session_id = UUID(picked)
    except ValueError:
        raise UnknownOptionError([picked]) from None

    message = await find_message(
        user_id, question.message_id, chat=services.chat, conversations=services.conversations
    )
    candidate = await copier.get_session(user_id, session_id)
    if candidate is None:
        not_found = services.conversation.copy_session_not_found()
        answer = Answer(not_found.text, not_found.template, (sport_id,))
    else:
        copied_draft, payload_version = copier.build_draft(
            candidate,
            target_date=target_date,
            date_source=date_source,
            timezone=timezone,
        )
        intro = services.conversation.draft_ready()
        answer = Answer(
            intro.text,
            TemplateRef(id=SESSION_COPIED_TEMPLATE_ID, version=intro.template.version),
            (sport_id,),
            draft=(sport_id, copied_draft, payload_version),
            pre_settled=True,
        )
    from ai_trainer.application.reply.machine_question import save_resumed_answer

    return await save_resumed_answer(
        user_id,
        question,
        message=message,
        picked=picked,
        answer=answer,
        services=services,
        reply_to=reply_to,
    )
