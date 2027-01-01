"""What a new plan is made from (ADR-0043, PRD 0019 B57, #1081): the athlete's own facts, which
one to ask for next, and what the plan assumes in place of the rest."""

import re
from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from typing import Annotated, Literal, TypedDict
from uuid import UUID

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

from ai_trainer.domain.clarification import PlanPurpose
from ai_trainer.domain.goals import Goal
from ai_trainer.domain.onboarding import OnboardingStep
from ai_trainer.domain.sport_profile import (
    MAX_SESSION_MINUTES,
    MAX_SESSIONS,
    MIN_SESSION_MINUTES,
    MIN_SESSIONS,
)

MIN_WEEKS = 4
MAX_WEEKS = 12
DEFAULT_WEEKS = 8
# What the generator is told when nobody knows the athlete's limits: never "none" (B57).
UNKNOWN_LIMITS = "unknown"

type PlanAssumptionKey = Literal["limits", "equipment", "weeks", "start_date"]

# A read's way of saying that the text named no limit, which is no answer the athlete gave.
_NO_LIMIT_NAMED = frozenset({"none", "no", "n/a", "null", "no limits", "no injuries", "unknown"})

_NUMBER_WORDS = {
    word: number
    for number, word in enumerate(
        ("four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve"), start=4
    )
}
_COUNT = rf"(?<!\w)(\d{{1,2}}|{'|'.join(_NUMBER_WORDS)})[\s-]*(?:weeks?|tygodni\w*)\b"
_PLAN = r"(?:plan\w*|program\w*)"
# Words that make "6 weeks … plan" a span in the athlete's story: "6 weeks off my plan".
_STORY = r"(?!(?:off|on|into|in|of|with|without|before|from|my|this|that|the|last|old)\b)"
# "6-week gym plan", "plan for 6 weeks", "6-tygodniowy plan", "plan na 6 tygodni"; never "6 weeks
# ago" or "6 weeks after surgery".
_PLAN_WEEKS = (
    re.compile(
        rf"{_COUNT}(?!\s+(?:ago|after|since|temu|po)\b)\s+(?:{_STORY}[^\W\d_]+\s+){{0,2}}{_PLAN}\b",
        re.IGNORECASE,
    ),
    re.compile(
        rf"\b{_PLAN}\s+(?:[^\W\d_]+\s+){{0,2}}(?:for|of|lasting|over|na)\s+(?:the\s+next\s+)?"
        rf"{_COUNT}(?!\s+(?:ago|after|since|temu|po)\b)",
        re.IGNORECASE,
    ),
)


def _blank_is_none(value: object) -> object:
    return None if isinstance(value, str) and not value.strip() else value


def _unknown_is_none(value: object) -> object:
    """So that typing "unknown" can't pass for an answer."""
    unknown = isinstance(value, str) and value.strip().casefold() == UNKNOWN_LIMITS
    return None if unknown else _blank_is_none(value)


type _Text = Annotated[str | None, BeforeValidator(_blank_is_none)]


class PlanInputChanges(TypedDict, total=False):
    """Facts the athlete gives or edits; `None` forgets one."""

    goal_text: str | None
    goal_target_date: date | None
    level: str | None
    limits: str | None
    equipment: str | None
    sessions_per_week: int | None
    session_minutes: int | None
    preferred_days: tuple[int, ...]
    weeks_count: int | None
    start_date: date | None


# The read that gives each fact: once the athlete gives it, that read isn't tried again.
_READ_BY: Mapping[str, OnboardingStep] = {
    "goal_text": OnboardingStep.GOALS,
    "goal_target_date": OnboardingStep.GOALS,
    "level": OnboardingStep.LEVEL,
    "limits": OnboardingStep.ABOUT_YOU,
    "sessions_per_week": OnboardingStep.SCHEDULE,
    "session_minutes": OnboardingStep.SCHEDULE,
    "preferred_days": OnboardingStep.SCHEDULE,
}


class PlanAssumption(BaseModel):
    """What the plan assumes about one thing the athlete didn't say. `value` is a value, not copy
    (G5); `None` is unknown."""

    model_config = ConfigDict(frozen=True)

    key: PlanAssumptionKey
    value: str | None


class PlanInputs(BaseModel):
    """Everything one plan is made from, `None` where nobody said. It is JSON-safe: a question, a
    draft and a failure each carry it, so nothing is typed twice (B60)."""

    model_config = ConfigDict(frozen=True, str_strip_whitespace=True)

    sport_id: str
    goal_text: _Text = None
    goal_target_date: date | None = None
    level: _Text = None
    limits: Annotated[str | None, BeforeValidator(_unknown_is_none)] = None
    equipment: _Text = None
    sessions_per_week: int | None = Field(default=None, ge=MIN_SESSIONS, le=MAX_SESSIONS)
    session_minutes: int | None = Field(
        default=None, ge=MIN_SESSION_MINUTES, le=MAX_SESSION_MINUTES
    )
    preferred_days: tuple[Annotated[int, Field(ge=0, le=6)], ...] = ()
    weeks_count: int | None = Field(default=None, ge=MIN_WEEKS, le=MAX_WEEKS)
    start_date: date | None = None
    # The athlete's text where its read failed, so a retry can read it again.
    unread: dict[OnboardingStep, str] = Field(default_factory=dict)
    # The draft an edit started from: discarded once a new one is saved, however many steps later.
    replaces_draft_id: UUID | None = None

    def missing(self) -> PlanPurpose | None:
        """The next thing to ask: one at a time (ADR-0015 invariant 1)."""
        if self.goal_text is None:
            return "plan_goal"
        if self.level is None:
            return "plan_level"
        if self.sessions_per_week is None and not self.preferred_days:
            return "plan_sessions"
        if self.session_minutes is None:
            return "plan_minutes"
        return None

    def first_day(self, today: date) -> date:
        """The day the athlete picked, else the next Monday, today included."""
        return self.start_date or today + timedelta(days=-today.weekday() % 7)

    def length(self, first_day: date) -> int:
        """The weeks the athlete picked, else the whole weeks to the goal's date."""
        if self.weeks_count is not None:
            return self.weeks_count
        if self.goal_target_date is None:
            return DEFAULT_WEEKS
        weeks = ((self.goal_target_date - first_day).days + 1) // 7
        return min(max(weeks, MIN_WEEKS), MAX_WEEKS)

    def limits_to_plan_for(self) -> str:
        """The limits the generator is told, with `UNKNOWN_LIMITS` while there may be more."""
        if not self._limits_unsure():
            return self.limits or UNKNOWN_LIMITS
        named = self._named_limits()
        return f"{named}, {UNKNOWN_LIMITS}" if named else UNKNOWN_LIMITS

    def _limits_unsure(self) -> bool:
        return self.limits is None or OnboardingStep.ABOUT_YOU in self.unread

    def _named_limits(self) -> str | None:
        """The limits known for sure; a "none" from before an unread text isn't one."""
        return None if self.limits is None or _names_none(self.limits) else self.limits

    def assumptions(self, *, weeks_count: int, start_date: date) -> tuple[PlanAssumption, ...]:
        """What a plan of this length and start takes for granted. Limits are among them while
        nobody gave any, or while a text that may name one is unread."""
        found: list[PlanAssumption] = []
        if self._limits_unsure():
            found.append(PlanAssumption(key="limits", value=self._named_limits()))
        if self.equipment is None:
            found.append(PlanAssumption(key="equipment", value=None))
        if self.weeks_count is None:
            found.append(PlanAssumption(key="weeks", value=str(weeks_count)))
        if self.start_date is None:
            found.append(PlanAssumption(key="start_date", value=start_date.isoformat()))
        return tuple(found)

    def changed(self, changes: PlanInputChanges) -> PlanInputs:
        """These inputs with what the athlete gave. Raises `ValidationError` for a value out of
        its bounds."""
        given = {_READ_BY[field] for field in changes if field in _READ_BY}
        unread = {step: text for step, text in self.unread.items() if step not in given}
        return PlanInputs.model_validate({**self.model_dump(), **changes, "unread": unread})


def _names_none(limits: str) -> bool:
    return limits.strip(" .").casefold() in _NO_LIMIT_NAMED


def joined_limits(known: str | None, read: str | None) -> str | None:
    """Both, so a known limit is never dropped. A read that names none adds nothing."""
    if read is None or _names_none(read):
        return known
    if known is None or _names_none(known):
        return read
    said = re.search(rf"(?<!\w){re.escape(read)}(?!\w)", known, re.IGNORECASE)
    return known if said else f"{known}, {read}"


def goal_for(goals: Sequence[Goal], sport_id: str, *, today: date) -> Goal | None:
    """The sport's first goal not past its date, else the first such general one."""
    current = [goal for goal in goals if goal.target_date is None or goal.target_date >= today]
    for wanted in (sport_id, None):
        for goal in current:
            if goal.sport_id == wanted:
                return goal
    return None


def stated_weeks(text: str) -> int | None:
    """The plan length a request names, when a plan can have it. Two such lengths are none: the
    default is then shown as assumed. No template reads one."""
    said = {
        match.group(1).casefold() for pattern in _PLAN_WEEKS for match in pattern.finditer(text)
    }
    counts = {_NUMBER_WORDS[word] if word in _NUMBER_WORDS else int(word) for word in said}
    possible = [weeks for weeks in counts if MIN_WEEKS <= weeks <= MAX_WEEKS]
    return possible[0] if len(possible) == 1 else None
