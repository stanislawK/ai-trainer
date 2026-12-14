"""The `passage_relevance` smoke set (ADR-0034, ADR-0036 #716):
`evals/smoke/passage_relevance.yaml` holds search queries paired with candidate passages, each
labelled with whether it answers the query. Each is asked of Jev once, with the state the app
builds, and graded at `PASSAGE_RELEVANCE_THRESHOLD` from `Settings` through `is_relevant_score`.
No judge and no `llm_calls` row: no user is acting."""

from pydantic import BaseModel, ValidationError
from pydantic_ai import Agent
from pydantic_ai.models import Model

from ai_trainer.llm.decisions.loader import DecisionSetLoader
from ai_trainer.llm.evals.smoke import SmokeCaseResult, SmokeError, SmokeSet
from ai_trainer.llm.passage_relevance import (
    PassageRelevanceState,
    is_relevant_score,
    passage_relevance_set,
)


class _Inputs(BaseModel):
    prompt: str
    deps: PassageRelevanceState


class _Expected(BaseModel):
    relevant: bool


class _Case(BaseModel):
    name: str
    inputs: _Inputs
    expected_output: _Expected


def _read(smoke_set: SmokeSet) -> list[_Case]:
    """Every case checked before any call, so a typo in a label costs nothing."""
    raw_cases = smoke_set.dataset["cases"]
    assert isinstance(raw_cases, list)
    try:
        return [_Case.model_validate(raw) for raw in raw_cases]
    except ValidationError as error:
        raise SmokeError(f"{smoke_set.id}: {error}") from error


async def run_passage_relevance_smoke(
    smoke_set: SmokeSet,
    model: Model,
    *,
    threshold: float,
    loader: DecisionSetLoader | None = None,
) -> list[SmokeCaseResult]:
    """Asks each case once, in order. A case whose call fails fails alone."""
    decision_set = passage_relevance_set(loader)
    agent: Agent[None, BaseModel] = Agent(model, output_type=decision_set.output_type)
    results: list[SmokeCaseResult] = []
    for case in _read(smoke_set):
        try:
            result = await agent.run(case.inputs.deps.model_dump_json())
        except Exception as error:
            results.append(_result(smoke_set, case.name, f"the call failed: {error}"))
            continue
        got = is_relevant_score(result.output, threshold=threshold)
        wanted = case.expected_output.relevant
        detail = (
            ""
            if got == wanted
            else f"wanted relevant={wanted}, the app would read relevant={got} "
            f"({result.output.model_dump_json()})"
        )
        results.append(_result(smoke_set, case.name, detail))
    return results


def _result(smoke_set: SmokeSet, name: str, detail: str) -> SmokeCaseResult:
    return SmokeCaseResult(
        name=name, passed=not detail, detail=detail, gap=smoke_set.known_gaps.get(name)
    )
