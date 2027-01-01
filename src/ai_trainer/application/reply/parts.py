"""The parts one reply is made of (ADR-0008 skeleton routing): which specialist takes each of the
router's intents, safety first and then in message order."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from ai_trainer.domain.conversation import LOG_KIND, Intent, IntentKind

# Until its specialist ships, each of these goes to `chitchat`; the persona carries G3 (ADR-0008).
_CHITCHAT_KINDS = frozenset({"chitchat", "unclear", "wellbeing_or_injury"})
_SAFETY_KIND: IntentKind = "wellbeing_or_injury"
# A question about the athlete's training, in whichever words: "how is my bench going?" routes as
# either (ADR-0008 amendment at #421's plan gate).
QUESTION_KINDS = frozenset({"ask_training_question", "request_report"})

type Specialist = Literal["answer", "chitchat", "extract", "not_yet", "plan_answer"]
_ANSWERS: frozenset[Specialist] = frozenset({"answer", "plan_answer"})


@dataclass(frozen=True, slots=True)
class ReplyPart:
    specialist: Specialist
    sports: tuple[str, ...] = ()
    answer_follows: bool = False


@dataclass(frozen=True, slots=True)
class AskedAbout:
    """What the message's question is about: its sport, if one is known, and whether it asks about
    the athlete's own plan (ADR-0008 amendment 2027-01-01)."""

    sport: str | None = None
    plan: bool = False


NOTHING_ASKED = AskedAbout()


def with_screened_safety(intents: Sequence[Intent], *, pain: bool | None) -> list[Intent]:
    """The router's intents, plus the safety intent when the screen found pain the router
    missed; a screen that failed (`None`) found none. The screen only ever adds it, never removes
    or reorders an intent (ADR-0020 invariant 5); `plan_reply` puts it first."""
    if pain and all(intent.kind != _SAFETY_KIND for intent in intents):
        return [*intents, Intent(kind=_SAFETY_KIND)]
    return list(intents)


def _question_part(
    asked: AskedAbout, answering: frozenset[str]
) -> tuple[Specialist, str | None] | None:
    """Who answers a question, if anyone does yet. One about the plan needs no sport, since the
    tool can read every active plan."""
    if asked.plan:
        return ("plan_answer", asked.sport)
    return ("answer", asked.sport) if asked.sport in answering else None


def plan_reply(
    intents: Sequence[Intent],
    loggable: frozenset[str],
    *,
    answering: frozenset[str] = frozenset(),
    asked: AskedAbout = NOTHING_ASKED,
) -> list[ReplyPart]:
    """One part per specialist, safety first and then in message order (ADR-0008 invariant 4)."""
    ordered = sorted(intents, key=lambda intent: intent.kind != _SAFETY_KIND)
    question = _question_part(asked, answering)
    keys: list[tuple[Specialist, str | None]] = []
    not_yet_sports: list[str] = []
    for intent in ordered:
        key: tuple[Specialist, str | None]
        is_question = intent.kind in QUESTION_KINDS
        if intent.kind in _CHITCHAT_KINDS:
            key = ("chitchat", None)
        elif intent.kind == LOG_KIND and intent.sport in loggable:
            key = ("extract", intent.sport)
        elif is_question and question is not None:
            key = question
        else:
            key = ("not_yet", None)
            sport = asked.sport if is_question else intent.sport
            if sport is not None and sport not in not_yet_sports:
                not_yet_sports.append(sport)
        if key not in keys:
            keys.append(key)
    has_answer = any(specialist in _ANSWERS for specialist, _ in keys)
    return [
        ReplyPart(
            specialist,
            (sport,) if sport is not None else (),
            answer_follows=has_answer and specialist == "chitchat",
        )
        if specialist != "not_yet"
        else ReplyPart(specialist, tuple(not_yet_sports))
        for specialist, sport in keys
    ]
