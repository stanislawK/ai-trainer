"""The choice cards a new plan asks (ADR-0015, ADR-0043, PRD 0019 B57, #1081): one missing input at
a time, with concrete options and one preselected. Asking writes nothing."""

from collections.abc import Callable
from datetime import date, timedelta
from typing import assert_never
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from ai_trainer.application.plan_generation import PlansNotSupportedError
from ai_trainer.application.ports.conversation import FixedReply
from ai_trainer.application.ports.training import SessionHistoryPort
from ai_trainer.domain.clarification import (
    PLAN_PENDING,
    PLAN_QUESTION_TEMPLATE_IDS,
    ChoiceOption,
    Clarification,
    PlanPurpose,
    UnknownOptionError,
)
from ai_trainer.domain.plan_inputs import PlanInputChanges, PlanInputs
from ai_trainer.domain.sport_profile import (
    MAX_LEVEL_LENGTH,
    MAX_SESSION_MINUTES,
    MAX_SESSIONS,
    MIN_SESSION_MINUTES,
    MIN_SESSIONS,
)
from ai_trainer.domain.sports.registry import SportRegistry

HISTORY_DAYS = 28
_LEVELS = {
    "new": "New to this",
    "sometimes": "Training now and then",
    "regular": "Training regularly",
}
_MAX_SESSIONS_OFFERED = 5
_MINUTES_OFFERED = (30, 45, 60, 90)
_DEFAULT_SESSIONS = 2
_DEFAULT_MINUTES = 45


def typed_answer(purpose: PlanPurpose, text: str, *, nothing_read: bool) -> PlanInputChanges:
    """What a text typed on a card says by itself, when no read placed it: a bare number in range,
    or a level in the athlete's words when the text said nothing else. Empty asks again."""
    said = text.strip()
    number = int(said) if said.isdecimal() else None
    if purpose == "plan_sessions" and number in range(MIN_SESSIONS, MAX_SESSIONS + 1):
        return {"sessions_per_week": number}
    if purpose == "plan_minutes" and number in range(MIN_SESSION_MINUTES, MAX_SESSION_MINUTES + 1):
        return {"session_minutes": number}
    if purpose == "plan_level" and nothing_read and len(said) <= MAX_LEVEL_LENGTH:
        return {"level": said}
    return {}


class PlanQuestion(BaseModel):
    """One card to show. `default_option_id` is only preselected: the athlete still taps. The
    card's `context` holds `inputs` too, for a caller that stores it."""

    model_config = ConfigDict(frozen=True)

    clarification: Clarification
    purpose: PlanPurpose
    default_option_id: str
    inputs: PlanInputs


class PlanQuestions:
    """`question_text` gives a fixed reply by its ID: the questions' lines are files (ADR-0008)."""

    def __init__(
        self,
        *,
        sports: SportRegistry,
        history: SessionHistoryPort,
        question_text: Callable[[str], FixedReply],
    ) -> None:
        self._sports = sports
        self._history = history
        self._question_text = question_text

    async def ask(
        self, user_id: UUID, inputs: PlanInputs, purpose: PlanPurpose, *, today: date
    ) -> PlanQuestion:
        options = tuple(
            ChoiceOption(
                id=option_id, copy_key=purpose, params={"value": str(next(iter(given.values())))}
            )
            for option_id, given in self._answers(inputs.sport_id, purpose).items()
        )
        return PlanQuestion(
            clarification=Clarification(
                question=self._question_text(PLAN_QUESTION_TEMPLATE_IDS[purpose]).text,
                options=options,
                pending=PLAN_PENDING,
                sport=inputs.sport_id,
                context=inputs.model_dump(mode="json"),
            ),
            purpose=purpose,
            default_option_id=await self._default(
                user_id, inputs.sport_id, purpose, options, today=today
            ),
            inputs=inputs,
        )

    def answered(self, inputs: PlanInputs, purpose: PlanPurpose, option_id: str) -> PlanInputs:
        """The inputs with the option's own value; `UnknownOptionError` for an ID the card never
        offered (ADR-0015 invariant 4)."""
        answers = self._answers(inputs.sport_id, purpose)
        if option_id not in answers:
            raise UnknownOptionError([option_id])
        return inputs.changed(answers[option_id])

    def _answers(self, sport_id: str, purpose: PlanPurpose) -> dict[str, PlanInputChanges]:
        """What each offered option says, in the card's order."""
        match purpose:
            case "plan_goal":
                spec = self._sports.get(sport_id).plan
                if spec is None:
                    raise PlansNotSupportedError(sport_id)
                return {choice.id: {"goal_text": choice.text} for choice in spec.goal_choices}
            case "plan_level":
                return {option_id: {"level": level} for option_id, level in _LEVELS.items()}
            case "plan_sessions":
                return {
                    str(count): {"sessions_per_week": count}
                    for count in range(1, _MAX_SESSIONS_OFFERED + 1)
                }
            case "plan_minutes":
                return {str(count): {"session_minutes": count} for count in _MINUTES_OFFERED}
            case _:  # pragma: no cover -- unreachable: mypy checks the match is exhaustive
                assert_never(purpose)

    async def _default(
        self,
        user_id: UUID,
        sport_id: str,
        purpose: PlanPurpose,
        options: tuple[ChoiceOption, ...],
        *,
        today: date,
    ) -> str:
        match purpose:
            case "plan_goal":
                return options[0].id
            case "plan_level":
                recent = await self._recent_sessions(user_id, sport_id, today)
                return "regular" if recent else "new"
            case "plan_sessions":
                recent = await self._recent_sessions(user_id, sport_id, today)
                weeks = HISTORY_DAYS // 7
                # Half a session rounds up.
                average = (2 * recent + weeks) // (2 * weeks)
                return str(max(1, average) if recent else _DEFAULT_SESSIONS)
            case "plan_minutes":
                return str(_DEFAULT_MINUTES)
            case _:  # pragma: no cover -- unreachable: mypy checks the match is exhaustive
                assert_never(purpose)

    async def _recent_sessions(self, user_id: UUID, sport_id: str, today: date) -> int:
        """How many the athlete saved in the last 28 days, today included, as far as the card's
        highest option needs."""
        found = await self._history.list_sessions(
            user_id,
            sport_id=sport_id,
            since=today - timedelta(days=HISTORY_DAYS - 1),
            until=today,
            limit=_MAX_SESSIONS_OFFERED * HISTORY_DAYS // 7,
        )
        return len(found)
