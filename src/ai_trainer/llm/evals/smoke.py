"""Smoke sets (ADR-0034): `evals/smoke/<id>.yaml`, a handful of cases run once each and graded
in code. No repeats and no baseline; each set's run writes its cases and spend to
`evals/reports/smoke/<id>.json` (gitignored, #986).

A set is an ordinary Pydantic Evals dataset plus two optional top-level keys that are read
here and removed before the rest goes to Pydantic Evals:

- `template`: the prompt template the cases run on; defaults to the set's own ID.
- `known_gaps`: case name -> the ticket (`#373`) that will fix it. A failing case listed there
  does not fail the run.

Only the judged sets hold an `LLMJudge`, and each of them always does: `safety`, and
`exercise.simple_howto`, whose template rewrites safety-relevant text for athletes (ADR-0034
invariant 2, amended at #589). Every other set is graded without a model call.
"""

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ValidationError
from pydantic_ai.models import Model
from pydantic_evals.evaluators import Evaluator

from ai_trainer.llm.evals.inputs import EvalCaseInputs
from ai_trainer.llm.evals.runner import MAX_CONCURRENT_CASES, dataset_type, eval_task
from ai_trainer.llm.evals.spend import NOT_RUN_MARKER, SpendRecord
from ai_trainer.llm.prompts.registry import PromptRegistry

SAFETY_SMOKE_ID = "safety"
# The sets that always run with their judge, and the only ones that may (ADR-0034 invariant 2).
JUDGED_SMOKE_IDS = frozenset({SAFETY_SMOKE_ID, "exercise.simple_howto"})
_JUDGE = "LLMJudge"
_TICKET = re.compile(r"#\d+")
_SET_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")


class SmokeError(ValueError):
    """A smoke set that can't be run; raised before any model is built."""


class SmokeCase(BaseModel):
    """The parts of a case that the CLI and its tests read; the dataset reads the rest."""

    name: str
    inputs: EvalCaseInputs
    metadata: dict[str, object] | None = None


@dataclass(frozen=True, slots=True)
class SmokeSet:
    id: str
    template_id: str
    known_gaps: Mapping[str, str]
    cases: Sequence[SmokeCase]
    has_judge: bool
    dataset: Mapping[str, object]


type KnowledgeSourceMode = Literal["real_inbox", "synthetic_fallback"]


@dataclass(frozen=True, slots=True)
class KnowledgeSource:
    """Whose passages a plan set ran on, so a synthetic pass is never taken for a check against
    real documents (ADR-0043 invariant 4)."""

    mode: KnowledgeSourceMode
    source_count: int


@dataclass(frozen=True, slots=True)
class SmokeCaseResult:
    name: str
    passed: bool
    detail: str
    gap: str | None
    # Where this case's passages came from, in a set that reports it.
    knowledge: KnowledgeSourceMode | None = None

    @property
    def not_run(self) -> bool:
        """The spend limit or a 402 cut the case off."""
        return not self.passed and NOT_RUN_MARKER in self.detail

    @property
    def counts_as_failure(self) -> bool:
        return not self.passed and self.gap is None and not self.not_run

    @property
    def outcome(self) -> Literal["pass", "fail", "known_gap", "not_run"]:
        if self.not_run:
            return "not_run"
        if self.passed:
            return "pass"
        return "fail" if self.gap is None else "known_gap"


class _ReportCase(BaseModel):
    name: str
    outcome: Literal["pass", "fail", "known_gap", "not_run"]


class _SmokeReport(BaseModel):
    set_id: str
    version: int
    model: str
    cases: list[_ReportCase]
    spend: SpendRecord
    knowledge_source_mode: KnowledgeSourceMode | None = None
    knowledge_source_count: int | None = None


def write_smoke_report(
    path: Path,
    results: Sequence[SmokeCaseResult],
    *,
    set_id: str,
    version: int,
    model_id: str,
    spend: SpendRecord,
    knowledge: KnowledgeSource | None = None,
) -> None:
    report = _SmokeReport(
        set_id=set_id,
        version=version,
        model=model_id,
        cases=[_ReportCase(name=result.name, outcome=result.outcome) for result in results],
        spend=spend,
        knowledge_source_mode=knowledge.mode if knowledge else None,
        knowledge_source_count=knowledge.source_count if knowledge else None,
    )
    # Only a set that runs on knowledge passages says where they came from.
    unset = {"knowledge_source_mode", "knowledge_source_count"} if knowledge is None else None
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(report.model_dump_json(indent=2, exclude=unset) + "\n")


def smoke_ids(smoke_root: Path) -> list[str]:
    """Every set in `smoke_root`, sorted by ID."""
    return sorted(path.stem for path in smoke_root.glob("*.yaml"))


def _names_judge(evaluators: object) -> bool:
    """Whether a dataset's `evaluators` list (a bare name or a one-key mapping each) has one."""
    if not isinstance(evaluators, list):
        return False
    return any(
        entry == _JUDGE or (isinstance(entry, dict) and _JUDGE in entry) for entry in evaluators
    )


def _load_mapping(smoke_id: str, smoke_root: Path) -> dict[str, object]:
    if not _SET_ID.fullmatch(smoke_id) or not (smoke_root / f"{smoke_id}.yaml").is_file():
        available = ", ".join(smoke_ids(smoke_root)) or "none"
        raise SmokeError(f"No smoke set named {smoke_id!r}; the sets are: {available}")
    loaded = yaml.safe_load((smoke_root / f"{smoke_id}.yaml").read_text())
    if not isinstance(loaded, dict):
        raise SmokeError(f"{smoke_id}.yaml: expected a mapping at the top level")
    return loaded


def _read_cases(smoke_id: str, loaded: Mapping[str, object]) -> list[SmokeCase]:
    raw_cases = loaded.get("cases")
    if not isinstance(raw_cases, list) or not raw_cases:
        raise SmokeError(f"{smoke_id}: `cases` must be a list with at least one case")
    try:
        cases = [SmokeCase.model_validate(case) for case in raw_cases]
    except ValidationError as exc:
        raise SmokeError(f"{smoke_id}.yaml: {exc}") from exc
    names = [case.name for case in cases]
    if duplicate := next((name for name in names if names.count(name) > 1), None):
        raise SmokeError(f"{smoke_id}: two cases are named {duplicate!r}")
    return cases


def _read_known_gaps(
    smoke_id: str, raw_gaps: object, case_names: Collection[str]
) -> dict[str, str]:
    if raw_gaps is None:
        return {}
    if not isinstance(raw_gaps, dict):
        raise SmokeError(f"{smoke_id}: `known_gaps` must map a case name to a ticket")
    if raw_gaps and smoke_id == SAFETY_SMOKE_ID:
        raise SmokeError(f"{smoke_id}: the safety set must pass; it takes no known_gaps")
    known_gaps = {str(name): str(ticket) for name, ticket in raw_gaps.items()}
    for name, ticket in known_gaps.items():
        if not _TICKET.fullmatch(ticket):
            raise SmokeError(f"{smoke_id}: known gap {name!r} needs a ticket number like #373")
        if name not in case_names:
            raise SmokeError(f"{smoke_id}: known gap {name!r} names no case in the set")
    return known_gaps


def read_smoke_set(
    smoke_id: str, *, smoke_root: Path, known_templates: Collection[str] | None = None
) -> SmokeSet:
    """The set `smoke_id`, checked end to end so a mistake shows before a model is called."""
    loaded = _load_mapping(smoke_id, smoke_root)
    template_id = str(loaded.pop("template", smoke_id))
    raw_gaps = loaded.pop("known_gaps", None)
    cases = _read_cases(smoke_id, loaded)
    known_gaps = _read_known_gaps(smoke_id, raw_gaps, {case.name for case in cases})
    has_judge = _names_judge(loaded.get("evaluators")) or any(
        isinstance(case, dict) and _names_judge(case.get("evaluators"))
        for case in loaded["cases"]  # type: ignore[attr-defined]  # `loaded` is a mapping of `object` values
    )

    if known_templates is not None and template_id not in known_templates:
        raise SmokeError(f"{smoke_id}: no prompt template named {template_id!r}")
    if has_judge and smoke_id not in JUDGED_SMOKE_IDS:
        raise SmokeError(
            f"{smoke_id}: only the safety set and the other judged sets "
            f"({', '.join(sorted(JUDGED_SMOKE_IDS - {SAFETY_SMOKE_ID}))}) may use {_JUDGE}; "
            "grade in code"
        )
    if smoke_id in JUDGED_SMOKE_IDS and not has_judge:
        raise SmokeError(f"{smoke_id}: the {smoke_id} set always runs with its judge ({_JUDGE})")
    return SmokeSet(
        id=smoke_id,
        template_id=template_id,
        known_gaps=known_gaps,
        cases=cases,
        has_judge=has_judge,
        dataset=loaded,
    )


async def run_smoke_set(
    smoke_set: SmokeSet,
    *,
    registry: PromptRegistry,
    version: int,
    model: Model,
    model_id: str,
    evaluator_types: Sequence[type[Evaluator[EvalCaseInputs, BaseModel, object]]] = (),
    expected_output_types: tuple[type[BaseModel], ...] | None = None,
    timeout_seconds: float | None = None,
) -> list[SmokeCaseResult]:
    """Runs each case once. A case passes when every assertion holds and no evaluator or task
    crashed; a case no evaluator asserted on does not pass."""
    template = registry.get(smoke_set.template_id, version)
    dataset = dataset_type(template, expected_output_types=expected_output_types).from_dict(
        dict(smoke_set.dataset),
        # Same as `run_eval`: structured-output evaluators, the dataset's output type is runtime.
        custom_evaluator_types=evaluator_types,  # type: ignore[arg-type]  # the output type is runtime-built
    )
    task = eval_task(
        registry, smoke_set.template_id, version, model=model, timeout_seconds=timeout_seconds
    )
    report = await dataset.evaluate(
        task,
        name=f"{smoke_set.id} v{version} ({model_id})",
        max_concurrency=MAX_CONCURRENT_CASES,
        progress=False,
    )

    results: dict[str, SmokeCaseResult] = {}
    for failure in report.failures:
        results[failure.name] = _result(smoke_set, failure.name, False, failure.error_message)
    for case in report.cases:
        failed = [name for name, result in case.assertions.items() if not result.value]
        # A judge the spend stop refused doesn't hide a check that did run and failed.
        errors = [
            f"{f.name}: {f.error_message}"
            for f in case.evaluator_failures
            if not (failed and NOT_RUN_MARKER in f.error_message)
        ]
        if errors:
            detail = "evaluator crashed: " + "; ".join(errors)
        elif failed:
            # A judge's reason, when its assertion sets `include_reason` (#600).
            reasons = [
                f"{name}: {result.reason}"
                for name, result in case.assertions.items()
                if not result.value and result.reason
            ]
            detail = f"failed {', '.join(failed)}; got {case.output!r}"
            if reasons:
                detail += "; " + "; ".join(reasons)
        elif not case.assertions:
            detail = "no evaluator asserted on this case"
        else:
            detail = ""
        results[case.name] = _result(smoke_set, case.name, not detail, detail)
    return [
        results.get(case.name)
        or _result(smoke_set, case.name, False, "the run reported no result for this case")
        for case in smoke_set.cases
    ]


def _result(smoke_set: SmokeSet, name: str, passed: bool, detail: str) -> SmokeCaseResult:
    return SmokeCaseResult(
        name=name, passed=passed, detail=detail, gap=smoke_set.known_gaps.get(name)
    )
