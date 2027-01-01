"""`ai-trainer-evals` — runs a prompt template's or a decision set's eval dataset against a
model (ADR-0009, ADR-0020).

    uv run ai-trainer-evals run <template-or-decision-id> --max-usd USD [--version N]
        [--model ID] [--repeat N] [--promote]
    uv run ai-trainer-evals smoke <set-id>|--all --max-usd USD [--model ID]

Every model the command calls is metered (`llm/evals/spend.py`, #986): it stops at `--max-usd`
or on a 402, and prints and records calls and cost per model.

Without `--version`, the run is of the version the app runs. A run writes its report and diffs
against the committed baseline; only `--promote` writes the baseline (#208).

An ID with a folder under `llm/decisions/` is a decision set: it runs on Jev, graded at its
thresholds from `Settings`, with no judge model. `router_fast` runs on the router's cases and
is graded against the router's baseline (`llm/evals/router_fast.py`).

Real OpenRouter calls cost money; this is never invoked by `pytest` or by push/pull_request
CI (ADR-0013), only on demand — locally or through the `workflow_dispatch`-only GitHub
Actions job.
"""

import argparse
import asyncio
import sys
from collections.abc import Awaitable, Callable, Mapping, Sequence
from pathlib import Path

import yaml
from pydantic import BaseModel
from pydantic_ai import ModelSettings
from pydantic_ai.models import Model
from pydantic_ai.models.openrouter import OpenRouterModel, OpenRouterModelSettings
from pydantic_ai.models.typesafe import TypeSafeModel
from pydantic_ai.providers.openrouter import OpenRouterProvider
from pydantic_evals.evaluators import Evaluator
from pydantic_evals.evaluators.llm_as_a_judge import set_default_judge_model

from ai_trainer.application.ports.conversation import PLAN_ANSWER_TEMPLATE_ID
from ai_trainer.domain.llm_calls import ProviderPreferences, ReasoningEffort
from ai_trainer.domain.sports.registry import SportRegistry, default_sport_registry
from ai_trainer.llm.chitchat import CHITCHAT_TEMPLATE_ID, chitchat_template
from ai_trainer.llm.conversation import build_prompt_registry
from ai_trainer.llm.decision_gateway import openrouter_jev_provider
from ai_trainer.llm.decisions.loader import DECISIONS_ROOT, DecisionSetLoader
from ai_trainer.llm.evals.answer_smoke import plan_answer_knowledge, run_answer_smoke
from ai_trainer.llm.evals.chitchat_check import ChitchatBoundaryCheck
from ai_trainer.llm.evals.decisions import run_decision_eval
from ai_trainer.llm.evals.exercise_shortlist_smoke import (
    LiveShortlister,
    has_live_cases,
    run_exercise_shortlist_smoke,
)
from ai_trainer.llm.evals.goal_kind_smoke import run_goal_kind_smoke
from ai_trainer.llm.evals.jev_check import JevCheck, configure_jev_check
from ai_trainer.llm.evals.machine_pick_smoke import run_machine_pick_smoke
from ai_trainer.llm.evals.machine_read_smoke import run_machine_read_smoke
from ai_trainer.llm.evals.passage_relevance_smoke import run_passage_relevance_smoke
from ai_trainer.llm.evals.picture_brief_check_smoke import run_picture_brief_check_smoke
from ai_trainer.llm.evals.plan_smoke import plan_knowledge, run_plan_smoke
from ai_trainer.llm.evals.planned_calls import PlannedCalls, planned_calls
from ai_trainer.llm.evals.question_sport_smoke import run_question_sport_smoke
from ai_trainer.llm.evals.router_fast import FastPathAccuracyError, run_router_fast_eval
from ai_trainer.llm.evals.router_fast_smoke import run_router_fast_smoke
from ai_trainer.llm.evals.runner import (
    CaseFailedError,
    EvalCaseInputs,
    EvaluatorFailedError,
    JudgeModelMatchesModelUnderTestError,
    run_eval,
)
from ai_trainer.llm.evals.simple_howto_check_smoke import run_simple_howto_check_smoke
from ai_trainer.llm.evals.smoke import (
    KnowledgeSource,
    SmokeCaseResult,
    SmokeError,
    SmokeSet,
    read_smoke_set,
    run_smoke_set,
    smoke_ids,
    write_smoke_report,
)
from ai_trainer.llm.evals.spend import (
    MeteredModel,
    SpendMeter,
    SpendStoppedError,
    jev_http_client,
    last_recorded,
    positive_usd,
    print_spend,
)
from ai_trainer.llm.exercise_shortlist import EXERCISE_SHORTLIST_ID, EXERCISE_SHORTLIST_VERSION
from ai_trainer.llm.extract import ActivitiesMatch, DateMatch, QuestionMatch, SessionMatch
from ai_trainer.llm.goal_kind import GOAL_KIND_ID, GOAL_KIND_VERSION
from ai_trainer.llm.machine_pick import MACHINE_PICK_ID, MACHINE_PICK_VERSION
from ai_trainer.llm.machine_read import MACHINE_READ_TEMPLATE_ID, MACHINE_READ_VERSION
from ai_trainer.llm.onboarding import (
    ABOUT_YOU_TEMPLATE_ID,
    ABOUT_YOU_VERSION,
    GOALS_TEMPLATE_ID,
    GOALS_VERSION,
    LEVEL_TEMPLATE_ID,
    SCHEDULE_TEMPLATE_ID,
    SPORT_STEP_VERSION,
    AboutYouMatch,
    GoalsMatch,
    LevelMatch,
    ScheduleMatch,
)
from ai_trainer.llm.openrouter_settings import provider_config, reasoning_at
from ai_trainer.llm.passage_relevance import (
    PASSAGE_RELEVANCE_ID,
    PASSAGE_RELEVANCE_QUESTION,
    PASSAGE_RELEVANCE_VERSION,
)
from ai_trainer.llm.picture_brief import (
    PICTURE_BRIEF_TEMPLATE_ID,
    PICTURE_BRIEF_VERSION,
    PictureBriefMatch,
)
from ai_trainer.llm.picture_brief_check import (
    PICTURE_BRIEF_CHECK_ID,
    PICTURE_BRIEF_CHECK_VERSION,
    BriefCheckThresholds,
)
from ai_trainer.llm.plan_answer import PLAN_ANSWER_VERSION
from ai_trainer.llm.plan_generate import PLAN_GENERATE_TEMPLATE_ID, PLAN_GENERATE_VERSION
from ai_trainer.llm.prompts.registry import PromptRegistry
from ai_trainer.llm.prompts.template import PromptTemplate, TemplateOutput
from ai_trainer.llm.question_sport import QUESTION_SPORT_ID, QUESTION_SPORT_VERSION
from ai_trainer.llm.router import (
    ACTIVE_ROUTER_VERSION,
    ROUTER_TEMPLATE_ID,
    IntentKindsMatch,
    LogSessionSportMatch,
)
from ai_trainer.llm.router_fast import ROUTER_FAST_ID, ROUTER_FAST_VERSION, RouterFastThresholds
from ai_trainer.llm.safety_screen import SAFETY_SCREEN_ID, SAFETY_SCREEN_VERSION
from ai_trainer.llm.simple_howto import (
    SIMPLE_HOWTO_TEMPLATE_ID,
    SIMPLE_HOWTO_VERSION,
    SimpleHowtoMatch,
)
from ai_trainer.llm.simple_howto_check import (
    SIMPLE_HOWTO_CHECK_ID,
    SIMPLE_HOWTO_CHECK_VERSION,
    HowtoCheckThresholds,
)
from ai_trainer.settings import Settings

_REPO_ROOT = Path(__file__).resolve().parents[4]
_EVALS_ROOT = _REPO_ROOT / "evals"
_PROMPTS_ROOT = Path(__file__).resolve().parent.parent / "prompts"
_DECISIONS_ROOT = DECISIONS_ROOT

# A smoke runner of its own: a decision set's grades its cases on Jev, and an answer template's
# runs them on the MCP tools, neither of which `run_smoke_set` does.
type DecisionSmokeRunner = Callable[[SmokeSet, Model], Awaitable[list[SmokeCaseResult]]]

# Each decision set's probability questions and the `Settings` field holding the threshold
# its label is graded at (ADR-0020); the baseline records the values.
_DECISION_THRESHOLDS: dict[str, dict[str, str]] = {
    "safety_screen": {"pain": "safety_screen_pain_threshold"},
    # Each question at its own threshold: a summary passes only when both do (ADR-0031, #591).
    SIMPLE_HOWTO_CHECK_ID: {
        "keeps_cues": "exercise_simple_howto_check_threshold",
        "adds_nothing": "exercise_simple_howto_check_adds_threshold",
    },
    # Each question at its own threshold: a brief is drawn only when both pass (ADR-0031, #642).
    PICTURE_BRIEF_CHECK_ID: {
        "same_movement": "picture_brief_check_movement_threshold",
        "keeps_rules": "picture_brief_check_rules_threshold",
    },
    PASSAGE_RELEVANCE_ID: {PASSAGE_RELEVANCE_QUESTION: "passage_relevance_threshold"},
}


def _default_registry() -> PromptRegistry:
    """The app's own templates (`build_prompt_registry`), so evals run what the app runs."""
    return build_prompt_registry(_PROMPTS_ROOT, default_sport_registry())


_EVALUATORS: dict[str, tuple[type[Evaluator[EvalCaseInputs, BaseModel, object]], ...]] = {
    "router": (IntentKindsMatch, LogSessionSportMatch),
    "chitchat": (JevCheck, ChitchatBoundaryCheck),
    # Graded on the converted values, so any unit for the same height passes (ADR-0028).
    ABOUT_YOU_TEMPLATE_ID: (AboutYouMatch,),
    # Dates and lengths are graded worked out, so "by June" and "30 June" both pass.
    GOALS_TEMPLATE_ID: (GoalsMatch,),
    LEVEL_TEMPLATE_ID: (LevelMatch,),
    SCHEDULE_TEMPLATE_ID: (ScheduleMatch,),
    # Positions, the no-text rule and the name, graded in code (ADR-0031, #532).
    PICTURE_BRIEF_TEMPLATE_ID: (PictureBriefMatch,),
    # Length and the no-new-digits rule in code; the cues by the set's judge (ADR-0031, #589).
    SIMPLE_HOWTO_TEMPLATE_ID: (SimpleHowtoMatch,),
    # Every sport's extraction template is graded the same way, in code (ADR-0006, ADR-0014),
    # one that may ask on whether it asked (ticket #164), and a set may grade the session's own
    # fields (#622).
    **{
        plugin.extraction.template_id: (DateMatch, ActivitiesMatch, SessionMatch, QuestionMatch)
        if plugin.extraction.question is not None
        else (DateMatch, ActivitiesMatch, SessionMatch)
        for plugin in default_sport_registry().all()
        if plugin.extraction is not None
    },
}


def _evaluators_for(
    template_id: str,
) -> tuple[type[Evaluator[EvalCaseInputs, BaseModel, object]], ...]:
    """The custom `Evaluator` types a template's dataset references by name."""
    return _EVALUATORS.get(template_id, ())


# Every output an extraction that may ask can return, at any version: a version from before
# its question still reads the dataset's question cases, and fails them (#208).
_EXPECTED_OUTPUTS: dict[str, tuple[type[BaseModel], ...]] = {
    plugin.extraction.template_id: (plugin.extraction.output_type, plugin.extraction.question.type)
    for plugin in default_sport_registry().all()
    if plugin.extraction is not None and plugin.extraction.question is not None
}


def _expected_output_types(template_id: str) -> tuple[type[BaseModel], ...] | None:
    """The types a template's dataset is read with, when they're more than its own outputs."""
    return _EXPECTED_OUTPUTS.get(template_id)


def _active_versions(sports: SportRegistry) -> dict[str, int]:
    """The version of each template and decision set the app runs, read from where the app
    reads it, so a run without `--version` measures what ships (#208)."""
    return {
        ROUTER_TEMPLATE_ID: ACTIVE_ROUTER_VERSION,
        CHITCHAT_TEMPLATE_ID: chitchat_template().version,
        ABOUT_YOU_TEMPLATE_ID: ABOUT_YOU_VERSION,
        GOALS_TEMPLATE_ID: GOALS_VERSION,
        LEVEL_TEMPLATE_ID: SPORT_STEP_VERSION,
        SCHEDULE_TEMPLATE_ID: SPORT_STEP_VERSION,
        PICTURE_BRIEF_TEMPLATE_ID: PICTURE_BRIEF_VERSION,
        SIMPLE_HOWTO_TEMPLATE_ID: SIMPLE_HOWTO_VERSION,
        **{
            plugin.extraction.template_id: plugin.extraction.version
            for plugin in sports.all()
            if plugin.extraction is not None
        },
        ROUTER_FAST_ID: ROUTER_FAST_VERSION,
        **{
            plugin.answers.template_id: plugin.answers.version
            for plugin in sports.all()
            if plugin.answers is not None
        },
        SAFETY_SCREEN_ID: SAFETY_SCREEN_VERSION,
        EXERCISE_SHORTLIST_ID: EXERCISE_SHORTLIST_VERSION,
        QUESTION_SPORT_ID: QUESTION_SPORT_VERSION,
        SIMPLE_HOWTO_CHECK_ID: SIMPLE_HOWTO_CHECK_VERSION,
        PICTURE_BRIEF_CHECK_ID: PICTURE_BRIEF_CHECK_VERSION,
        GOAL_KIND_ID: GOAL_KIND_VERSION,
        MACHINE_PICK_ID: MACHINE_PICK_VERSION,
        MACHINE_READ_TEMPLATE_ID: MACHINE_READ_VERSION,
        PASSAGE_RELEVANCE_ID: PASSAGE_RELEVANCE_VERSION,
        PLAN_GENERATE_TEMPLATE_ID: PLAN_GENERATE_VERSION,
        PLAN_ANSWER_TEMPLATE_ID: PLAN_ANSWER_VERSION,
    }


def _version_to_run(item_id: str, requested: int | None, known: list[int]) -> int | None:
    """`requested`, or the app's version; `None`, with one line printed, when it isn't one of
    `known`, before any key is read or model built."""
    version = (
        requested
        if requested is not None
        else _active_versions(default_sport_registry()).get(item_id)
    )
    if version is None:
        print(
            f"The app runs no version of {item_id}; pass --version "
            + " or ".join(str(number) for number in known),
            file=sys.stderr,
        )
        return None
    if version not in known:
        print(
            f"No version {version}: {item_id} has versions "
            + ", ".join(str(number) for number in known),
            file=sys.stderr,
        )
        return None
    return version


def _is_decision_set(item_id: str) -> bool:
    return (_DECISIONS_ROOT / item_id).is_dir()


def _decision_thresholds(decision_id: str, settings: Settings) -> dict[str, float]:
    return {
        question: float(getattr(settings, field))
        for question, field in _DECISION_THRESHOLDS.get(decision_id, {}).items()
    }


def _router_fast_thresholds(settings: Settings) -> RouterFastThresholds:
    return RouterFastThresholds(
        multi_request=settings.router_fast_multi_request_threshold,
        intent=settings.router_fast_intent_threshold,
        sport=settings.router_fast_sport_threshold,
        plausible_floor=settings.router_fast_plausible_sport_floor,
        sport_question=settings.router_fast_sport_question_threshold,
    )


def _positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1, got {number}")
    return number


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ai-trainer-evals")
    subparsers = parser.add_subparsers(dest="command", required=True)

    run_parser = subparsers.add_parser("run", help="Run a template's eval dataset")
    run_parser.add_argument("template_id")
    run_parser.add_argument(
        "--version", type=int, default=None, help="Defaults to the version the app runs"
    )
    run_parser.add_argument("--model", default=None, help="Overrides the model under test")
    run_parser.add_argument(
        "--repeat",
        type=_positive_int,
        default=1,
        help="Runs every case N times; the baseline averages over all runs",
    )
    run_parser.add_argument(
        "--promote",
        action="store_true",
        help="Writes the run's figures to the committed baseline, even on a regression",
    )

    smoke_parser = subparsers.add_parser(
        "smoke", help="Run a smoke set (evals/smoke/<id>.yaml) once per case (ADR-0034)"
    )
    smoke_parser.add_argument("smoke_id", nargs="?", default=None)
    smoke_parser.add_argument("--all", action="store_true", help="Run every smoke set")
    smoke_parser.add_argument("--model", default=None, help="Overrides the model under test")

    for subparser in (run_parser, smoke_parser):
        subparser.add_argument(
            "--max-usd",
            type=positive_usd,
            required=True,
            help="No new call starts once the reported cost reaches it",
        )

    return parser


async def execute(
    args: argparse.Namespace,
    *,
    version: int,
    settings: Settings,
    registry: PromptRegistry,
    datasets_root: Path,
    baselines_root: Path,
    reports_root: Path,
    model: Model,
    model_id: str,
    judge_model: Model,
    judge_model_id: str,
    custom_evaluator_types: Sequence[type[Evaluator[EvalCaseInputs, BaseModel, object]]] = (),
    expected_output_types: tuple[type[BaseModel], ...] | None = None,
    meter: SpendMeter | None = None,
) -> int:
    """The testable core: `model`/`judge_model` are already-resolved `Model` instances, so a
    test injects a scripted `FunctionModel` here instead of a real `OpenRouterModel`."""
    meter = meter or SpendMeter(args.max_usd)
    _print_header(args.template_id, version, model_id)
    _print_run_plan(args, meter, datasets_root / f"{args.template_id}.yaml", reports_root)
    try:
        result = await run_eval(
            registry=registry,
            template_id=args.template_id,
            version=version,
            model=MeteredModel(model, meter),
            model_id=model_id,
            judge_model=MeteredModel(judge_model, meter),
            judge_model_id=judge_model_id,
            datasets_root=datasets_root,
            baselines_root=baselines_root,
            reports_root=reports_root,
            custom_evaluator_types=custom_evaluator_types,
            repeat=args.repeat,
            promote=args.promote,
            expected_output_types=expected_output_types,
            timeout_seconds=call_timeout_seconds(registry.get(args.template_id, version), settings),
            meter=meter,
        )
    except (JudgeModelMatchesModelUnderTestError, CaseFailedError, EvaluatorFailedError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except SpendStoppedError:
        return 1
    finally:
        _print_spent(meter)

    return _report_outcome(
        args, baselines_root=baselines_root, changes=[], regressions=result.regressions
    )


async def execute_smoke(
    args: argparse.Namespace,
    *,
    smoke_root: Path,
    registry: PromptRegistry,
    versions: Mapping[str, int],
    model_for: Callable[[str], tuple[Model, str]],
    judge: Callable[[], tuple[Model, str]],
    decision_runners: Mapping[str, DecisionSmokeRunner] | None = None,
    knowledge_for: Mapping[str, Callable[[SmokeSet], KnowledgeSource]] | None = None,
    timeout_for: Callable[[str], float] | None = None,
    reports_root: Path | None = None,
    meter: SpendMeter | None = None,
) -> int:
    """Runs one smoke set, or all of them, once per case (ADR-0034). Every set is read and
    checked first; `model_for` and `judge` are called only after that, so a typo or a bad set
    makes no model call. A test injects scripted models through them. A set named in
    `decision_runners` is a decision set: its runner grades it on Jev, with no prompt template.
    A template in `knowledge_for` reports whose passages its set runs on, read before any call.
    With `reports_root`, each set run writes `<reports_root>/smoke/<id>.json`."""
    meter = meter or SpendMeter(args.max_usd)
    runners = decision_runners or {}
    ids = smoke_ids(smoke_root) if args.all else [args.smoke_id]
    if not ids:
        print(f"No smoke sets in {smoke_root}", file=sys.stderr)
        return 1
    try:
        sets = [read_smoke_set(i, smoke_root=smoke_root, known_templates=versions) for i in ids]
        knowledge = _knowledge_sources(sets, knowledge_for or {})
        # Models are built, never called, and the judge is checked before the first call, so a
        # clash can't surface after earlier sets have already cost money.
        planned = [(smoke_set, *model_for(smoke_set.template_id)) for smoke_set in sets]
        judged = [model_id for smoke_set, _, model_id in planned if smoke_set.has_judge]
        if judged:
            judge_model, judge_model_id = judge()
            if judge_model_id in judged:
                raise SmokeError(str(JudgeModelMatchesModelUnderTestError(judge_model_id)))
            set_default_judge_model(MeteredModel(judge_model, meter))
        for smoke_set in sets:
            _print_plan(
                smoke_set.id,
                planned_calls(smoke_set.dataset, tool_loop=_calls_vary(smoke_set)),
                meter,
                _smoke_report_path(reports_root, smoke_set.id),
            )
        failures = sets_run = cases_not_run = 0
        for smoke_set, model, model_id in planned:
            if meter.stopped is not None:
                print(f"NOT RUN set {smoke_set.id}")
                cases_not_run += len(smoke_set.cases)
                continue
            runner = runners.get(smoke_set.template_id)
            before = meter.record()
            source = knowledge.get(smoke_set.id)
            _print_knowledge(source)
            results = await _run_one_smoke_set(
                smoke_set,
                registry=registry,
                version=versions[smoke_set.template_id],
                model=MeteredModel(model, meter),
                model_id=model_id,
                decision_runner=runner,
                timeout_seconds=(
                    timeout_for(smoke_set.template_id)
                    if timeout_for is not None and runner is None
                    else None
                ),
            )
            sets_run += 1
            failures += sum(result.counts_as_failure for result in results)
            cases_not_run += sum(result.not_run for result in results)
            if (path := _smoke_report_path(reports_root, smoke_set.id)) is not None:
                write_smoke_report(
                    path,
                    results,
                    set_id=smoke_set.id,
                    version=versions[smoke_set.template_id],
                    model_id=model_id,
                    spend=meter.record().since(before),
                    knowledge=source,
                )
    except SmokeError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    finally:
        _print_spent(meter)
    if meter.stopped is None:
        print(f"{len(sets)} smoke set(s), {failures} failing case(s)")
    else:
        print(
            f"{sets_run} of {len(sets)} smoke set(s), {failures} failing case(s), "
            f"{cases_not_run} case(s) not run"
        )
    return 1 if failures or meter.stopped is not None else 0


def _knowledge_sources(
    sets: Sequence[SmokeSet], knowledge_for: Mapping[str, Callable[[SmokeSet], KnowledgeSource]]
) -> dict[str, KnowledgeSource]:
    return {
        smoke_set.id: knowledge_for[smoke_set.template_id](smoke_set)
        for smoke_set in sets
        if smoke_set.template_id in knowledge_for
    }


def _print_knowledge(source: KnowledgeSource | None) -> None:
    if source is not None:
        print(f"knowledge_source_mode: {source.mode}, {source.source_count} source(s)", flush=True)


async def _run_one_smoke_set(
    smoke_set: SmokeSet,
    *,
    registry: PromptRegistry,
    version: int,
    model: Model,
    model_id: str,
    decision_runner: DecisionSmokeRunner | None = None,
    timeout_seconds: float | None = None,
) -> list[SmokeCaseResult]:
    """Runs a set and prints its cases."""
    _print_header(smoke_set.id, version, model_id)
    if decision_runner is not None:
        results = await decision_runner(smoke_set, model)
    else:
        results = await run_smoke_set(
            smoke_set,
            registry=registry,
            version=version,
            model=model,
            model_id=model_id,
            evaluator_types=_evaluators_for(smoke_set.template_id),
            expected_output_types=_expected_output_types(smoke_set.template_id),
            timeout_seconds=timeout_seconds,
        )
    for result in results:
        print(_smoke_line(result), flush=True)
    return results


def _smoke_report_path(reports_root: Path | None, smoke_id: str) -> Path | None:
    return None if reports_root is None else reports_root / "smoke" / f"{smoke_id}.json"


def _calls_vary(smoke_set: SmokeSet) -> bool:
    """A tool loop asks as often as it likes, and a plan's passages each go to Jev first."""
    return _is_answer_set(smoke_set) or smoke_set.template_id == PLAN_GENERATE_TEMPLATE_ID


def _is_answer_set(smoke_set: SmokeSet) -> bool:
    return smoke_set.template_id == PLAN_ANSWER_TEMPLATE_ID or any(
        plugin.answers is not None and plugin.answers.template_id == smoke_set.template_id
        for plugin in default_sport_registry().all()
    )


def _print_plan(
    item_id: str, planned: PlannedCalls, meter: SpendMeter, report: Path | None
) -> None:
    """What the run plans to spend, before its first call (#986)."""
    last = "unknown" if report is None else last_recorded(report)
    print(
        f"{item_id}: planned: {planned.line()}, limit ${meter.max_usd:f}, "
        f"last recorded cost: {last}",
        flush=True,
    )


def _print_run_plan(
    args: argparse.Namespace,
    meter: SpendMeter,
    dataset: Path,
    reports_root: Path,
    *,
    graded: bool = True,
) -> None:
    planned = planned_calls(yaml.safe_load(dataset.read_text()), repeat=args.repeat, graded=graded)
    _print_plan(args.template_id, planned, meter, reports_root / f"{args.template_id}.json")


def _print_spent(meter: SpendMeter) -> None:
    record = meter.record()
    if record.calls or record.stopped is not None:
        print_spend(record)


def _smoke_line(result: SmokeCaseResult) -> str:
    line = _outcome_line(result)
    return line if result.knowledge is None else f"{line} [{result.knowledge}]"


def _outcome_line(result: SmokeCaseResult) -> str:
    if result.not_run:
        return f"NOT RUN {result.name}"
    if result.gap is not None:
        label = "FIXED?" if result.passed else "KNOWN GAP"
        return f"{label} {result.gap} {result.name}"
    if result.passed:
        return f"PASS {result.name}"
    return f"FAIL {result.name}: {result.detail}"


def _print_header(item_id: str, version: int, model_id: str) -> None:
    """What the run measures, before its first model call (#208)."""
    print(f"{item_id} v{version} ({model_id})", flush=True)


def _report_outcome(
    args: argparse.Namespace,
    *,
    baselines_root: Path,
    changes: Sequence[str],
    regressions: Sequence[str],
) -> int:
    """Prints what changed, each regression, and whether the baseline was written; a promoted
    regression is written too, for the owner to approve at the `/tune-prompt` gate (#208)."""
    for change in changes:
        print(f"CHANGED: {change}")
    for regression in regressions:
        print(f"REGRESSION: {regression}", file=sys.stderr)
    if args.promote:
        print(f"PROMOTED: {baselines_root / f'{args.template_id}.json'}")
    else:
        print("baseline not written (pass --promote to write it)")
    return 1 if regressions else 0


async def execute_decision(
    args: argparse.Namespace,
    *,
    version: int,
    loader: DecisionSetLoader,
    model: Model,
    model_id: str,
    thresholds: dict[str, float],
    datasets_root: Path,
    baselines_root: Path,
    reports_root: Path,
    meter: SpendMeter | None = None,
) -> int:
    """The decision-set counterpart of `execute`; a test injects a fake `DecisionModel`."""
    meter = meter or SpendMeter(args.max_usd)
    _print_header(args.template_id, version, model_id)
    _print_run_plan(args, meter, datasets_root / f"{args.template_id}.yaml", reports_root)
    try:
        result = await run_decision_eval(
            loader=loader,
            decision_id=args.template_id,
            version=version,
            model=MeteredModel(model, meter),
            model_id=model_id,
            thresholds=thresholds,
            datasets_root=datasets_root,
            baselines_root=baselines_root,
            reports_root=reports_root,
            repeat=args.repeat,
            promote=args.promote,
            meter=meter,
        )
    except (CaseFailedError, EvaluatorFailedError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except SpendStoppedError:
        return 1
    finally:
        _print_spent(meter)

    return _report_outcome(
        args,
        baselines_root=baselines_root,
        changes=result.changes,
        regressions=result.regressions,
    )


async def execute_router_fast(
    args: argparse.Namespace,
    *,
    version: int,
    loader: DecisionSetLoader,
    model: Model,
    model_id: str,
    thresholds: RouterFastThresholds,
    datasets_root: Path,
    baselines_root: Path,
    reports_root: Path,
    meter: SpendMeter | None = None,
) -> int:
    """`router_fast`'s counterpart of `execute_decision`; a test injects a fake `DecisionModel`."""
    meter = meter or SpendMeter(args.max_usd)
    _print_header(args.template_id, version, model_id)
    # It runs on the router's cases, without the router's evaluators.
    _print_run_plan(
        args, meter, datasets_root / f"{ROUTER_TEMPLATE_ID}.yaml", reports_root, graded=False
    )
    try:
        result = await run_router_fast_eval(
            loader=loader,
            version=version,
            model=MeteredModel(model, meter),
            model_id=model_id,
            thresholds=thresholds,
            sport_questions=default_sport_registry().sure_log_questions(),
            datasets_root=datasets_root,
            baselines_root=baselines_root,
            reports_root=reports_root,
            repeat=args.repeat,
            promote=args.promote,
            meter=meter,
        )
    except (CaseFailedError, EvaluatorFailedError, FastPathAccuracyError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except SpendStoppedError:
        return 1
    finally:
        _print_spent(meter)

    return _report_outcome(
        args,
        baselines_root=baselines_root,
        changes=result.changes,
        regressions=result.regressions,
    )


def _decision_model(settings: Settings, *, model_override: str | None, api_key: str) -> Model:
    """Jev through OpenRouter's TypeSafe-compatible endpoint, as the app calls it (ADR-0020),
    with its cost read from the raw response."""
    provider = openrouter_jev_provider(api_key, http_client=jev_http_client())
    return TypeSafeModel(model_override or settings.decision_model, provider=provider)


def call_timeout_seconds(
    template: PromptTemplate[BaseModel, TemplateOutput], settings: Settings
) -> float:
    """The template's own call timeout from `Settings`, or `llm_call_timeout_seconds` when unset
    (ADR-0026)."""
    override: float | None = (
        getattr(settings, template.timeout_settings_key)
        if template.timeout_settings_key is not None
        else None
    )
    return override if override is not None else settings.llm_call_timeout_seconds


def _model_under_test(
    template: PromptTemplate[BaseModel, TemplateOutput],
    settings: Settings,
    *,
    model_override: str | None,
    provider: OpenRouterProvider,
) -> OpenRouterModel:
    """The template's model from `Settings`, with its provider preferences and at its reasoning
    effort, as the app sends it. A `--model` override drops the preferences, since an `only`
    list or quantization may not fit that model, but keeps the effort."""
    model_settings = OpenRouterModelSettings()
    effort: ReasoningEffort | None = (
        getattr(settings, template.reasoning_effort_settings_key)
        if template.reasoning_effort_settings_key is not None
        else None
    )
    if effort is not None:
        model_settings["openrouter_reasoning"] = reasoning_at(effort)
    if model_override is not None:
        return OpenRouterModel(model_override, provider=provider, settings=model_settings or None)
    model_id: str = getattr(settings, template.model_settings_key)
    preferences: ProviderPreferences | None = (
        getattr(settings, template.provider_settings_key)
        if template.provider_settings_key is not None
        else None
    )
    if preferences is not None:
        model_settings["openrouter_provider"] = provider_config(preferences)
    return OpenRouterModel(model_id, provider=provider, settings=model_settings or None)


def _knowledge_inbox() -> Path:
    """The owner's local excerpts of approved documents, gitignored (ADR-0043 *Decision* 4)."""
    return _EVALS_ROOT / "knowledge" / "inbox"


def _template_runners(
    settings: Settings,
    registry: PromptRegistry,
    versions: Mapping[str, int],
    meter: SpendMeter | None,
) -> dict[str, DecisionSmokeRunner]:
    """Prompt templates with custom smoke runners (answers, machine_read and plans)."""

    async def answer(smoke_set: SmokeSet, model: Model) -> list[SmokeCaseResult]:
        version = versions[smoke_set.template_id]
        template = registry.get(smoke_set.template_id, version)
        # The passage gate's Jev, inside the tool loop, spends too.
        jev = _decision_model(settings, model_override=None, api_key=_require_api_key(settings))
        return await run_answer_smoke(
            smoke_set,
            model,
            registry=registry,
            version=version,
            max_requests=settings.answer_max_requests,
            inbox=_knowledge_inbox() if smoke_set.template_id == PLAN_ANSWER_TEMPLATE_ID else None,
            decision_model=jev if meter is None else MeteredModel(jev, meter),
            relevance_threshold=settings.passage_relevance_threshold,
            timeout_seconds=call_timeout_seconds(template, settings),
        )

    async def machine_read(smoke_set: SmokeSet, model: Model) -> list[SmokeCaseResult]:
        version = versions[smoke_set.template_id]
        template = registry.get(smoke_set.template_id, version)
        return await run_machine_read_smoke(
            smoke_set,
            model,
            registry=registry,
            version=version,
            smoke_root=_EVALS_ROOT / "smoke",
            timeout_seconds=call_timeout_seconds(template, settings),
        )

    async def plan(smoke_set: SmokeSet, model: Model) -> list[SmokeCaseResult]:
        version = versions[smoke_set.template_id]
        jev = _decision_model(settings, model_override=None, api_key=_require_api_key(settings))
        return await run_plan_smoke(
            smoke_set,
            model,
            registry=registry,
            version=version,
            inbox=_knowledge_inbox(),
            decision_model=jev if meter is None else MeteredModel(jev, meter),
            relevance_threshold=settings.passage_relevance_threshold,
            timeout_seconds=call_timeout_seconds(
                registry.get(smoke_set.template_id, version), settings
            ),
        )

    runners: dict[str, DecisionSmokeRunner] = {
        plugin.answers.template_id: answer
        for plugin in default_sport_registry().all()
        if plugin.answers is not None
    }
    runners[MACHINE_READ_TEMPLATE_ID] = machine_read
    runners[PLAN_GENERATE_TEMPLATE_ID] = plan
    runners[PLAN_ANSWER_TEMPLATE_ID] = answer
    return runners


def _own_runners(
    settings: Settings,
    registry: PromptRegistry,
    versions: Mapping[str, int],
    live_shortlister: LiveShortlister | None = None,
    *,
    meter: SpendMeter | None = None,
) -> tuple[dict[str, DecisionSmokeRunner], dict[str, DecisionSmokeRunner]]:
    """The sets with a runner of their own: the decision sets, then the template runners."""

    async def exercise_shortlist(smoke_set: SmokeSet, model: Model) -> list[SmokeCaseResult]:
        if live_shortlister is None or meter is None or not has_live_cases(smoke_set):
            # Without the entry point's database wiring, or a meter, a live case fails by name.
            return await run_exercise_shortlist_smoke(
                smoke_set, model, threshold=settings.exercise_pick_threshold
            )
        # Live cases read the app's shortlist from the database (ticket #429).
        async with live_shortlister(meter) as shortlist:
            return await run_exercise_shortlist_smoke(
                smoke_set, model, threshold=settings.exercise_pick_threshold, shortlist=shortlist
            )

    async def router_fast(smoke_set: SmokeSet, model: Model) -> list[SmokeCaseResult]:
        return await run_router_fast_smoke(
            smoke_set,
            model,
            thresholds=_router_fast_thresholds(settings),
            sport_questions=default_sport_registry().sure_log_questions(),
        )

    async def question_sport(smoke_set: SmokeSet, model: Model) -> list[SmokeCaseResult]:
        return await run_question_sport_smoke(
            smoke_set,
            model,
            threshold=settings.question_sport_threshold,
            plan_threshold=settings.question_plan_threshold,
            plan_floor=settings.question_plan_floor,
        )

    async def simple_howto_check(smoke_set: SmokeSet, model: Model) -> list[SmokeCaseResult]:
        return await run_simple_howto_check_smoke(
            smoke_set,
            model,
            thresholds=HowtoCheckThresholds(
                keeps_cues=settings.exercise_simple_howto_check_threshold,
                adds_nothing=settings.exercise_simple_howto_check_adds_threshold,
            ),
        )

    async def picture_brief_check(smoke_set: SmokeSet, model: Model) -> list[SmokeCaseResult]:
        return await run_picture_brief_check_smoke(
            smoke_set,
            model,
            thresholds=BriefCheckThresholds(
                same_movement=settings.picture_brief_check_movement_threshold,
                keeps_rules=settings.picture_brief_check_rules_threshold,
            ),
        )

    async def goal_kind(smoke_set: SmokeSet, model: Model) -> list[SmokeCaseResult]:
        return await run_goal_kind_smoke(smoke_set, model, threshold=settings.goal_kind_threshold)

    async def machine_pick(smoke_set: SmokeSet, model: Model) -> list[SmokeCaseResult]:
        return await run_machine_pick_smoke(
            smoke_set, model, threshold=settings.machine_pick_threshold
        )

    async def passage_relevance(smoke_set: SmokeSet, model: Model) -> list[SmokeCaseResult]:
        return await run_passage_relevance_smoke(
            smoke_set, model, threshold=settings.passage_relevance_threshold
        )

    decision_runners: dict[str, DecisionSmokeRunner] = {
        EXERCISE_SHORTLIST_ID: exercise_shortlist,
        ROUTER_FAST_ID: router_fast,
        QUESTION_SPORT_ID: question_sport,
        SIMPLE_HOWTO_CHECK_ID: simple_howto_check,
        PICTURE_BRIEF_CHECK_ID: picture_brief_check,
        GOAL_KIND_ID: goal_kind,
        MACHINE_PICK_ID: machine_pick,
        PASSAGE_RELEVANCE_ID: passage_relevance,
    }
    return decision_runners, _template_runners(settings, registry, versions, meter)


def _main_smoke(
    args: argparse.Namespace, settings: Settings, live_shortlister: LiveShortlister | None
) -> int:
    registry = _default_registry()
    provider: OpenRouterProvider | None = None

    def openrouter() -> OpenRouterProvider:
        nonlocal provider
        if provider is None:
            provider = OpenRouterProvider(api_key=_require_api_key(settings))
        return provider

    versions = _active_versions(default_sport_registry())
    meter = SpendMeter(args.max_usd)
    decision_runners, answer_runners = _own_runners(
        settings, registry, versions, live_shortlister, meter=meter
    )

    def model_for(template_id: str) -> tuple[Model, str]:
        if template_id in decision_runners:
            decision_model = _decision_model(
                settings, model_override=args.model, api_key=_require_api_key(settings)
            )
            return decision_model, decision_model.model_name
        template = registry.get(template_id, versions[template_id])
        model = _model_under_test(
            template, settings, model_override=args.model, provider=openrouter()
        )
        return model, model.model_name

    def judge() -> tuple[Model, str]:
        judge_model = _judge_model(settings.eval_judge_model, provider=openrouter())
        return judge_model, judge_model.model_name

    def timeout_for(template_id: str) -> float:
        return call_timeout_seconds(registry.get(template_id, versions[template_id]), settings)

    return asyncio.run(
        execute_smoke(
            args,
            smoke_root=_EVALS_ROOT / "smoke",
            registry=registry,
            versions=versions,
            model_for=model_for,
            judge=judge,
            decision_runners={**decision_runners, **answer_runners},
            knowledge_for={
                PLAN_GENERATE_TEMPLATE_ID: lambda smoke_set: plan_knowledge(
                    smoke_set, _knowledge_inbox()
                ),
                PLAN_ANSWER_TEMPLATE_ID: lambda smoke_set: plan_answer_knowledge(
                    smoke_set, _knowledge_inbox()
                ),
            },
            timeout_for=timeout_for,
            reports_root=_EVALS_ROOT / "reports",
            meter=meter,
        )
    )


def main(
    argv: Sequence[str] | None = None, *, live_shortlister: LiveShortlister | None = None
) -> int:
    """`live_shortlister` opens the app's exercise shortlist on the database; only the entry
    point (`ai_trainer.evals_main`) can build one (ADR-0003)."""
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.command == "smoke" and args.all == (args.smoke_id is not None):
        parser.error("smoke takes one set ID, or --all")
    settings = Settings()
    if args.command == "smoke":
        return _main_smoke(args, settings, live_shortlister)
    registry = _default_registry()
    loader = DecisionSetLoader(root=_DECISIONS_ROOT)
    template_versions = registry.versions(args.template_id)

    if _is_decision_set(args.template_id):
        if template_versions:
            print(
                f"{args.template_id!r} is both a prompt template and a decision set; rename one.",
                file=sys.stderr,
            )
            return 1
        version = _version_to_run(args.template_id, args.version, loader.versions(args.template_id))
        if version is None:
            return 1
        return _main_decision(args, settings, version=version, loader=loader)

    if not template_versions:
        print(f"No prompt template or decision set named {args.template_id!r}", file=sys.stderr)
        return 1
    version = _version_to_run(args.template_id, args.version, template_versions)
    if version is None:
        return 1
    template = registry.get(args.template_id, version)
    judge_model_id = settings.eval_judge_model

    api_key = _api_key(settings)
    if api_key is None:
        return 1
    # Built, never called, unless the dataset holds a `JevCheck` (ADR-0009 amendment).
    meter = SpendMeter(args.max_usd)
    jev = _decision_model(settings, model_override=None, api_key=api_key)
    configure_jev_check(MeteredModel(jev, meter))
    provider = OpenRouterProvider(api_key=api_key)
    model = _model_under_test(template, settings, model_override=args.model, provider=provider)
    model_id = model.model_name
    judge_model = _judge_model(judge_model_id, provider=provider)

    return asyncio.run(
        execute(
            args,
            version=version,
            settings=settings,
            registry=registry,
            datasets_root=_EVALS_ROOT / "datasets",
            baselines_root=_EVALS_ROOT / "baselines",
            reports_root=_EVALS_ROOT / "reports",
            model=model,
            model_id=model_id,
            judge_model=judge_model,
            judge_model_id=judge_model_id,
            custom_evaluator_types=_evaluators_for(args.template_id),
            expected_output_types=_expected_output_types(args.template_id),
            meter=meter,
        )
    )


def _judge_model(model_id: str, *, provider: OpenRouterProvider) -> OpenRouterModel:
    """The judge at `temperature=0` (ADR-0009), unless its profile has `openai_supports_reasoning`:
    Pydantic AI drops sampling parameters from such a model and warns on every request. A
    profile that only says `thinking_always_enabled` keeps `temperature=0`, because that flag
    means reasoning can't be turned off, not that sampling is refused (#484). The profile
    decides, not a list of IDs; an ID whose profile says nothing keeps `temperature=0`."""
    judge = OpenRouterModel(model_id, provider=provider)
    if judge.profile.get("openai_supports_reasoning"):
        return judge
    return OpenRouterModel(model_id, provider=provider, settings=ModelSettings(temperature=0))


def _api_key(settings: Settings) -> str | None:
    api_key = settings.openrouter_api_key.get_secret_value()
    if not api_key.strip():
        # `OpenRouterProvider` would raise a bare `UserError` traceback here (found at #109).
        print(
            "OPENROUTER_API_KEY is blank: set it in .env to your OpenRouter key, then re-run.",
            file=sys.stderr,
        )
        return None
    return api_key


def _require_api_key(settings: Settings) -> str:
    api_key = _api_key(settings)
    if api_key is None:
        raise SmokeError("No OpenRouter key; nothing was run")
    return api_key


def _main_decision(
    args: argparse.Namespace, settings: Settings, *, version: int, loader: DecisionSetLoader
) -> int:
    api_key = _api_key(settings)
    if api_key is None:
        return 1
    model = _decision_model(settings, model_override=args.model, api_key=api_key)
    if args.template_id == ROUTER_FAST_ID:
        return asyncio.run(
            execute_router_fast(
                args,
                version=version,
                loader=loader,
                model=model,
                model_id=model.model_name,
                thresholds=_router_fast_thresholds(settings),
                datasets_root=_EVALS_ROOT / "datasets",
                baselines_root=_EVALS_ROOT / "baselines",
                reports_root=_EVALS_ROOT / "reports",
            )
        )
    return asyncio.run(
        execute_decision(
            args,
            version=version,
            loader=loader,
            model=model,
            model_id=model.model_name,
            thresholds=_decision_thresholds(args.template_id, settings),
            datasets_root=_EVALS_ROOT / "datasets",
            baselines_root=_EVALS_ROOT / "baselines",
            reports_root=_EVALS_ROOT / "reports",
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())  # pragma: no cover -- only runs via direct script execution
