"""A Jev that gives every passage the same relevance (`passage_relevance`, ADR-0036 #716), for the
smoke runners' tests. A title in `unrelated` scores 0."""

import json
from collections.abc import Collection

from pydantic_ai.models.decision import (
    DecisionAnswer,
    DecisionModel,
    DecisionModelSettings,
    DecisionRequest,
    DecisionResponse,
    NoulAnswer,
)
from pydantic_ai.usage import RequestUsage

from ai_trainer.llm.passage_relevance import PASSAGE_RELEVANCE_QUESTION


class RelevanceJev(DecisionModel[None]):
    max_choice_options = 255
    max_score_levels = 10

    def __init__(
        self, score: float, *, fail: bool = False, unrelated: Collection[str] = ()
    ) -> None:
        super().__init__()
        self._score = score
        self._fail = fail
        self._unrelated = unrelated
        self.states: list[object] = []

    @property
    def model_name(self) -> str:
        return "typesafe/jev-1.13"

    @property
    def system(self) -> str:
        return "fake"

    @property
    def base_url(self) -> str:
        return "https://jev.invalid"

    async def decide(
        self, request: DecisionRequest, model_settings: DecisionModelSettings
    ) -> DecisionResponse:
        if self._fail:
            raise RuntimeError("jev down")
        self.states.append(request.state)
        unrelated = json.loads(str(request.state))["title"] in self._unrelated
        answers: dict[str, DecisionAnswer] = {
            PASSAGE_RELEVANCE_QUESTION: NoulAnswer(noul=0.0 if unrelated else self._score)
        }
        return DecisionResponse(
            answers=answers, model_name=self.model_name, usage=RequestUsage(input_tokens=100)
        )
