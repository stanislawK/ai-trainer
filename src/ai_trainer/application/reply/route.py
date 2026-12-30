"""Routing the athlete's message (ADR-0008 skeleton routing): the Jev fast path, else a
follow-up log in the conversation's sport, else the LLM router (ADR-0026 step 5), or the sports
to ask between when the log's sport stays split (B23, ADR-0015)."""

import asyncio
from collections.abc import Sequence
from dataclasses import replace
from uuid import UUID
from zoneinfo import ZoneInfo

from ai_trainer.application.chat import normalize_photo_text
from ai_trainer.application.ports.conversation import ReplyContext, Routing
from ai_trainer.application.ports.fast_router import FastRoute
from ai_trainer.application.reply.shared import (
    ReplyServices,
    extractable,
    with_screened_safety,
)
from ai_trainer.application.routing_decisions import TurnDecisions
from ai_trainer.domain.chat import ChatRole
from ai_trainer.domain.conversation import LOG_KIND, Intent
from ai_trainer.domain.copy_request import parse_copy_session_request
from ai_trainer.domain.llm_calls import LlmCallOutcome
from ai_trainer.domain.sports.gym.names import GYM_SPORT_ID

# A question needs at least two options (ADR-0015).
_MIN_OPTIONS = 2
_ANSWER_SUFFIX = ".answer"


async def route_message(context: ReplyContext, services: ReplyServices) -> Routing:
    """One confident intent from the fast path, else a follow-up log in the conversation's
    sport, else the LLM router (ADR-0008 amendment, ADR-0026 step 5). A declined message pays
    the fast path's wait, capped by its timeout, before the router, unless the sport is still
    split between two or more loggable sports: then the athlete is asked (B23, ADR-0015). A log
    the fast path declines because its likeliest sport is not the athlete's carries no single
    intent and no plausible sports, so it goes straight to the LLM router (#1022).
    When an open clarification card is waiting, Jev is skipped so the LLM router sees full
    conversation context (#954). Either way the routing carries Jev's plausible sports when it
    gave them (B23), and the router's own logged sports when it did not."""
    if context.has_open_clarification:
        routed = await services.conversation.route(context)
        return replace(routed, plausible_sports=_logged_sports(routed.intents))
    fast = await services.fast_router.route(context)
    is_copy = _is_copy_request(context)
    if fast.intents is not None and (
        not is_copy or all(intent.kind == LOG_KIND for intent in fast.intents)
    ):
        return Routing(
            intents=fast.intents,
            outcome=LlmCallOutcome.SUCCESS,
            plausible_sports=fast.plausible_sports or (),
        )
    sport = None if is_copy else await _conversation_sport(context, fast, services)
    if sport is not None:
        return Routing(
            intents=[Intent(kind=LOG_KIND, sport=sport)],
            outcome=LlmCallOutcome.SUCCESS,
            plausible_sports=fast.plausible_sports or (),
        )
    choice = () if is_copy else _sport_choice(fast, services)
    if choice:
        # The likeliest sport stands in for the intent, for a reply that cannot wait on the
        # athlete's tap (a pain mention); the router is not called, since it would only guess.
        return Routing(
            intents=[Intent(kind=LOG_KIND, sport=choice[0])],
            outcome=LlmCallOutcome.SUCCESS,
            plausible_sports=fast.plausible_sports or (),
            sport_choice=choice,
        )
    routed = await services.conversation.route(context)
    if not fast.plausible_sports:
        # Jev gave none, or a floor above every sport left nothing in play.
        return replace(routed, plausible_sports=_logged_sports(routed.intents))
    return replace(routed, plausible_sports=fast.plausible_sports)


def _is_copy_request(context: ReplyContext) -> bool:
    local_today = context.now.astimezone(ZoneInfo(context.timezone)).date()
    return (
        parse_copy_session_request(
            context.message,
            today=local_today,
            has_open_clarification=False,
        )
        is not None
    )


async def routed_message(
    context: ReplyContext, services: ReplyServices, decisions: TurnDecisions
) -> Routing:
    """`route_message`, with what it returned noted (ADR-0039): the routing only reads, so the
    note is taken here."""
    decisions.router_started()
    routing = await route_message(context, services)
    decisions.routed(routing)
    return routing


async def screened_message(
    user_id: UUID, text: str, services: ReplyServices, decisions: TurnDecisions
) -> bool | None:
    """The safety screen's answer, noted as `routed_message` notes the router's."""
    decisions.safety_started()
    pain = await services.safety_screen.finds_pain(user_id, text)
    decisions.screened(pain)
    return pain


async def question_sport(context: ReplyContext, services: ReplyServices) -> str | None:
    """The sport a question counts as (ADR-0008 amendments at #421's plan gate and 2026-11-30,
    #690): the one Jev is confident of, else the sport of the latest reply's answer part, else
    the athlete's only sport. Otherwise none: neither a guess nor a card, so the question gets
    "not yet" (B3, B17). Only `context.history` is read: no query, no model call."""
    picked = await services.question_sport.sport_of(context.user_id, context.message)
    if picked is not None:
        return picked
    latest = _latest_answer_sport(context)
    if latest is not None:
        return latest
    return context.athlete_sports[0] if len(context.athlete_sports) == 1 else None


def _latest_answer_sport(context: ReplyContext) -> str | None:
    """The one sport of the latest reply's answer parts (the assistant rows after the last
    athlete row, `<sport>.answer` templates), when the athlete still does it."""
    history = list(context.history)
    last_user = max((i for i, row in enumerate(history) if row.role is ChatRole.USER), default=None)
    if last_user is None:
        return None
    sports: set[str] = set()
    for row in history[last_user + 1 :]:
        if row.template_id is not None and row.template_id.endswith(_ANSWER_SUFFIX):
            sports.add(row.template_id.removesuffix(_ANSWER_SUFFIX))
            sports.update(row.sports)
    if len(sports) != 1:
        return None
    (sport,) = sports
    return sport if sport in context.athlete_sports else None


def _sport_choice(fast: FastRoute, services: ReplyServices) -> tuple[str, ...]:
    """The sports to ask between: one log whose sport Jev left split, and two or more of the
    plausible sports can be logged, likeliest first, cut to `max_clarification_options`. A sport
    with no extraction template is not offered, since the athlete could not get a draft."""
    if fast.single_intent != LOG_KIND or not fast.plausible_sports:
        return ()
    loggable = extractable(services.sports)
    options = tuple(sport for sport in fast.plausible_sports if sport in loggable)
    return options[: services.max_clarification_options] if len(options) >= _MIN_OPTIONS else ()


async def _conversation_sport(
    context: ReplyContext, fast: FastRoute, services: ReplyServices
) -> str | None:
    """The sport of the conversation's latest draft, for a message Jev is sure is one log
    whose sport it could not settle: only when that draft's log was sent within the merge
    window, the boundary included, as B16 measures it between logs, and its sport is among
    Jev's plausible ones (ADR-0026 invariant 5). A discarded draft gives no sport: the athlete
    may have discarded it for its sport."""
    if fast.single_intent != LOG_KIND or not fast.plausible_sports:
        return None
    shown = await services.drafts.list_shown(context.user_id, context.conversation_id)
    kept = [draft for draft in shown if draft.status != "discarded"]
    if not kept:
        return None
    latest = max(kept, key=lambda draft: draft.created_at)
    if latest.sport_id not in fast.plausible_sports:
        return None
    log = await services.chat.get(context.user_id, latest.message_id)
    if log is None or context.now - log.created_at > services.merge_window:
        return None
    return latest.sport_id


def _logged_sports(intents: Sequence[Intent]) -> tuple[str, ...]:
    """The router's own sports, in message order, each once."""
    sports: dict[str, None] = {}
    for intent in intents:
        if intent.kind == LOG_KIND and intent.sport is not None:
            sports.setdefault(intent.sport)
    return tuple(sports)


async def route_photo_message(
    user_text: str | None,
    context: ReplyContext,
    services: ReplyServices,
    decisions: TurnDecisions | None = None,
) -> Routing:
    """Routes a machine photo turn directly to gym without asking which sport (ADR-0008,
    ADR-0037). With no visible text, skips router and safety screen; with text, runs safety
    screen and router on a gym-scoped context, coercing any `log_session` sport to `gym` and
    clearing `sport_choice`. The decisions noted are the router's own, before that."""
    clean_text = normalize_photo_text(user_text)
    if clean_text is None:
        return Routing(
            intents=[Intent(kind=LOG_KIND, sport=GYM_SPORT_ID)],
            outcome=LlmCallOutcome.SUCCESS,
            plausible_sports=(GYM_SPORT_ID,),
        )
    noted = decisions or TurnDecisions(keep=False)
    gym_context = replace(context, message=clean_text, athlete_sports=(GYM_SPORT_ID,))
    screening = asyncio.ensure_future(
        screened_message(context.user_id, clean_text, services, noted)
    )
    try:
        routed = await routed_message(gym_context, services, noted)
        pain = await screening
    finally:
        screening.cancel()
    if routed.outcome is not LlmCallOutcome.SUCCESS:
        return Routing(intents=(), outcome=routed.outcome)
    coerced = [
        Intent(kind=LOG_KIND, sport=GYM_SPORT_ID) if intent.kind == LOG_KIND else intent
        for intent in routed.intents
    ]
    return Routing(
        intents=with_screened_safety(coerced, pain=pain),
        outcome=LlmCallOutcome.SUCCESS,
        plausible_sports=(GYM_SPORT_ID,) if any(i.kind == LOG_KIND for i in coerced) else (),
        sport_choice=(),
    )
