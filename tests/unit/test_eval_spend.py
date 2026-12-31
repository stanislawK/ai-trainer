"""Evals spend limit and record (#986, ADR-0034): every model an eval calls goes through one
meter per command. All models here are scripted; no test makes a real call."""

import asyncio
import contextlib
import json
from collections.abc import Callable, Sequence
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import httpx2
import pytest
import yaml
from pydantic_ai import Agent, ModelMessage, ModelResponse, TextPart, ToolCallPart, models
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.models import Model
from pydantic_ai.models.decision import DecisionRequest, DecisionResponse
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.typesafe import TypeSafeModel
from pydantic_ai.providers.typesafe import TypeSafeProvider
from pydantic_ai.settings import ModelSettings
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer import evals_main
from ai_trainer.domain.exercises import ExerciseCandidate
from ai_trainer.llm.decision_gateway import OPENROUTER_SYSTEM_ONE_BASE_URL
from ai_trainer.llm.decisions.loader import DecisionSetLoader
from ai_trainer.llm.evals import cli as cli_module
from ai_trainer.llm.evals.cli import (
    _build_parser,
    execute,
    execute_decision,
    execute_router_fast,
    execute_smoke,
)
from ai_trainer.llm.evals.jev_check import JevCheck, configure_jev_check
from ai_trainer.llm.evals.planned_calls import PlannedCalls, planned_calls
from ai_trainer.llm.evals.spend import (
    MeteredClient,
    MeteredModel,
    SpendMeter,
    SpendRecord,
    jev_http_client,
    last_recorded,
    note_cost,
)
from ai_trainer.llm.exercise_shortlist import EXERCISE_SHORTLIST_ID
from ai_trainer.llm.prompts.registry import PromptRegistry
from tests.unit.test_eval_cli import (
    _FAST_HI,
    _FAST_RIDE,
    _FAST_THRESHOLDS,
    _registry,
    _settings,
)
from tests.unit.test_eval_decisions import ScriptedJev
from tests.unit.test_eval_router_fast import ScriptedJev as FastJev
from tests.unit.test_eval_router_fast import _write as _write_router_cases
from tests.unit.test_eval_smoke import _case, _write_set
from tests.unit.test_eval_smoke import _registry as _smoke_registry
from tests.unit.test_exercise_shortlist_smoke import ScriptedJev as ShortlistJev
from tests.unit.test_exercise_shortlist_smoke import _live
from tests.unit.test_exercise_shortlist_smoke import _set as _live_set

_ROOT = Path(__file__).resolve().parents[2]
_FIXTURES = Path(__file__).parent.parent / "fixtures"
_MODEL_ID = "under-test/model"
_JUDGE_ID = "judge/model"
_JUDGE = {"LLMJudge": {"rubric": "Is it kind?"}}


@pytest.fixture(autouse=True)
def _allow_fake_decision_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    """`DecisionModel.request` checks the no-model-requests guard even for a fake subclass."""
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)


class _Scripted:
    """A model that replies for `cost` USD each call, or raises `error`."""

    def __init__(
        self,
        *,
        cost: float | None = 0.02,
        error: Exception | None = None,
        model_name: str = _MODEL_ID,
    ) -> None:
        self.cost = cost
        self.error = error
        self.calls = 0

        async def reply(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            self.calls += 1
            if self.error is not None:
                raise self.error
            details = None if self.cost is None else {"cost": self.cost}
            if info.output_tools and "pass" in str(info.output_tools[0].parameters_json_schema):
                part: TextPart | ToolCallPart = ToolCallPart(
                    info.output_tools[0].name, {"reason": "fine", "pass": True, "score": 1.0}
                )
            else:
                part = TextPart('{"reply": "hi Alex"}')
            return ModelResponse(parts=[part], provider_details=details)

        self.model = FunctionModel(reply, model_name=model_name)


def _payment_required() -> ModelHTTPError:
    return ModelHTTPError(status_code=402, model_name=_MODEL_ID, body={"message": "no credits"})


def _cases(count: int) -> list[dict[str, object]]:
    return [_case(f"c{number}", "hi Alex") for number in range(1, count + 1)]


async def _smoke(
    root: Path,
    argv: list[str],
    under_test: Model,
    *,
    judge: Model | None = None,
    limit: str = "1",
) -> int:
    return await execute_smoke(
        _build_parser().parse_args(["smoke", *argv, "--max-usd", limit]),
        smoke_root=root / "smoke",
        registry=_smoke_registry("sample"),
        versions={"sample": 1},
        model_for=lambda _: (under_test, _MODEL_ID),
        judge=lambda: (judge or under_test, _JUDGE_ID),
        reports_root=root / "reports",
    )


def _smoke_report(root: Path, set_id: str) -> dict[str, object]:
    loaded = json.loads((root / "reports" / "smoke" / f"{set_id}.json").read_text())
    assert isinstance(loaded, dict)
    return loaded


def _outcomes(report: dict[str, object]) -> dict[str, str]:
    cases = report["cases"]
    assert isinstance(cases, list)
    return {case["name"]: case["outcome"] for case in cases}


def _spend(report: dict[str, object]) -> SpendRecord:
    return SpendRecord.model_validate(report["spend"])


def _write_template_dataset(root: Path, count: int) -> None:
    root.mkdir(parents=True, exist_ok=True)
    cases = [{**case, "expected_output": {"reply": "hi Alex"}} for case in _cases(count)]
    (root / "sample.yaml").write_text(
        yaml.safe_dump({"name": "sample", "cases": cases, "evaluators": ["EqualsExpected"]})
    )


async def _run_template(
    tmp_path: Path,
    under_test: Model,
    *extra: str,
    limit: str = "1",
    judge: Model | None = None,
    meter: SpendMeter | None = None,
) -> int:
    args = _build_parser().parse_args(["run", "sample", "--max-usd", limit, *extra])
    return await execute(
        args,
        version=1,
        settings=_settings(),
        registry=_registry(),
        datasets_root=tmp_path / "datasets",
        baselines_root=tmp_path / "baselines",
        reports_root=tmp_path / "reports",
        model=under_test,
        model_id=_MODEL_ID,
        judge_model=judge or under_test,
        judge_model_id=_JUDGE_ID,
        custom_evaluator_types=[JevCheck],
        meter=meter,
    )


def _write_decision_dataset(root: Path, count: int) -> None:
    root.mkdir(parents=True, exist_ok=True)
    cases = [
        {"name": f"c{number}", "inputs": {"prompt": f"note {number}"}} for number in range(count)
    ]
    (root / "sample.yaml").write_text(yaml.safe_dump({"name": "sample", "cases": cases}))


async def _run_decision(tmp_path: Path, model: Model, *extra: str, limit: str = "1") -> int:
    args = _build_parser().parse_args(["run", "sample", "--max-usd", limit, *extra])
    return await execute_decision(
        args,
        version=1,
        loader=DecisionSetLoader(root=_FIXTURES / "decisions"),
        model=model,
        model_id="typesafe/jev-1.13",
        thresholds={"mentions_pain": 0.3},
        datasets_root=tmp_path / "datasets",
        baselines_root=tmp_path / "baselines",
        reports_root=tmp_path / "reports",
    )


async def _run_fast(tmp_path: Path, model: Model, *extra: str, limit: str = "1") -> int:
    args = _build_parser().parse_args(["run", "router_fast", "--max-usd", limit, *extra])
    return await execute_router_fast(
        args,
        version=1,
        loader=DecisionSetLoader(),
        model=model,
        model_id="typesafe/jev-1.13",
        thresholds=_FAST_THRESHOLDS,
        datasets_root=tmp_path / "datasets",
        baselines_root=tmp_path / "baselines",
        reports_root=tmp_path / "reports",
    )


class _PricedJev(ScriptedJev):
    """Scripted Jev whose every request costs $0.02, as the raw response's hook reports it."""

    def __init__(self) -> None:
        super().__init__(iter([0.1] * 100))

    async def decide(
        self, request: DecisionRequest, model_settings: ModelSettings
    ) -> DecisionResponse:
        response = await super().decide(request, model_settings)  # type: ignore[arg-type]
        note_cost(Decimal("0.02"))
        return response


class _PricedFastJev(FastJev):
    async def decide(
        self, request: DecisionRequest, model_settings: ModelSettings
    ) -> DecisionResponse:
        response = await super().decide(request, model_settings)  # type: ignore[arg-type]
        note_cost(Decimal("0.02"))
        return response


_FAST_ANSWERS: dict[str, tuple[float, dict[str, tuple[str, float]]]] = {
    "hi!": (0.02, {"intent": ("chitchat", 0.97), "sport": ("gym", 0.4)}),
    "Rode 45 km": (0.03, {"intent": ("log_session", 0.96), "sport": ("cycling", 0.95)}),
}


# --- AC 1: no --max-usd, no call ---------------------------------------------------------------


@pytest.mark.parametrize(
    "limit",
    [None, "0", "-1", "nan", "inf", "abc"],
    ids=["missing", "zero", "negative", "nan", "inf", "text"],
)
@pytest.mark.parametrize("command", [["run", "sample"], ["smoke", "router"]], ids=["run", "smoke"])
def test_run_and_smoke_without_max_usd_exit_non_zero_before_any_call(
    command: list[str], limit: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_model(*args: object, **kwargs: object) -> None:
        raise AssertionError("no model may be built without a limit")

    monkeypatch.setattr(cli_module, "OpenRouterProvider", no_model)
    monkeypatch.setattr(cli_module, "openrouter_jev_provider", no_model)
    argv = command if limit is None else [*command, f"--max-usd={limit}"]

    with pytest.raises(SystemExit) as exit_info:
        cli_module.main(argv)

    assert exit_info.value.code != 0


# --- AC 2: reaching the limit ------------------------------------------------------------------


def _named(out: str, label: str) -> list[str]:
    """What the output lists under `label`, in order."""
    lines = out.splitlines()
    return [line.removeprefix(f"{label} ") for line in lines if line.startswith(f"{label} ")]


async def test_smoke_stops_at_the_limit_and_reports_finished_cases(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write_set(tmp_path / "smoke", "aaa", _cases(6))
    _write_set(tmp_path / "smoke", "bbb", _cases(2))
    under_test = _Scripted(cost=0.02)

    exit_code = await _smoke(tmp_path, ["--all"], under_test.model, limit="0.03")

    out = capsys.readouterr().out
    assert exit_code == 1
    assert under_test.calls == 2
    # Four cases start together, so which two finish first isn't fixed; the fifth is the set bbb.
    assert (len(_named(out, "PASS")), len(_named(out, "NOT RUN"))) == (2, 5)
    assert "STOPPED: reported cost $0.04 reached --max-usd $0.03" in out
    assert "NOT RUN set bbb" in out
    report = _smoke_report(tmp_path, "aaa")
    finished = [name for name, outcome in _outcomes(report).items() if outcome == "pass"]
    assert finished == _named(out, "PASS")
    assert sorted(_outcomes(report).values()) == ["not_run"] * 4 + ["pass"] * 2
    assert _spend(report).stopped
    assert not (tmp_path / "reports" / "smoke" / "bbb.json").exists()


async def test_run_stops_at_the_limit_writes_its_report_and_promotes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write_template_dataset(tmp_path / "datasets", 6)
    under_test = _Scripted(cost=0.02)

    exit_code = await _run_template(tmp_path, under_test.model, "--promote", limit="0.03")

    captured = capsys.readouterr()
    assert exit_code == 1
    assert under_test.calls == 2
    finished = _named(captured.out, "FINISHED")
    assert (len(finished), len(_named(captured.out, "NOT RUN"))) == (2, 4)
    assert "STOPPED:" in captured.out
    assert not (tmp_path / "baselines").exists()
    report = json.loads((tmp_path / "reports" / "sample.json").read_text())
    assert [case["name"] for case in report["cases"]] == finished
    assert SpendRecord.model_validate(report["spend"]).stopped


@pytest.mark.parametrize("kind", ["decision", "router_fast"])
async def test_a_decision_run_stops_at_the_limit(
    kind: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    if kind == "decision":
        _write_decision_dataset(tmp_path / "datasets", 6)
        exit_code = await _run_decision(tmp_path, _PricedJev(), "--promote", limit="0.01")
        name = "sample"
    else:
        _write_router_cases(tmp_path, [_FAST_HI, _FAST_RIDE])
        exit_code = await _run_fast(
            tmp_path, _PricedFastJev(_FAST_ANSWERS), "--promote", limit="0.01"
        )
        name = "router_fast"

    assert exit_code == 1
    assert "STOPPED:" in capsys.readouterr().out
    assert not (tmp_path / "baselines" / f"{name}.json").exists()
    report = json.loads((tmp_path / "reports" / f"{name}.json").read_text())
    assert SpendRecord.model_validate(report["spend"]).calls == 1


# --- AC 3: the judge ---------------------------------------------------------------------------


async def test_the_judges_cost_counts_towards_the_limit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write_set(tmp_path / "smoke", "safety", _cases(6), evaluators=[_JUDGE])
    under_test = _Scripted(cost=0.001)
    judge = _Scripted(cost=0.05, model_name=_JUDGE_ID)

    exit_code = await _smoke(
        tmp_path, ["safety"], under_test.model, judge=judge.model, limit="0.04"
    )

    assert exit_code == 1
    assert judge.calls < 6
    assert "STOPPED:" in capsys.readouterr().out
    spend = _spend(_smoke_report(tmp_path, "safety"))
    assert spend.models[_JUDGE_ID].cost == Decimal("0.05") * judge.calls


def test_the_judge_is_still_the_settings_judge_model(monkeypatch: pytest.MonkeyPatch) -> None:
    judges: list[Model] = []

    async def fake_execute(*args: object, judge_model: Model, **kwargs: object) -> int:
        judges.append(judge_model)
        return 0

    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost:5432/db")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("EVAL_JUDGE_MODEL", _JUDGE_ID)
    monkeypatch.setattr(cli_module, "_default_registry", _registry)
    monkeypatch.setattr(cli_module, "execute", fake_execute)
    argv = ["run", "sample", "--version", "1", "--model", _MODEL_ID, "--max-usd", "0.01"]

    assert cli_module.main(argv) == 0
    assert [judge.model_name for judge in judges] == [_JUDGE_ID]


# --- AC 4: the first 402 -----------------------------------------------------------------------


@pytest.mark.parametrize("refused", ["model under test", "judge", "jev"])
async def test_the_first_402_stops_the_run(
    refused: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    if refused == "jev":
        _write_decision_dataset(tmp_path / "datasets", 6)
        jev = ScriptedJev(iter([]), error=_payment_required())
        exit_code = await _run_decision(tmp_path, jev)
        spend = SpendRecord.model_validate(
            json.loads((tmp_path / "reports" / "sample.json").read_text())["spend"]
        )
        assert spend.calls == 1
    else:
        _write_set(tmp_path / "smoke", "safety", _cases(6), evaluators=[_JUDGE])
        _write_set(tmp_path / "smoke", "zzz", _cases(1))
        broken = _Scripted(error=_payment_required())
        fine = _Scripted()
        under_test, judge = (broken, fine) if refused == "model under test" else (fine, broken)
        exit_code = await _smoke(tmp_path, ["--all"], under_test.model, judge=judge.model)
        assert broken.calls == 1

    out = capsys.readouterr().out
    assert exit_code == 1
    assert "STOPPED: a 402" in out


# --- AC 5: a cost that is not there ------------------------------------------------------------


async def test_a_response_without_a_cost_is_unpriced_never_zero(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write_set(tmp_path / "smoke", "sample", _cases(2))

    exit_code = await _smoke(tmp_path, ["sample"], _Scripted(cost=None).model)

    out = capsys.readouterr().out
    assert exit_code == 0
    assert f"{_MODEL_ID}: 2 calls, unpriced" in out
    assert "$0 " not in out
    assert "spend: unpriced over 2 calls" in out
    spend = _spend(_smoke_report(tmp_path, "sample"))
    assert (spend.cost, spend.calls, spend.unpriced) == (None, 2, 2)
    assert spend.models[_MODEL_ID].cost is None


@pytest.mark.parametrize(
    ("usage", "cost"),
    [({"cost": 0.000021}, Decimal("0.000021")), ({}, None)],
    ids=["priced", "no-cost"],
)
async def test_jev_cost_is_read_from_the_raw_response(
    usage: dict[str, float], cost: Decimal | None
) -> None:
    body = json.loads((_FIXTURES / "decisions" / "openrouter_systemone_response.json").read_text())
    body["usage"].pop("cost", None)
    body["usage"].update(usage)

    def answer(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json=body)

    provider = TypeSafeProvider(
        base_url=OPENROUTER_SYSTEM_ONE_BASE_URL,
        api_key="test-key",
        http_client=jev_http_client(transport=httpx2.MockTransport(answer)),
    )
    meter = SpendMeter(Decimal(1))
    model = MeteredModel(TypeSafeModel("typesafe/jev-1.13", provider=provider), meter)
    decision_set = DecisionSetLoader(root=_FIXTURES / "decisions").load("sample", 1)

    await Agent(model, output_type=decision_set.output_type).run("My shoulder twinged.")

    record = meter.record()
    assert (record.cost, record.calls, record.unpriced) == (cost, 1, 0 if cost else 1)


async def test_a_failed_or_timed_out_call_is_unpriced() -> None:
    meter = SpendMeter(Decimal(1))

    async def hang(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        await asyncio.sleep(5)
        raise AssertionError("never answers")

    with pytest.raises(RuntimeError):
        await Agent(MeteredModel(_Scripted(error=RuntimeError("down")).model, meter)).run("hi")
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(
            Agent(MeteredModel(FunctionModel(hang, model_name="slow"), meter)).run("hi"), 0.05
        )

    record = meter.record()
    assert (record.cost, record.calls, record.unpriced, record.stopped) == (None, 2, 2, None)


# --- AC 6: at most 4 cases at once -------------------------------------------------------------


class _Peak:
    def __init__(self) -> None:
        self.running = 0
        self.peak = 0

    async def hold(self) -> None:
        self.running += 1
        self.peak = max(self.peak, self.running)
        await asyncio.sleep(0.02)
        self.running -= 1


@pytest.mark.parametrize("kind", ["template", "decision", "router_fast"])
async def test_run_never_exceeds_four_concurrent_cases(kind: str, tmp_path: Path) -> None:
    peak = _Peak()

    async def reply(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        await peak.hold()
        return ModelResponse(parts=[TextPart('{"reply": "hi Alex"}')])

    class SlowJev(ScriptedJev):
        async def decide(
            self, request: DecisionRequest, model_settings: ModelSettings
        ) -> DecisionResponse:
            await peak.hold()
            return await super().decide(request, model_settings)  # type: ignore[arg-type]

    class SlowFastJev(FastJev):
        async def decide(
            self, request: DecisionRequest, model_settings: ModelSettings
        ) -> DecisionResponse:
            await peak.hold()
            return await super().decide(request, model_settings)  # type: ignore[arg-type]

    if kind == "template":
        _write_template_dataset(tmp_path / "datasets", 9)
        await _run_template(tmp_path, FunctionModel(reply))
    elif kind == "decision":
        _write_decision_dataset(tmp_path / "datasets", 9)
        await _run_decision(tmp_path, SlowJev(iter([0.1] * 9)))
    else:
        _write_router_cases(tmp_path, [_FAST_HI, _FAST_RIDE])
        await _run_fast(tmp_path, SlowFastJev(_FAST_ANSWERS), "--repeat", "5")

    assert peak.peak == 4


# --- planned calls, the last recorded cost and the report --------------------------------------


def test_planned_calls_count_repeats_judges_and_jev_checks() -> None:
    data = {
        "evaluators": [_JUDGE, "EqualsExpected"],
        "cases": [
            {"name": "a", "evaluators": [{"JevCheck": {"rubric": "x"}}, _JUDGE]},
            {"name": "b"},
        ],
    }

    assert planned_calls(data, repeat=3) == PlannedCalls(calls=3 * (2 + 3 + 1), judge=9)
    assert planned_calls(data, graded=False) == PlannedCalls(calls=2)
    live = {"cases": [{"name": "a", "inputs": {"deps": {"live": True}}}, {"name": "b"}]}
    assert planned_calls(live) == PlannedCalls(calls=1, live=1)
    assert planned_calls({"cases": [{}]}, tool_loop=True).line().startswith("at least 1 calls")
    assert planned_calls(live).line() == "1 calls (0 judge) and up to 1 embedding call(s)"


async def test_the_plan_line_shows_the_last_recorded_cost_or_unknown(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write_set(tmp_path / "smoke", "sample", _cases(2))

    await _smoke(tmp_path, ["sample"], _Scripted(cost=0.02).model)
    first = capsys.readouterr().out
    await _smoke(tmp_path, ["sample"], _Scripted(cost=None).model)
    second = capsys.readouterr().out
    await _smoke(tmp_path, ["sample"], _Scripted().model)
    third = capsys.readouterr().out

    plan = "sample: planned: 2 calls (0 judge), limit $1, last recorded cost: "
    assert plan + "unknown\n" in first
    assert first.index("planned:") < first.index("PASS c1")
    assert plan + "$0.04\n" in second
    assert plan + "unpriced\n" in third


@pytest.mark.parametrize(
    ("body", "shown"),
    [
        (None, "unknown"),
        ("not json", "unknown"),
        ('{"cases": []}', "unknown"),
        (
            '{"spend": {"max_usd": "1", "cost": "0.5", "calls": 3, "unpriced": 1,'
            ' "stopped": "limit", "models": {}}}',
            "$0.5 + 1 unpriced call(s) (stopped early)",
        ),
    ],
    ids=["no-file", "broken", "old-report", "stopped-and-part-priced"],
)
def test_the_last_recorded_cost_is_read_from_the_report(
    body: str | None, shown: str, tmp_path: Path
) -> None:
    path = tmp_path / "sample.json"
    if body is not None:
        path.write_text(body)

    assert last_recorded(path) == shown


async def test_the_report_records_calls_and_cost_per_model(tmp_path: Path) -> None:
    _write_template_dataset(tmp_path / "datasets", 2)
    dataset = yaml.safe_load((tmp_path / "datasets" / "sample.yaml").read_text())
    dataset["evaluators"].append(_JUDGE)
    (tmp_path / "datasets" / "sample.yaml").write_text(yaml.safe_dump(dataset))
    judge = _Scripted(cost=0.1, model_name=_JUDGE_ID)

    exit_code = await _run_template(tmp_path, _Scripted(cost=0.2).model, judge=judge.model)

    assert exit_code == 0
    report = json.loads((tmp_path / "reports" / "sample.json").read_text())
    spend = SpendRecord.model_validate(report["spend"])
    assert (spend.cost, spend.calls, spend.stopped) == (Decimal("0.6"), 4, None)
    assert {name: (model.calls, model.cost) for name, model in spend.models.items()} == {
        _MODEL_ID: (2, Decimal("0.4")),
        _JUDGE_ID: (2, Decimal("0.2")),
    }


# --- callers of the required flag --------------------------------------------------------------


def test_the_evals_workflow_and_make_target_pass_max_usd() -> None:
    workflow = yaml.safe_load((_ROOT / ".github/workflows/evals.yml").read_text())
    # YAML 1.1 reads the `on` key as `True`.
    assert workflow[True]["workflow_dispatch"]["inputs"]["max_usd"]["required"] is True
    [step] = [
        step for step in workflow["jobs"]["evals"]["steps"] if step.get("name") == "Run the eval"
    ]
    assert step["env"]["INPUT_MAX_USD"] == "${{ inputs.max_usd }}"
    assert '--max-usd "$INPUT_MAX_USD"' in step["run"]
    assert "--max-usd $(max_usd)" in (_ROOT / "Makefile").read_text()


def test_a_sets_spend_leaves_out_what_earlier_sets_spent() -> None:
    meter = SpendMeter(Decimal(1))
    meter.start("earlier/model")
    meter.finish("earlier/model", Decimal("0.2"))
    before = meter.record()
    meter.start("later/model")
    meter.finish("later/model", None)

    own = meter.record().since(before)

    assert (list(own.models), own.calls, own.unpriced, own.cost) == (["later/model"], 1, 1, None)


async def test_a_jev_error_page_is_left_unpriced_not_raised() -> None:
    transport = httpx2.MockTransport(lambda _: httpx2.Response(502, text="bad gateway"))

    async with jev_http_client(transport=transport) as client:
        response = await client.post("https://jev.invalid/v1/systemone")

    assert response.status_code == 502


# --- the embedding calls of `exercise_shortlist`'s live cases ----------------------------------


class _AppNames:
    """The app's shortlist as the live cases see it: it embeds the name, and falls back to the
    trigram list when that fails for any reason, so a cut-off case could still look passed."""

    def __init__(self, http: httpx2.AsyncClient) -> None:
        self._http = http

    async def shortlist(
        self, user_id: UUID, *, name: str, **_: object
    ) -> Sequence[ExerciseCandidate]:
        with contextlib.suppress(Exception):
            await self._http.post("https://embeddings.invalid/v1", json={"input": [name]})
        return [ExerciseCandidate(id=uuid4(), name="Dumbbell Lateral Raise")]


async def _run_live_cases(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    reply: Callable[[httpx2.Request], httpx2.Response],
    *,
    max_usd: str = "1",
) -> tuple[int, int, SpendRecord, list[str]]:
    """`smoke exercise_shortlist` on two live cases. Returns the exit code, the embedding
    requests sent, and the report's spend and outcomes."""
    sent: list[httpx2.Request] = []

    def upstream(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        return reply(request)

    async def admin(*_: object) -> UUID:
        return uuid4()

    monkeypatch.setattr(evals_main, "_acting_admin", admin)
    monkeypatch.setattr(
        evals_main, "build_exercise_names", lambda *_, http_client, **__: _AppNames(http_client)
    )
    settings = _settings()
    meter = SpendMeter(Decimal(max_usd))
    versions = {EXERCISE_SHORTLIST_ID: 1}
    registry = PromptRegistry(root=_ROOT)
    runners, _ = cli_module._own_runners(
        settings,
        registry,
        versions,
        lambda given: evals_main.live_shortlister(
            settings, given, factory=AsyncSession, transport=httpx2.MockTransport(upstream)
        ),
        meter=meter,
    )
    _live_set(tmp_path / "smoke", _live("one"), _live("two"))
    args = _build_parser().parse_args(["smoke", EXERCISE_SHORTLIST_ID, "--max-usd", max_usd])
    exit_code = await execute_smoke(
        args,
        registry=registry,
        versions=versions,
        smoke_root=tmp_path / "smoke",
        model_for=lambda _: (ShortlistJev({}), "typesafe/jev-1.13"),
        judge=lambda: pytest.fail("no judge"),
        decision_runners=runners,
        reports_root=tmp_path / "reports",
        meter=meter,
    )
    report = json.loads((tmp_path / "reports/smoke/exercise_shortlist.json").read_text())
    outcomes = [case["outcome"] for case in report["cases"]]
    return exit_code, len(sent), SpendRecord.model_validate(report["spend"]), outcomes


async def test_no_embedding_call_starts_after_the_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    exit_code, sent, spend, outcomes = await _run_live_cases(
        tmp_path,
        monkeypatch,
        lambda _: httpx2.Response(200, json={"usage": {"cost": 0.02}}),
        max_usd="0.01",
    )

    # The call that reached the limit finished, so its case counts.
    assert (exit_code, sent, outcomes) == (1, 1, ["pass", "not_run"])
    assert spend.cost == Decimal("0.02")


async def test_a_402_on_an_embedding_call_stops_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    exit_code, sent, spend, outcomes = await _run_live_cases(
        tmp_path, monkeypatch, lambda _: httpx2.Response(402)
    )

    assert (exit_code, sent, outcomes) == (1, 1, ["not_run", "not_run"])
    assert spend.stopped is not None
    assert "402" in spend.stopped


def _no_answer(request: httpx2.Request) -> httpx2.Response:
    raise httpx2.ConnectError("down", request=request)


@pytest.mark.parametrize(
    "reply",
    [lambda _: httpx2.Response(200, json={"usage": {}}), _no_answer],
    ids=["no-cost", "no-answer"],
)
async def test_an_embedding_call_with_no_cost_is_counted_as_unpriced(
    reply: Callable[[httpx2.Request], httpx2.Response],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exit_code, sent, spend, outcomes = await _run_live_cases(tmp_path, monkeypatch, reply)

    assert (exit_code, sent, outcomes) == (0, 2, ["pass", "pass"])
    assert (spend.calls, spend.unpriced, spend.cost) == (2, 2, None)
    assert list(spend.models) == [_settings().embedding_model]


async def test_a_metered_embedding_call_still_uses_the_environments_proxy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[bytes] = []

    async def proxy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        asked.append(await reader.readline())
        writer.close()

    async with await asyncio.start_server(proxy, "127.0.0.1", 0) as server:
        address = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        for name in ("HTTPS_PROXY", "https_proxy"):
            monkeypatch.setenv(name, address)
        for name in ("NO_PROXY", "no_proxy", "ALL_PROXY", "all_proxy"):
            monkeypatch.delenv(name, raising=False)
        meter = SpendMeter(Decimal(1))
        async with MeteredClient("embed/model", meter, timeout=5) as client:
            with pytest.raises(httpx2.HTTPError):
                await client.post("https://embeddings.invalid/v1")

    assert asked == [b"CONNECT embeddings.invalid:443 HTTP/1.1\r\n"]
    assert meter.record().unpriced == 1


# --- how a stopped run words its cases ---------------------------------------------------------


async def test_a_failed_code_check_still_fails_when_the_stop_refused_the_judge(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    wrong = _case("c1", "something else")
    _write_set(tmp_path / "smoke", "safety", [wrong], evaluators=["EqualsExpected", _JUDGE])

    exit_code = await _smoke(tmp_path, ["safety"], _Scripted(cost=0.02).model, limit="0.01")

    assert exit_code == 1
    assert "FAIL c1" in capsys.readouterr().out
    assert _outcomes(_smoke_report(tmp_path, "safety")) == {"c1": "fail"}


async def test_a_case_whose_jev_check_was_refused_is_not_finished(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    check = {"JevCheck": {"decision_set": "sample", "rubric": "mentions_pain", "threshold": 0.5}}
    _write_template_dataset(tmp_path / "datasets", 1)
    path = tmp_path / "datasets" / "sample.yaml"
    dataset = yaml.safe_load(path.read_text())
    path.write_text(yaml.safe_dump({**dataset, "evaluators": ["EqualsExpected", check]}))
    meter = SpendMeter(Decimal("0.01"))
    configure_jev_check(
        MeteredModel(_PricedJev(), meter), loader=DecisionSetLoader(root=_FIXTURES / "decisions")
    )

    exit_code = await _run_template(tmp_path, _Scripted(cost=0.02).model, meter=meter)

    out = capsys.readouterr().out
    assert exit_code == 1
    assert (_named(out, "FINISHED"), _named(out, "NOT RUN")) == ([], ["c1"])


async def test_the_case_that_met_the_402_is_not_run_rather_than_failed(tmp_path: Path) -> None:
    _write_set(tmp_path / "smoke", "sample", _cases(6))

    await _smoke(tmp_path, ["sample"], _Scripted(error=_payment_required()).model)

    assert set(_outcomes(_smoke_report(tmp_path, "sample")).values()) == {"not_run"}


async def test_the_last_line_of_a_stopped_smoke_run_counts_what_was_not_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write_set(tmp_path / "smoke", "aaa", _cases(6))
    _write_set(tmp_path / "smoke", "bbb", _cases(2))

    await _smoke(tmp_path, ["--all"], _Scripted(cost=0.02).model, limit="0.03")

    last = capsys.readouterr().out.splitlines()[-1]
    assert last == "1 of 2 smoke set(s), 0 failing case(s), 6 case(s) not run"
