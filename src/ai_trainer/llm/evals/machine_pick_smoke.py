"""The `machine_pick` smoke set (ADR-0034, #679): `evals/smoke/machine_pick.yaml` holds machine
readings with the athlete's similar machines the app would offer, and a label that is a
candidate's label, `new` or `ask`. Each case is asked of Jev once, with the state the app builds,
and graded on the outcome the app would reach at the `Settings` threshold, through its own
`confident_pick`. No judge and no `llm_calls` row: no user is acting."""

from collections.abc import Mapping
from uuid import NAMESPACE_URL, uuid5

from pydantic import BaseModel, ValidationError
from pydantic_ai import Agent
from pydantic_ai.models import Model

from ai_trainer.domain.sports.gym.machines import (
    MachineCandidate,
    MachineDescription,
    MachinePickOutcome,
)
from ai_trainer.llm.decisions.loader import DecisionSetLoader
from ai_trainer.llm.evals.inputs import EvalCaseInputs
from ai_trainer.llm.evals.smoke import SmokeCaseResult, SmokeError, SmokeSet
from ai_trainer.llm.machine_pick import (
    NEW_MACHINE,
    MachinePickState,
    confident_pick,
    machine_pick_set,
    option_key,
)

ASK = MachinePickOutcome.ASK.value
_RESERVED = frozenset({ASK, NEW_MACHINE})


class _Candidate(BaseModel):
    label: str
    kind: str
    brand: str | None = None
    model: str | None = None


class _Deps(BaseModel):
    reading: MachinePickState
    candidates: list[_Candidate]


class _Expected(BaseModel):
    pick: str


class _Case(BaseModel):
    name: str
    inputs: EvalCaseInputs
    expected_output: _Expected


def _read(smoke_set: SmokeSet) -> list[tuple[_Case, MachineDescription, list[MachineCandidate]]]:
    """Every case checked before any call, so a typo in a label costs nothing."""
    raw_cases = smoke_set.dataset["cases"]
    assert isinstance(raw_cases, list)
    read: list[tuple[_Case, MachineDescription, list[MachineCandidate]]] = []
    for raw in raw_cases:
        try:
            case = _Case.model_validate(raw)
            deps = _Deps.model_validate(case.inputs.deps)
        except ValidationError as error:
            raise SmokeError(f"{smoke_set.id}: {error}") from error
        labels = [candidate.label for candidate in deps.candidates]
        problem = _problem(labels, case.expected_output.pick)
        if problem:
            raise SmokeError(f"{smoke_set.id}: case {case.name!r} {problem}")
        # The same label is the same candidate, so a run is the same question every time.
        candidates = [
            MachineCandidate(id=uuid5(NAMESPACE_URL, c.label), **c.model_dump())
            for c in deps.candidates
        ]
        read.append((case, MachineDescription(**deps.reading.model_dump()), candidates))
    return read


def _problem(labels: list[str], pick: str) -> str:
    if not labels:
        return "has no candidate"
    if len(set(labels)) != len(labels):
        return "lists a candidate label twice"
    if _RESERVED & set(labels):
        return f"names a candidate with a reserved label, one of {sorted(_RESERVED)}"
    if pick not in {*_RESERVED, *labels}:
        return f"labels {pick!r}, which is no candidate, 'new' or 'ask'"
    return ""


async def run_machine_pick_smoke(
    smoke_set: SmokeSet,
    model: Model,
    *,
    threshold: float,
    loader: DecisionSetLoader | None = None,
) -> list[SmokeCaseResult]:
    """Asks each case once, in order. A case whose call fails fails alone."""
    results: list[SmokeCaseResult] = []
    for case, reading, candidates in _read(smoke_set):
        try:
            got = await _outcome(reading, candidates, model, threshold=threshold, loader=loader)
        except Exception as error:
            results.append(_result(smoke_set, case.name, f"the call failed: {error}"))
            continue
        wanted = case.expected_output.pick
        detail = "" if got == wanted else f"wanted {wanted!r}, the app would take {got!r}"
        results.append(_result(smoke_set, case.name, detail))
    return results


async def _outcome(
    reading: MachineDescription,
    candidates: list[MachineCandidate],
    model: Model,
    *,
    threshold: float,
    loader: DecisionSetLoader | None,
) -> str:
    """The candidate's label the app would fill in, `new`, or `ask` when its card would ask."""
    decision_set = machine_pick_set(candidates, loader=loader)
    agent: Agent[None, BaseModel] = Agent(model, output_type=decision_set.output_type)
    result = await agent.run(MachinePickState.of(reading).model_dump_json())
    distributions: Mapping[str, Mapping[str, float]] = (result.response.provider_details or {}).get(
        "probabilities", {}
    )
    option = confident_pick(result.output, distributions, threshold=threshold, reading=reading)
    if option is None:
        return ASK
    labels = {option_key(index): c.label for index, c in enumerate(candidates)}
    return labels.get(option, option)


def _result(smoke_set: SmokeSet, name: str, detail: str) -> SmokeCaseResult:
    return SmokeCaseResult(
        name=name, passed=not detail, detail=detail, gap=smoke_set.known_gaps.get(name)
    )
