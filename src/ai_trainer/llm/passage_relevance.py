"""`PassageRelevancePort` on Jev (ADR-0036 #716 amendment, ADR-0020): the `passage_relevance`
set asks whether one candidate passage from `search_knowledge` actually answers the athlete's
question. Read at `passage_relevance_threshold` from `Settings`; fails open to keep the passage on
timeout, error or `rate_limited`, falling back to the answer template's own rules."""

from uuid import UUID

from pydantic import BaseModel, ConfigDict

from ai_trainer.application.ports.decision_gateway import DecisionGatewayPort
from ai_trainer.domain.knowledge_search import KnowledgeHit
from ai_trainer.domain.llm_calls import LlmCallOutcome
from ai_trainer.llm.decisions.loader import DecisionSet, DecisionSetLoader

PASSAGE_RELEVANCE_ID = "passage_relevance"
PASSAGE_RELEVANCE_VERSION = 1
PASSAGE_RELEVANCE_QUESTION = "answers_query"


class PassageRelevanceState(BaseModel):
    """What Jev reads: the search query and one candidate passage, public text only. Extra fields
    are refused, so no identity can ride along (ADR-0020 invariant 9)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    query: str
    title: str
    heading_path: tuple[str, ...] = ()
    text: str


def passage_relevance_set(loader: DecisionSetLoader | None = None) -> DecisionSet:
    return (loader or DecisionSetLoader()).load(PASSAGE_RELEVANCE_ID, PASSAGE_RELEVANCE_VERSION)


def is_relevant_score(output: BaseModel, *, threshold: float) -> bool:
    """Whether P(answers_query) is at or above `threshold`, read from the bounded float, never
    the library's 0.5 `bool` cut (ADR-0020). The smoke runner grades with this too."""
    return float(getattr(output, PASSAGE_RELEVANCE_QUESTION)) >= threshold


class JevPassageRelevance:
    """Implements `PassageRelevancePort` through the decision gateway, which writes the call's
    `llm_calls` row under the acting user and, in the app, counts it against their budget."""

    def __init__(
        self,
        decisions: DecisionGatewayPort,
        *,
        threshold: float,
        loader: DecisionSetLoader | None = None,
    ) -> None:
        self._decisions = decisions
        self._threshold = threshold
        self._set = passage_relevance_set(loader)

    async def is_relevant(self, *, user_id: UUID, query: str, hit: KnowledgeHit) -> bool:
        state = PassageRelevanceState(
            query=query,
            title=hit.title,
            heading_path=hit.heading_path,
            text=hit.text,
        )
        try:
            result = await self._decisions.decide(
                user_id=user_id,
                decision_id=self._set.id,
                decision_version=self._set.version,
                output_type=self._set.output_type,
                state=state.model_dump_json(),
            )
        except Exception:
            # The gateway maps model failures to outcomes; this catches the rest (its row write
            # failing, say). Fail open so an outage falls back to the answer template's rules.
            return True
        if result.outcome is not LlmCallOutcome.SUCCESS or result.output is None:
            return True
        return is_relevant_score(result.output, threshold=self._threshold)
