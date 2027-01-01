"""`QuestionSportPort` on Jev (ADR-0008 amendment at #421's plan gate): the `question_sport` set
names the sport of a training question, which the router's intents don't carry, and says whether
it is about the athlete's own plan (ADR-0008 amendment 2027-01-01)."""

from collections.abc import Mapping
from uuid import UUID

from pydantic import BaseModel

from ai_trainer.application.ports.decision_gateway import DecisionGatewayPort
from ai_trainer.application.ports.question_sport import QuestionRead
from ai_trainer.domain.llm_calls import LlmCallOutcome
from ai_trainer.llm.decisions.loader import DecisionSet, DecisionSetLoader

QUESTION_SPORT_ID = "question_sport"
QUESTION_SPORT_VERSION = 2
NO_SPORT = "none"
_SPORT = "sport"
_ABOUT_PLAN = "about_plan"


def question_sport_set(loader: DecisionSetLoader | None = None) -> DecisionSet:
    return (loader or DecisionSetLoader()).load(QUESTION_SPORT_ID, QUESTION_SPORT_VERSION)


def confident_sport(
    output: BaseModel, probabilities: Mapping[str, Mapping[str, float]], *, threshold: float
) -> str | None:
    """The sport Jev picked, read by option name from its distribution, when it is at or above
    `threshold`. `None` for no sport or a pick below it."""
    picked: str = getattr(output, _SPORT)
    if picked == NO_SPORT or probabilities.get(_SPORT, {}).get(picked, 0.0) < threshold:
        return None
    return picked


def question_read(
    output: BaseModel,
    probabilities: Mapping[str, Mapping[str, float]],
    *,
    threshold: float,
    plan_threshold: float,
    plan_floor: float,
) -> QuestionRead:
    """What the app takes from Jev's answers, each at its own threshold."""
    about_plan: float = getattr(output, _ABOUT_PLAN)
    return QuestionRead(
        sport=confident_sport(output, probabilities, threshold=threshold),
        about_plan=about_plan >= plan_threshold,
        leaves_plan=about_plan < plan_floor,
    )


class JevQuestionSport:
    """Implements `QuestionSportPort`. The state is the bare message, so no identity or profile
    reaches Jev (ADR-0020 data retention)."""

    def __init__(
        self,
        decisions: DecisionGatewayPort,
        *,
        threshold: float,
        plan_threshold: float,
        plan_floor: float,
        loader: DecisionSetLoader | None = None,
    ) -> None:
        self._decisions = decisions
        self._threshold = threshold
        self._plan_threshold = plan_threshold
        self._plan_floor = plan_floor
        self._set = question_sport_set(loader)

    async def read(self, user_id: UUID, message: str) -> QuestionRead:
        try:
            result = await self._decisions.decide(
                user_id=user_id,
                decision_id=self._set.id,
                decision_version=self._set.version,
                output_type=self._set.output_type,
                state=message,
            )
        except Exception:
            # The gateway maps model failures to outcomes; this catches the rest (its row write
            # failing, say). No sport is the safe side: the question gets "not yet".
            return QuestionRead()
        if result.outcome is not LlmCallOutcome.SUCCESS or result.output is None:
            return QuestionRead()
        return question_read(
            result.output,
            result.probabilities,
            threshold=self._threshold,
            plan_threshold=self._plan_threshold,
            plan_floor=self._plan_floor,
        )
