from dataclasses import dataclass
from typing import Protocol
from uuid import UUID


@dataclass(frozen=True, slots=True)
class QuestionRead:
    """What a training question is about: `sport` is the registry ID it is confidently about, and
    `about_plan` whether it asks about the athlete's own training plan (#1087). The default, no
    sport and no plan, is also what an unsure or failed reading gives."""

    sport: str | None = None
    about_plan: bool = False


class QuestionSportPort(Protocol):
    """What the athlete's training question is about (ADR-0008 amendments at #421's and #1087's
    plan gates). A question intent carries neither a sport nor a plan."""

    async def read(self, user_id: UUID, message: str) -> QuestionRead:
        """Never raises."""
        ...


class NoQuestionSport:
    """Implements `QuestionSportPort` for a reply service that reads nothing from a question."""

    async def read(self, user_id: UUID, message: str) -> QuestionRead:
        return QuestionRead()


NO_QUESTION_SPORT = NoQuestionSport()
