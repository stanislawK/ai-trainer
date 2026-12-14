"""`JevPassageRelevance` (ADR-0036 #716 amendment, ADR-0020): gates candidate passages at
`PASSAGE_RELEVANCE_THRESHOLD` from `Settings`; a timeout, error, missing output, budget refusal
or raising gateway fails open to keep the passage. The state carries only public query/passage
fields, never user identity."""

import json
from uuid import UUID, uuid4

import pytest
from pydantic import BaseModel, ValidationError

from ai_trainer.application.ports.decision_gateway import DecisionResult
from ai_trainer.domain.knowledge import EvidenceTier, SourceLanguage, SourceType
from ai_trainer.domain.knowledge_document import SectionLocator
from ai_trainer.domain.knowledge_search import KnowledgeHit
from ai_trainer.domain.llm_calls import LlmCallOutcome
from ai_trainer.llm.passage_relevance import (
    PASSAGE_RELEVANCE_ID,
    PASSAGE_RELEVANCE_QUESTION,
    PASSAGE_RELEVANCE_VERSION,
    JevPassageRelevance,
    PassageRelevanceState,
    passage_relevance_set,
)

_USER = uuid4()
_THRESHOLD = 0.6
_HIT = KnowledgeHit(
    chunk_id=uuid4(),
    text="Adults working on hip range of motion should stretch two to three days a week.",
    heading_path=("Flexibility", "Hips"),
    language=SourceLanguage.EN,
    source_id=uuid4(),
    title="Flexibility Training for Adults",
    author="J. Physio",
    evidence_tier=EvidenceTier.COACHING_BOOK,
    source_type=SourceType.BOOK,
    source_url=None,
    attribution=None,
    locator=SectionLocator(section="Hips"),
    exercise_id=None,
)
_QUERY = "What should I focus on to get more mobile in my hips?"


class _Decisions:
    def __init__(
        self,
        score: float = 0.9,
        *,
        outcome: LlmCallOutcome = LlmCallOutcome.SUCCESS,
        raises: bool = False,
        no_output: bool = False,
    ) -> None:
        self._score = score
        self._outcome = outcome
        self._raises = raises
        self._no_output = no_output
        self.calls: list[dict[str, object]] = []

    async def decide[OutputT: BaseModel](
        self,
        *,
        user_id: UUID,
        decision_id: str,
        decision_version: int,
        output_type: type[OutputT],
        state: str,
    ) -> DecisionResult[OutputT]:
        self.calls.append(
            {
                "user_id": user_id,
                "decision_id": decision_id,
                "decision_version": decision_version,
                "state": state,
            }
        )
        if self._raises:
            raise RuntimeError("row write failed")
        if self._outcome is not LlmCallOutcome.SUCCESS or self._no_output:
            return DecisionResult(output=None, outcome=self._outcome)
        return DecisionResult(
            output=output_type.model_validate({PASSAGE_RELEVANCE_QUESTION: self._score}),
            outcome=self._outcome,
        )


async def _check(decisions: _Decisions) -> bool:
    return await JevPassageRelevance(decisions, threshold=_THRESHOLD).is_relevant(
        user_id=_USER, query=_QUERY, hit=_HIT
    )


def test_set_loads_one_probability_question() -> None:
    schema = passage_relevance_set().output_type.model_json_schema()["properties"]

    assert list(schema) == [PASSAGE_RELEVANCE_QUESTION]
    question = schema[PASSAGE_RELEVANCE_QUESTION]
    assert (question["type"], question["minimum"], question["maximum"]) == ("number", 0, 1)


async def test_state_is_query_title_headings_and_text_with_no_identity() -> None:
    decisions = _Decisions()

    await _check(decisions)

    [call] = decisions.calls
    assert call["user_id"] == _USER
    assert (call["decision_id"], call["decision_version"]) == (
        PASSAGE_RELEVANCE_ID,
        PASSAGE_RELEVANCE_VERSION,
    )
    assert isinstance(call["state"], str)
    assert json.loads(call["state"]) == {
        "query": _QUERY,
        "title": _HIT.title,
        "heading_path": list(_HIT.heading_path),
        "text": _HIT.text,
    }
    assert str(_USER) not in call["state"]


def test_state_refuses_any_other_field() -> None:
    with pytest.raises(ValidationError):
        PassageRelevanceState.model_validate(
            {
                "query": _QUERY,
                "title": _HIT.title,
                "heading_path": (),
                "text": _HIT.text,
                "user_id": str(_USER),
            }
        )


async def test_jev_passage_relevance_below_threshold_returns_false() -> None:
    assert await _check(_Decisions(_THRESHOLD - 0.01)) is False


async def test_jev_passage_relevance_above_threshold_returns_true() -> None:
    assert await _check(_Decisions(0.95)) is True


async def test_jev_passage_relevance_at_threshold_returns_true() -> None:
    assert await _check(_Decisions(_THRESHOLD)) is True


@pytest.mark.parametrize(
    "outcome",
    [LlmCallOutcome.ERROR, LlmCallOutcome.TIMEOUT, LlmCallOutcome.RATE_LIMITED],
    ids=["error", "timeout", "rate_limited"],
)
async def test_jev_passage_relevance_falls_back_to_keep_on_error_timeout_and_rate_limit(
    outcome: LlmCallOutcome,
) -> None:
    assert await _check(_Decisions(outcome=outcome)) is True


async def test_jev_passage_relevance_falls_back_to_keep_on_missing_output_and_raise() -> None:
    assert await _check(_Decisions(no_output=True)) is True
    assert await _check(_Decisions(raises=True)) is True
