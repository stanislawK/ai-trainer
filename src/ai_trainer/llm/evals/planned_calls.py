"""The calls an eval plans, counted from its YAML before any is made (#986, ADR-0034): one per
case and repeat, plus each `LLMJudge` and `JevCheck` that grades it. Output retries can add more.
"""

from collections.abc import Mapping
from dataclasses import dataclass

from pydantic import BaseModel

_JUDGE = "LLMJudge"
_JEV_CHECK = "JevCheck"


@dataclass(frozen=True, slots=True)
class PlannedCalls:
    calls: int
    judge: int = 0
    # Cases that call no model, only the app's shortlist: one embedding call each at most, none
    # with `EXERCISE_SEARCH_ENABLED` off.
    live: int = 0
    # A tool loop makes as many requests as the model asks for.
    at_least: bool = False

    def line(self) -> str:
        text = f"{'at least ' if self.at_least else ''}{self.calls} calls ({self.judge} judge)"
        if self.live:
            text += f" and up to {self.live} embedding call(s)"
        return text


class _Case(BaseModel):
    inputs: object = None
    evaluators: list[object] = []


class _Dataset(BaseModel):
    cases: list[_Case] = []
    evaluators: list[object] = []


def _named(evaluators: list[object], name: str) -> int:
    """How many entries (a bare name or a one-key mapping each) are `name`."""
    return sum(entry == name or (isinstance(entry, dict) and name in entry) for entry in evaluators)


def _is_live(case: _Case) -> bool:
    deps = case.inputs.get("deps") if isinstance(case.inputs, dict) else None
    return isinstance(deps, dict) and bool(deps.get("live"))


def planned_calls(
    dataset: Mapping[str, object],
    *,
    repeat: int = 1,
    graded: bool = True,
    tool_loop: bool = False,
) -> PlannedCalls:
    """`graded` is off for a run that drops the dataset's evaluators (`router_fast`)."""
    loaded = _Dataset.model_validate(dataset)
    calls = judge = checks = live = 0
    for case in loaded.cases:
        if _is_live(case):
            live += 1
            continue
        calls += 1
        if graded:
            evaluators = [*loaded.evaluators, *case.evaluators]
            judge += _named(evaluators, _JUDGE)
            checks += _named(evaluators, _JEV_CHECK)
    return PlannedCalls(
        calls=repeat * (calls + judge + checks),
        judge=repeat * judge,
        live=live,
        at_least=tool_loop,
    )
