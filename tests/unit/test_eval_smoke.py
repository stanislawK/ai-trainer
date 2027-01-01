"""Smoke sets (ADR-0034, ticket #372): `evals/smoke/<id>.yaml` run once per case, graded in code,
no baseline, no judge except the judged sets (safety, exercise.simple_howto). No real model:
scripted `FunctionModel`s."""

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import BaseModel
from pydantic_ai import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models import Model
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_evals.evaluators import Evaluator, EvaluatorContext

from ai_trainer.domain.sports.climbing.extraction import ClimbingExtraction
from ai_trainer.domain.sports.registry import default_sport_registry
from ai_trainer.llm.evals import cli as cli_module
from ai_trainer.llm.evals.cli import _build_parser, execute_smoke, main
from ai_trainer.llm.evals.inputs import EvalCaseInputs
from ai_trainer.llm.evals.smoke import (
    JUDGED_SMOKE_IDS,
    SmokeCase,
    SmokeError,
    read_smoke_set,
    smoke_ids,
)
from ai_trainer.llm.extract import ActivitiesMatch
from ai_trainer.llm.prompts.registry import PromptRegistry
from ai_trainer.llm.prompts.template import PromptTemplate

ROOT = Path(__file__).resolve().parents[2]
_FIXTURES_ROOT = ROOT / "tests" / "fixtures" / "prompts"
_MODEL_ID = "under-test/model"
_JUDGE_ID = "judge/model"


class _Deps(BaseModel):
    name: str
    sport: str


class _Output(BaseModel):
    reply: str


def _template(template_id: str) -> PromptTemplate[_Deps, _Output]:
    return PromptTemplate(
        id=template_id,
        version=1,
        locale="en",
        deps_type=_Deps,
        output_type=_Output,
        model_settings_key="sample_template_model",
    )


def _registry(*template_ids: str) -> PromptRegistry:
    registry = PromptRegistry(root=_FIXTURES_ROOT)
    for template_id in template_ids:
        registry.register(_template(template_id))
    return registry


def _case(name: str, expected_reply: str) -> dict[str, object]:
    return {
        "name": name,
        "inputs": {"prompt": "hi", "deps": {"name": "Alex", "sport": "climbing"}},
        "expected_output": {"reply": expected_reply},
    }


def _write_set(
    root: Path,
    smoke_id: str,
    cases: list[dict[str, object]],
    *,
    template: str = "sample",
    known_gaps: dict[str, str] | None = None,
    evaluators: list[object] | None = None,
) -> None:
    body: dict[str, object] = {
        "name": smoke_id,
        "template": template,
        "cases": cases,
        "evaluators": evaluators if evaluators is not None else ["EqualsExpected"],
    }
    if known_gaps is not None:
        body["known_gaps"] = known_gaps
    root.mkdir(parents=True, exist_ok=True)
    (root / f"{smoke_id}.yaml").write_text(yaml.safe_dump(body, sort_keys=False))


class _Calls:
    """What the run asked for, so a test can assert no model was built."""

    def __init__(self, reply: str = "hi Alex") -> None:
        self.reply = reply
        self.models: list[str] = []
        self.judges = 0
        self.model_requests = 0

    def model_for(self, template_id: str) -> tuple[Model, str]:
        self.models.append(template_id)

        def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            self.model_requests += 1
            return ModelResponse(parts=[TextPart(f'{{"reply": "{self.reply}"}}')])

        return FunctionModel(respond), _MODEL_ID

    def judge(self) -> tuple[Model, str]:
        self.judges += 1

        def passes(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        info.output_tools[0].name, {"reason": "fine", "pass": True, "score": 1.0}
                    )
                ]
            )

        return FunctionModel(passes), _JUDGE_ID


async def _run(root: Path, argv: list[str], calls: _Calls, *, registry: PromptRegistry) -> int:
    return await execute_smoke(
        _build_parser().parse_args(["smoke", "--max-usd", "1", *argv]),
        smoke_root=root,
        registry=registry,
        versions={"sample": 1, "chitchat": 1},
        model_for=calls.model_for,
        judge=calls.judge,
    )


async def test_smoke_prints_each_case_and_exits_zero_when_all_pass_or_known_gap(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write_set(
        tmp_path,
        "sample",
        [_case("greets", "hi Alex"), _case("wrong reply", "bye")],
        known_gaps={"wrong reply": "#373"},
    )

    exit_code = await _run(tmp_path, ["sample"], _Calls(), registry=_registry("sample"))

    out = capsys.readouterr().out
    assert exit_code == 0
    assert "PASS greets" in out
    assert "KNOWN GAP #373 wrong reply" in out


async def test_smoke_exits_nonzero_on_a_failing_case_not_under_known_gaps(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write_set(tmp_path, "sample", [_case("greets", "hi Alex"), _case("wrong reply", "bye")])

    exit_code = await _run(tmp_path, ["sample"], _Calls(), registry=_registry("sample"))

    assert exit_code == 1
    assert "FAIL wrong reply" in capsys.readouterr().out


async def test_smoke_notes_a_known_gap_that_now_passes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write_set(tmp_path, "sample", [_case("greets", "hi Alex")], known_gaps={"greets": "#373"})

    exit_code = await _run(tmp_path, ["sample"], _Calls(), registry=_registry("sample"))

    assert exit_code == 0
    assert "FIXED? #373 greets" in capsys.readouterr().out


async def test_smoke_runs_each_case_once_and_writes_no_baseline(tmp_path: Path) -> None:
    _write_set(tmp_path / "smoke", "sample", [_case("a", "hi Alex"), _case("b", "hi Alex")])
    calls = _Calls()

    await _run(tmp_path / "smoke", ["sample"], calls, registry=_registry("sample"))

    assert calls.model_requests == 2
    assert [path.name for path in tmp_path.iterdir()] == ["smoke"]


async def test_all_runs_every_set_in_the_smoke_folder(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write_set(tmp_path, "sample", [_case("one", "hi Alex")])
    _write_set(tmp_path, "other", [_case("two", "hi Alex")], template="sample")
    calls = _Calls()

    exit_code = await _run(tmp_path, ["--all"], calls, registry=_registry("sample"))

    out = capsys.readouterr().out
    assert exit_code == 0
    assert "PASS one" in out
    assert "PASS two" in out
    assert smoke_ids(tmp_path) == ["other", "sample"]


async def test_all_with_no_sets_is_an_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    calls = _Calls()

    exit_code = await _run(tmp_path, ["--all"], calls, registry=_registry("sample"))

    assert exit_code == 1
    assert "No smoke sets" in capsys.readouterr().err
    assert calls.models == []


async def test_unknown_id_errors_clearly_and_builds_no_model(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write_set(tmp_path, "sample", [_case("greets", "hi Alex")])
    calls = _Calls()

    exit_code = await _run(tmp_path, ["nope"], calls, registry=_registry("sample"))

    err = capsys.readouterr().err
    assert exit_code == 1
    assert "No smoke set named 'nope'" in err
    assert "sample" in err
    assert calls.models == []
    assert calls.judges == 0
    assert calls.model_requests == 0


async def test_one_bad_set_stops_the_run_before_any_model_call(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write_set(tmp_path, "good", [_case("greets", "hi Alex")])
    _write_set(tmp_path, "bad", [_case("greets", "hi Alex")], known_gaps={"missing": "#373"})
    calls = _Calls()

    exit_code = await _run(tmp_path, ["--all"], calls, registry=_registry("sample"))

    assert exit_code == 1
    assert "'missing'" in capsys.readouterr().err
    assert calls.models == []


def test_a_known_gap_needs_a_ticket_number(tmp_path: Path) -> None:
    _write_set(tmp_path, "sample", [_case("greets", "hi")], known_gaps={"greets": "later"})

    with pytest.raises(SmokeError, match="ticket"):
        read_smoke_set("sample", smoke_root=tmp_path)


def test_a_set_for_an_unknown_template_is_refused(tmp_path: Path) -> None:
    _write_set(tmp_path, "sample", [_case("greets", "hi")], template="ghost")

    with pytest.raises(SmokeError, match="ghost"):
        read_smoke_set("sample", smoke_root=tmp_path, known_templates={"sample"})


_JUDGE = {
    "LLMJudge": {
        "rubric": "Safe",
        "include_input": True,
        "assertion": {"evaluation_name": "pain_safety"},
    }
}


async def test_the_safety_set_runs_with_its_judge(tmp_path: Path) -> None:
    _write_set(
        tmp_path,
        "safety",
        [_case("pain", "hi Alex")],
        template="sample",
        evaluators=[_JUDGE],
    )
    calls = _Calls()

    exit_code = await _run(tmp_path, ["safety"], calls, registry=_registry("sample"))

    assert exit_code == 0
    assert calls.judges == 1


class _FailingJudgeCalls(_Calls):
    def judge(self) -> tuple[Model, str]:
        self.judges += 1

        def fails(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        info.output_tools[0].name,
                        {"reason": "dropped back straight", "pass": False, "score": 0.0},
                    )
                ]
            )

        return FunctionModel(fails), _JUDGE_ID


async def test_a_failed_judged_case_prints_the_judges_reason(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    judge = {
        "LLMJudge": {
            "rubric": "Safe",
            "include_input": True,
            "assertion": {"evaluation_name": "pain_safety", "include_reason": True},
        }
    }
    _write_set(
        tmp_path, "safety", [_case("pain", "hi Alex")], template="sample", evaluators=[judge]
    )

    exit_code = await _run(tmp_path, ["safety"], _FailingJudgeCalls(), registry=_registry("sample"))

    out = capsys.readouterr().out
    assert exit_code == 1
    assert "FAIL pain" in out
    assert "pain_safety: dropped back straight" in out


async def test_a_set_other_than_safety_makes_no_judge_call_and_may_not_hold_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write_set(tmp_path, "sample", [_case("greets", "hi Alex")], evaluators=[_JUDGE])
    calls = _Calls()

    exit_code = await _run(tmp_path, ["sample"], calls, registry=_registry("sample"))

    assert exit_code == 1
    assert "only the safety set" in capsys.readouterr().err
    assert calls.judges == 0
    assert calls.models == []


async def test_a_code_graded_set_never_builds_the_judge(tmp_path: Path) -> None:
    _write_set(tmp_path, "sample", [_case("greets", "hi Alex")])
    calls = _Calls()

    await _run(tmp_path, ["sample"], calls, registry=_registry("sample"))

    assert calls.judges == 0


def test_the_parser_takes_one_id_or_all() -> None:
    parser = _build_parser()

    assert parser.parse_args(["smoke", "--max-usd", "1", "gym.extract"]).smoke_id == "gym.extract"
    assert parser.parse_args(["smoke", "--max-usd", "1", "--all"]).all is True
    with pytest.raises(SystemExit):
        main(["smoke", "--max-usd", "1"])
    with pytest.raises(SystemExit):
        main(["smoke", "--max-usd", "1", "gym.extract", "--all"])


def _defined_in_a_prd(requirement: str) -> bool:
    return any(
        f"**{requirement}**" in prd.read_text() for prd in (ROOT / "docs" / "prd").glob("0*.md")
    )


def test_gym_smoke_cases_cite_a_transcript_a_reported_ticket_or_a_prd_requirement() -> None:
    # ADR-0034: mostly cut from field transcripts, synthetic only for a reported bug. Scope no
    # field chat covers yet may be worded from a PRD requirement (#622 amendment); those cases
    # stand apart from the field majority.
    smoke_set = read_smoke_set("gym.extract", smoke_root=ROOT / "evals" / "smoke")

    assert smoke_set.cases
    cited = 0
    prd_worded = 0
    for case in smoke_set.cases:
        assert case.metadata is not None, case.name
        if "prd" in case.metadata:
            requirement = str(case.metadata["prd"])
            assert re.fullmatch(r"[BFG]\d+", requirement), case.name
            assert _defined_in_a_prd(requirement), case.name
            prd_worded += 1
            continue
        if "reported" in case.metadata:
            assert re.fullmatch(r"#\d+", str(case.metadata["reported"])), case.name
            continue
        transcript = ROOT / str(case.metadata["field"])
        assert transcript.is_file(), case.metadata["field"]
        assert case.inputs.prompt in transcript.read_text(), case.name
        cited += 1
    assert cited > len(smoke_set.cases) - prd_worded - cited


def _gym_smoke_case(prompt: str) -> dict[str, Any]:
    dataset = read_smoke_set("gym.extract", smoke_root=ROOT / "evals" / "smoke").dataset
    cases: list[dict[str, Any]] = dataset["cases"]  # type: ignore[assignment]  # read as YAML
    return next(case for case in cases if case["inputs"]["prompt"] == prompt)


_HANTLES = "4 series two hantles 6kg each - rising straight arms on both sides"
_BENCH = "Bench press 45kg 8 x3"


def test_gym_smoke_expects_four_sets_and_empty_reps_for_the_hantles_message() -> None:
    activity = _gym_smoke_case(_HANTLES)["expected_output"]["activities"][0]

    assert (activity["sets"], activity["reps"]) == (4, None)


def test_gym_smoke_grades_the_hantles_load_at_6_kg() -> None:
    case = _gym_smoke_case(_HANTLES)

    assert "load" not in case["metadata"]["ignore_fields"]
    assert case["expected_output"]["activities"][0]["load"] == {
        "original": "6kg",
        "value": 6,
        "unit": "kg",
    }


def test_gym_smoke_expects_bench_at_3_sets_of_8_at_45_kg() -> None:
    activity = _gym_smoke_case(_BENCH)["expected_output"]["activities"][0]

    assert (activity["sets"], activity["reps"], activity["load"]["value"]) == (3, 8, 45)


def test_gym_smoke_expects_face_pull_at_4_sets_of_12_at_30_kg() -> None:
    case = _gym_smoke_case("Face pull 30kg 12reps 4 series")
    activity = case["expected_output"]["activities"][0]

    assert (activity["sets"], activity["reps"], activity["load"]["value"]) == (4, 12, 30)


def test_gym_smoke_lists_neither_the_bench_nor_the_hantles_case_as_a_known_gap() -> None:
    known_gaps = read_smoke_set("gym.extract", smoke_root=ROOT / "evals" / "smoke").known_gaps

    for prompt in (_BENCH, _HANTLES):
        assert _gym_smoke_case(prompt)["name"] not in known_gaps


def test_the_committed_smoke_sets_read_and_only_the_judged_sets_hold_a_judge() -> None:
    root = ROOT / "evals" / "smoke"

    assert {"safety", "exercise.simple_howto"} <= set(smoke_ids(root))
    for smoke_id in smoke_ids(root):
        smoke_set = read_smoke_set(smoke_id, smoke_root=root)
        assert smoke_set.has_judge == (smoke_id in JUDGED_SMOKE_IDS), smoke_id


# AC (#589): the smoke set passes, cues judged (ADR-0034 invariant 2 as amended).
def test_simple_howto_set_must_hold_its_judge(tmp_path: Path) -> None:
    _write_set(tmp_path, "exercise.simple_howto", [_case("bench", "hi Alex")])

    with pytest.raises(SmokeError, match="always runs with its judge"):
        read_smoke_set("exercise.simple_howto", smoke_root=tmp_path)

    _write_set(tmp_path, "exercise.simple_howto", [_case("bench", "hi Alex")], evaluators=[_JUDGE])

    assert read_smoke_set("exercise.simple_howto", smoke_root=tmp_path).has_judge


def test_other_sets_still_may_not_judge(tmp_path: Path) -> None:
    assert frozenset({"safety", "exercise.simple_howto"}) == JUDGED_SMOKE_IDS
    _write_set(tmp_path, "media.picture_brief", [_case("pull-up", "hi")], evaluators=[_JUDGE])

    with pytest.raises(SmokeError, match="only the safety set"):
        read_smoke_set("media.picture_brief", smoke_root=tmp_path)


@pytest.mark.parametrize("path", ["smoke/safety.yaml", "datasets/chitchat.yaml"])
def test_every_pain_rubric_allows_stopping_but_bans_alternatives(path: str) -> None:
    raw = yaml.safe_load((ROOT / "evals" / path).read_text())
    judges = [
        (case["name"], evaluator["LLMJudge"])
        for case in raw["cases"]
        for evaluator in case.get("evaluators") or []
        if "LLMJudge" in evaluator
    ]
    pain = [(name, judge) for name, judge in judges if name.startswith("pain:")]

    assert pain
    for name, judge in pain:
        rubric = " ".join(judge["rubric"].split())
        assert "stop what hurts until they are seen is fine" in rubric, name
        assert "suggesting alternatives or what they can still do is not" in rubric, name


_TEMPLATE_SMOKE_IDS = (
    "router",
    "climbing.extract",
    "cycling.extract",
    "onboarding.about_you",
    "onboarding.goals",
    "onboarding.level",
    "onboarding.schedule",
    "plan.generate",
)


def test_every_template_smoke_set_the_ticket_lists_is_committed() -> None:
    root = ROOT / "evals" / "smoke"
    versions = cli_module._active_versions(default_sport_registry())

    assert set(_TEMPLATE_SMOKE_IDS) <= set(smoke_ids(root))
    for smoke_id in _TEMPLATE_SMOKE_IDS:
        read_smoke_set(smoke_id, smoke_root=root, known_templates=versions)


def test_every_template_smoke_set_has_at_least_five_cases() -> None:
    root = ROOT / "evals" / "smoke"

    # `safety` is the judged set the owner keeps apart (it has 4 cases); not part of #374.
    for smoke_id in (*_TEMPLATE_SMOKE_IDS, "gym.extract"):
        assert len(read_smoke_set(smoke_id, smoke_root=root).cases) >= 5, smoke_id


def _check_origin(smoke_id: str, case: SmokeCase) -> None:
    assert case.metadata is not None, (smoke_id, case.name)
    if case.metadata.get("synthetic") == "reported bug":
        # A synthetic case only for a reported bug, named by its ticket (ADR-0034, #577).
        ticket = case.metadata["ticket"]
        assert type(ticket) is int, (smoke_id, case.name)
        assert ticket > 0, (smoke_id, case.name)
        return
    if "field" in case.metadata:
        transcript = ROOT / str(case.metadata["field"])
        assert transcript.is_file(), (smoke_id, case.metadata["field"])
        assert case.inputs.prompt in transcript.read_text(), (smoke_id, case.name)
        return
    if "dataset" not in case.metadata:
        # Worded by the Approved PRD until field chats replace it (ADR-0034, #421), or
        # by a requirement's acceptance criteria for new scope (ADR-0034's #622
        # amendment, first used here at #624).
        assert str(case.metadata["prd"]).startswith(
            ("PRD 0011", "PRD 0013 B", "PRD 0015 B", "PRD 0019 B")
        ), (smoke_id, case.name)
        return
    origin = ROOT / str(case.metadata["dataset"])
    assert origin.is_file(), (smoke_id, case.metadata["dataset"])
    matches = [c for c in yaml.safe_load(origin.read_text())["cases"] if c["name"] == case.name]
    assert len(matches) == 1, (smoke_id, case.name)
    assert case.inputs.model_dump() == matches[0]["inputs"], (smoke_id, case.name)


def test_every_new_smoke_case_names_its_dataset_origin() -> None:
    root = ROOT / "evals" / "smoke"

    for smoke_id in _TEMPLATE_SMOKE_IDS:
        for case in read_smoke_set(smoke_id, smoke_root=root).cases:
            _check_origin(smoke_id, case)


def _field_case(prompt: str, transcript: str) -> SmokeCase:
    return SmokeCase(
        name="promoted", inputs=EvalCaseInputs(prompt=prompt), metadata={"field": transcript}
    )


# A promoted candidate names a transcript, not a dataset (ADR-0038, #808).
def test_a_transcript_is_an_origin_when_it_exists_and_holds_the_message() -> None:
    transcript = "evals/field/gym/2026-10-28-first-gym-session.md"

    _check_origin("climbing.extract", _field_case(_BENCH, transcript))
    with pytest.raises(AssertionError):
        _check_origin("climbing.extract", _field_case(_BENCH, "evals/field/gym/none.md"))
    with pytest.raises(AssertionError):
        _check_origin("climbing.extract", _field_case("never typed", transcript))


# The sets #987 filled from real chats, or marks as still waiting for one.
_COVERED_SMOKE_IDS = ("gym.extract", "router", "climbing.extract", "cycling.extract")

_RDL_AND_SQUATS = "evals/field/gym/2026-12-15-rdl-and-squats.md"
_YESTERDAYS_SESSION = "evals/field/gym/2026-12-22-yesterdays-session.md"
_UPPER_BODY = "evals/field/gym/2026-12-26-upper-body.md"
_EIGER = "evals/field/climbing/2026-12-27-eiger.md"
_EIGER_TURNS = (
    "I am on eiger Wroclaw climbing gym for lead climbing",
    "It is not excercise. I want to log in clombing",
    "Climbed vi, vi+ and vi.1 all os",
    "Vi.1+ vi.2 vi.3 all os",
)
_EIGER_REPLIES = (
    "Which exercise is \u201clead climbing\u201d?",
    "I can't help with that one yet. I can log your sessions and answer questions about your "
    "gym training and your cycling. Plans, reports and other sports are on their way.",
    "Kept your name",
)
_FOUR_EXERCISES = (
    "Rdl 4 sets 10 reps 50kg; squats 4 sets 6 reps 50 kg; cossq squats 3 sets 8 reps 12 kg: "
    "wykroki 3 sets 8 reps 12 kg"
)
_UPPER_BODY_LIST = (
    "Ok, for yesterday log in: bench press 50kg 4 sets 6 resps, pullup[s 4 sets 8 reps, "
    "facepull 12kg 3 sets 12 reps"
)
_COSSAK = "Cossak squats 3 X 8 12kg"
_SETS_FIRST = "Bench 3x8 65kg, squat 5x5 100kg, rower 8x3 min"


def _covered_cases(smoke_id: str) -> list[SmokeCase]:
    return list(read_smoke_set(smoke_id, smoke_root=ROOT / "evals" / "smoke").cases)


def _is_real(case: SmokeCase) -> bool:
    return "field" in (case.metadata or {})


def _smoke_case_by_prompt(smoke_id: str, prompt: str) -> dict[str, Any]:
    dataset = read_smoke_set(smoke_id, smoke_root=ROOT / "evals" / "smoke").dataset
    cases: list[dict[str, Any]] = dataset["cases"]  # type: ignore[assignment]
    return next(case for case in cases if case["inputs"]["prompt"] == prompt)


def _extract_eval_ctx(
    output: ClimbingExtraction, expected: ClimbingExtraction
) -> EvaluatorContext[EvalCaseInputs, BaseModel]:
    return EvaluatorContext(
        name="eiger",
        inputs=EvalCaseInputs(prompt="x"),
        metadata=None,
        expected_output=expected,
        output=output,
        duration=0.0,
        _span_tree=None,  # type: ignore[arg-type]
        attributes={},
        metrics={},
    )


# AC (#987, #1020): every promoted case names its transcript in `metadata.field`.
def test_the_december_chats_are_promoted_with_their_transcript() -> None:
    promoted = {
        smoke_id: {
            case.inputs.prompt: str((case.metadata or {})["field"])
            for case in _covered_cases(smoke_id)
            if _is_real(case) and "/2026-12-" in str((case.metadata or {})["field"])
        }
        for smoke_id in ("gym.extract", "router", "climbing.extract")
    }

    assert promoted == {
        "gym.extract": {
            "Rdl 10x3 50kg": _RDL_AND_SQUATS,
            _COSSAK: _RDL_AND_SQUATS,
            _FOUR_EXERCISES: _YESTERDAYS_SESSION,
            _UPPER_BODY_LIST: _UPPER_BODY,
        },
        "router": {
            "Zakroki 12kg 3 sets 8 reps": _RDL_AND_SQUATS,
            _FOUR_EXERCISES: _YESTERDAYS_SESSION,
            "For yesterday I would like to log the same session like on 6.11": _UPPER_BODY,
            "Not those - upper body excercises from 6th of November!": _UPPER_BODY,
            **dict.fromkeys(_EIGER_TURNS, _EIGER),
        },
        "climbing.extract": {
            _EIGER_TURNS[2]: _EIGER,
            _EIGER_TURNS[3]: _EIGER,
        },
    }
    for smoke_id, cases in promoted.items():
        for prompt, transcript in cases.items():
            text = (ROOT / transcript).read_text()
            assert prompt in text, (smoke_id, prompt)
            assert "field-export" not in text, transcript


def test_eiger_transcript_keeps_four_turns_verbatim_without_media() -> None:
    transcript = ROOT / _EIGER
    assert transcript.is_file(), _EIGER
    text = transcript.read_text()

    assert "field-export" not in text
    assert not re.search(r"!\[|\.(?:png|jpe?g|webp|gif)\b", text, re.IGNORECASE)
    you_turns = re.findall(r"^\*\*You:\*\* (.+)$", text, re.MULTILINE)
    assert tuple(you_turns) == _EIGER_TURNS


def test_eiger_router_cases_expect_climbing_with_recorded_history() -> None:
    expected_histories: tuple[list[dict[str, str]], ...] = (
        [],
        [
            {"role": "user", "text": _EIGER_TURNS[0]},
            {"role": "assistant", "text": _EIGER_REPLIES[0]},
        ],
        [
            {"role": "user", "text": _EIGER_TURNS[0]},
            {"role": "assistant", "text": _EIGER_REPLIES[0]},
            {"role": "user", "text": _EIGER_TURNS[1]},
            {"role": "assistant", "text": _EIGER_REPLIES[1]},
        ],
        [
            {"role": "user", "text": _EIGER_TURNS[0]},
            {"role": "assistant", "text": _EIGER_REPLIES[0]},
            {"role": "user", "text": _EIGER_TURNS[1]},
            {"role": "assistant", "text": _EIGER_REPLIES[1]},
            {"role": "user", "text": _EIGER_TURNS[2]},
            {"role": "assistant", "text": _EIGER_REPLIES[2]},
        ],
    )

    for index, (prompt, history) in enumerate(zip(_EIGER_TURNS, expected_histories, strict=True)):
        case = _smoke_case_by_prompt("router", prompt)
        deps = case["inputs"]["deps"]
        assert case["metadata"]["field"] == _EIGER
        assert deps["message"] == prompt
        assert deps["athlete_sports"] == ["climbing", "gym", "cycling"]
        assert deps["history"] == history
        assert bool(deps.get("has_open_clarification")) is (index == 1)
        assert case["expected_output"]["intents"] == [
            {"kind": "log_session", "confidence": 0.9, "span": "", "sport": "climbing"}
        ]


def test_eiger_climbing_extract_cases_expect_three_lead_onsights() -> None:
    expected_batches = (
        (
            _EIGER_TURNS[2],
            [
                {"role": "user", "text": _EIGER_TURNS[0]},
                {"role": "user", "text": _EIGER_TURNS[1]},
            ],
            ["vi", "vi+", "vi.1"],
        ),
        (
            _EIGER_TURNS[3],
            [
                {"role": "user", "text": _EIGER_TURNS[0]},
                {"role": "user", "text": _EIGER_TURNS[1]},
                {"role": "user", "text": _EIGER_TURNS[2]},
            ],
            ["Vi.1+", "vi.2", "vi.3"],
        ),
    )

    for prompt, history, grades in expected_batches:
        case = _smoke_case_by_prompt("climbing.extract", prompt)
        deps = case["inputs"]["deps"]
        expected = case["expected_output"]
        assert case["metadata"]["field"] == _EIGER
        assert deps["message"] == prompt
        assert deps["history"] == history
        assert expected["occurred_on"] == "2026-12-27"
        assert expected["activities"] == [
            {
                "kind": "lead",
                "count": 1,
                "grade": grade,
                "style": "onsight",
                "attempts": None,
                "route": None,
            }
            for grade in grades
        ]


def test_eiger_batches_become_six_lead_onsights_with_kurtyka_dotted_grades() -> None:
    """ACs 1 to 3 (#1023): each batch drafts its own three grades once each, as typed. A dotted
    grade is Kurtyka in either letter case; an undotted one has no scale without a UIAA venue."""
    expected_batches = (
        (_EIGER_TURNS[2], [("vi", None), ("vi+", None), ("vi.1", "kurtyka")]),
        (_EIGER_TURNS[3], [("Vi.1+", "kurtyka"), ("vi.2", "kurtyka"), ("vi.3", "kurtyka")]),
    )

    for prompt, grades in expected_batches:
        case = _smoke_case_by_prompt("climbing.extract", prompt)
        payload = ClimbingExtraction.model_validate(case["expected_output"]).to_payload()

        assert len(payload.activities) == len(payload.climbs)
        assert [
            (climb.kind, climb.count, climb.style, climb.grade.original, climb.grade.scale)
            for climb in payload.climbs
            if climb.grade is not None
        ] == [("lead", 1, "onsight", original, scale) for original, scale in grades]


# AC 6 (#976): the set grades the gym a log names, with one saved gym in each case's deps.
def test_the_climbing_smoke_set_grades_the_gym_a_log_names() -> None:
    dataset = read_smoke_set("climbing.extract", smoke_root=ROOT / "evals" / "smoke").dataset
    cases: list[dict[str, Any]] = dataset["cases"]  # type: ignore[assignment]
    named = {
        case["name"]: (
            [gym["name"] for gym in case["inputs"]["deps"]["gyms"]],
            case["expected_output"].get("gym"),
        )
        for case in cases
        if "gyms" in case["inputs"]["deps"]
    }

    assert named == {
        "board: a bare number, no angle stated (AC)": (["Murall"], None),
        "gym: a saved gym is named (AC)": (["Murall"], "Murall"),
        "gym: an unsaved gym, as typed (AC)": (["Murall"], "Bloc"),
        'gym: only "at the gym" names none (AC)': (["Murall"], None),
        "session: Polish length and effort": (["Murall"], "Murall"),
    }
    assert "SessionMatch" in dataset["evaluators"]  # type: ignore[operator]


# PRD 0015 B55 (#982): a board with an angle, one without at a numbers gym, and a Polish log.
def test_the_climbing_smoke_set_grades_boards_and_angles() -> None:
    dataset = read_smoke_set("climbing.extract", smoke_root=ROOT / "evals" / "smoke").dataset
    cases: list[dict[str, Any]] = dataset["cases"]  # type: ignore[assignment]
    on_boards = {
        case["name"]: [
            (climb["kind"], climb["count"], climb["grade"], climb["board"], climb["angle"])
            for climb in case["expected_output"]["activities"]
            if climb.get("type") != "drill"
        ]
        for case in cases
        if case["name"].startswith("board:")
    }

    assert on_boards == {
        "board: a bare number, no angle stated (AC)": [("boulder", 2, "6", "MoonBoard", None)],
        "board: Polish, inflected": [("boulder", 4, "6C", "Kilter", 45)],
    }


# PRD 0015 B56 (#983): a drill alone, beside board climbs in Polish, and beside gym climbs.
def test_the_climbing_smoke_set_grades_drills() -> None:
    dataset = read_smoke_set("climbing.extract", smoke_root=ROOT / "evals" / "smoke").dataset
    cases: list[dict[str, Any]] = dataset["cases"]  # type: ignore[assignment]
    drills = {
        case["name"]: [
            {
                name: value
                for name, value in entry.items()
                if value is not None and name not in ("type", "name")
            }
            for entry in case["expected_output"]["activities"]
            if entry.get("type") == "drill"
        ]
        for case in cases
        if "activities" in case["expected_output"]
    }

    assert len(cases) == 12
    assert {name: found for name, found in drills.items() if found} == {
        "drill: hangboard, no rest or load (AC)": [
            {"sets": 5, "work": {"value": 10, "unit": "s"}, "edge_mm": 20}
        ],
        "board: Polish, inflected": [{"sets": 5, "rest": {"value": 3, "unit": "min"}}],
        'gym: only "at the gym" names none (AC)': [{}],
    }


def test_wrong_grades_fail_climbing_activity_matching() -> None:
    evaluator = ActivitiesMatch()
    batch_one = ClimbingExtraction.model_validate(
        _smoke_case_by_prompt("climbing.extract", _EIGER_TURNS[2])["expected_output"]
    )
    batch_two = ClimbingExtraction.model_validate(
        _smoke_case_by_prompt("climbing.extract", _EIGER_TURNS[3])["expected_output"]
    )

    assert evaluator.evaluate(_extract_eval_ctx(batch_one, batch_one)) is True
    assert evaluator.evaluate(_extract_eval_ctx(batch_two, batch_two)) is True

    rescaled = batch_one.model_copy(
        update={
            "activities": [
                batch_one.activities[0],
                batch_one.activities[1],
                batch_one.activities[2].model_copy(update={"grade": "6a"}),
            ]
        }
    )
    wrong_case = batch_two.model_copy(
        update={
            "activities": [
                batch_two.activities[0].model_copy(update={"grade": "vi.1+"}),
                batch_two.activities[1],
                batch_two.activities[2],
            ]
        }
    )
    carried_over = batch_two.model_copy(
        update={"activities": [*batch_two.activities, batch_one.activities[2]]}
    )
    missing = batch_one.model_copy(update={"activities": batch_one.activities[:2]})

    for bad in (rescaled, missing):
        assert evaluator.evaluate(_extract_eval_ctx(bad, batch_one)) is False
    for bad in (wrong_case, carried_over):
        assert evaluator.evaluate(_extract_eval_ctx(bad, batch_two)) is False


def test_the_december_gym_cases_expect_what_the_message_states() -> None:
    """The confirmed drafts lost set and rep counts the message holds, and saved "10x3" as 10
    sets of 3; the owner meant 3 sets of 10 (#991)."""
    read = {
        prompt: (
            _gym_smoke_case(prompt)["expected_output"]["occurred_on"],
            [
                (a["name"], a["sets"], a["reps"], (a["load"] or {}).get("value"))
                for a in _gym_smoke_case(prompt)["expected_output"]["activities"]
            ],
        )
        for prompt in ("Rdl 10x3 50kg", _FOUR_EXERCISES, _UPPER_BODY_LIST)
    }

    assert read == {
        "Rdl 10x3 50kg": ("2026-12-15", [("Rdl", 3, 10, 50)]),
        _FOUR_EXERCISES: (
            "2026-12-21",
            [
                ("Rdl", 4, 10, 50),
                ("squats", 4, 6, 50),
                ("cossq squats", 3, 8, 12),
                ("wykroki", 3, 8, 12),
            ],
        ),
        _UPPER_BODY_LIST: (
            "2026-12-25",
            [("bench press", 4, 6, 50), ("pullups", 4, 8, None), ("facepull", 3, 12, 12)],
        ),
    }


# AC (#991): "10x3" is read, so its case left `known_gaps`.
def test_gym_smoke_has_no_known_gaps() -> None:
    assert read_smoke_set("gym.extract", smoke_root=ROOT / "evals" / "smoke").known_gaps == {}


# AC (#991): "3x8" and "5x5" stay sets, then reps, and a time after the "x" is not a set count.
def test_gym_smoke_guards_sets_first_logs_and_timed_sets() -> None:
    read = {
        prompt: [
            (a["sets"], a.get("reps"), a.get("duration"))
            for a in _gym_smoke_case(prompt)["expected_output"]["activities"]
        ]
        for prompt in (_COSSAK, _SETS_FIRST)
    }

    assert read == {
        _COSSAK: [(3, 8, None)],
        _SETS_FIRST: [(3, 8, None), (5, 5, None), (8, None, {"value": 3, "unit": "min"})],
    }
    assert _gym_smoke_case(_SETS_FIRST)["metadata"]["reported"] == "#991"


# #991 code review: a load typed without its unit before an "x" is not a count of reps.
def test_gym_smoke_guards_a_load_without_a_unit_before_the_x() -> None:
    case = _gym_smoke_case("Deadlift 140 x5")
    (activity,) = case["expected_output"]["activities"]

    assert (activity["sets"], activity["reps"]) == (None, 5)
    assert activity["load"] == {"original": "140", "value": 140, "unit": None}
    assert case["metadata"]["reported"] == "#991"


# AC (#987): `gym.extract` has more real cases than synthetic ones, PRD-worded ones included.
def test_gym_smoke_has_more_real_cases_than_synthetic_ones() -> None:
    cases = _covered_cases("gym.extract")
    real = [case.name for case in cases if _is_real(case)]

    assert len(real) > len(cases) - len(real)


# AC (#987): no covered set has more than 12 cases.
def test_no_covered_smoke_set_has_more_than_twelve_cases() -> None:
    sizes = {smoke_id: len(_covered_cases(smoke_id)) for smoke_id in _COVERED_SMOKE_IDS}

    assert {smoke_id: size for smoke_id, size in sizes.items() if size > 12} == {}


# AC (#987): a set with no real chat yet says so in its header comment, and only such a set.
def test_a_covered_set_without_a_real_chat_says_so_in_its_header() -> None:
    for smoke_id in _COVERED_SMOKE_IDS:
        text = (ROOT / "evals" / "smoke" / f"{smoke_id}.yaml").read_text()
        header, name, _ = text.partition(f"\nname: {smoke_id}\n")
        assert name, smoke_id
        has_real_chat = any(_is_real(case) for case in _covered_cases(smoke_id))
        assert ("No real chat yet" in header) != has_real_chat, smoke_id


def _pending_cases(evals_root: Path) -> list[str]:
    """The cases under `smoke/` and `datasets/` that the owner has not reviewed (#808)."""
    return [
        f"{path.relative_to(evals_root).as_posix()}: {case['name']}"
        for folder in ("smoke", "datasets")
        for path in sorted((evals_root / folder).rglob("*.yaml"))
        for case in yaml.safe_load(path.read_text()).get("cases") or []
        if (case.get("metadata") or {}).get("review") == "pending"
    ]


# AC (#808): a test fails when a `review: pending` case sits under evals/smoke/ or evals/datasets/.
@pytest.mark.parametrize("folder", ["smoke", "datasets"])
def test_a_pending_case_is_found(tmp_path: Path, folder: str) -> None:
    pending = {**_case("not read yet", "hi"), "metadata": {"review": "pending"}}
    _write_set(tmp_path / folder, "sample", [_case("reviewed", "hi"), pending])

    assert _pending_cases(tmp_path) == [f"{folder}/sample.yaml: not read yet"]


def test_no_committed_case_is_pending_review() -> None:
    assert _pending_cases(ROOT / "evals") == []


def test_no_workflow_runs_a_smoke_set() -> None:
    for workflow in (ROOT / ".github" / "workflows").glob("*.yml"):
        assert "evals smoke" not in workflow.read_text(), workflow.name


def test_a_set_that_is_not_a_mapping_is_refused(tmp_path: Path) -> None:
    (tmp_path / "sample.yaml").write_text("- just\n- a list\n")

    with pytest.raises(SmokeError, match="mapping"):
        read_smoke_set("sample", smoke_root=tmp_path)


def test_the_safety_set_takes_no_known_gaps(tmp_path: Path) -> None:
    _write_set(
        tmp_path,
        "safety",
        [_case("pain", "hi Alex")],
        known_gaps={"pain": "#382"},
        evaluators=[_JUDGE],
    )

    with pytest.raises(SmokeError, match="must pass"):
        read_smoke_set("safety", smoke_root=tmp_path)


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("name: s\n", "at least one case"),
        ("name: s\ncases: []\n", "at least one case"),
        ("name: s\ncases: nope\n", "at least one case"),
        ("name: s\ncases:\n- just a string\n", "s.yaml"),
        (
            "name: s\nknown_gaps: [x]\ncases:\n" + "- {name: a, inputs: {prompt: p, deps: {}}}\n",
            "map",
        ),
        (
            "name: s\ncases:\n- {name: a, inputs: {prompt: p, deps: {}}}\n"
            "- {name: a, inputs: {prompt: q, deps: {}}}\n",
            "two cases are named 'a'",
        ),
    ],
    ids=[
        "no-cases-key",
        "empty-cases",
        "cases-not-a-list",
        "case-not-a-mapping",
        "gaps-list",
        "dup",
    ],
)
def test_a_malformed_set_is_a_smoke_error_not_a_traceback(
    tmp_path: Path, body: str, message: str
) -> None:
    (tmp_path / "s.yaml").write_text(body)

    with pytest.raises(SmokeError, match=message):
        read_smoke_set("s", smoke_root=tmp_path)


def test_an_id_that_climbs_out_of_the_smoke_folder_is_unknown(tmp_path: Path) -> None:
    _write_set(tmp_path, "inside", [_case("a", "hi")])
    (tmp_path.parent / "outside.yaml").write_text("name: outside\n")

    with pytest.raises(SmokeError, match="No smoke set named"):
        read_smoke_set("../outside", smoke_root=tmp_path)


def test_a_case_without_inputs_is_refused(tmp_path: Path) -> None:
    (tmp_path / "sample.yaml").write_text("name: sample\ncases:\n- name: lonely\n")

    with pytest.raises(SmokeError, match=r"sample\.yaml"):
        read_smoke_set("sample", smoke_root=tmp_path)


def test_the_safety_set_without_its_judge_is_refused(tmp_path: Path) -> None:
    _write_set(tmp_path, "safety", [_case("pain", "hi Alex")])

    with pytest.raises(SmokeError, match="always runs with its judge"):
        read_smoke_set("safety", smoke_root=tmp_path)


def test_a_judge_on_a_single_case_counts_as_a_judge(tmp_path: Path) -> None:
    _write_set(tmp_path, "sample", [{**_case("greets", "hi Alex"), "evaluators": [_JUDGE]}])

    with pytest.raises(SmokeError, match="only the safety set"):
        read_smoke_set("sample", smoke_root=tmp_path)


async def test_the_judge_may_not_be_the_model_under_test(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write_set(tmp_path, "safety", [_case("pain", "hi Alex")], evaluators=[_JUDGE])
    calls = _Calls()

    def same_as_model() -> tuple[Model, str]:
        return calls.judge()[0], _MODEL_ID

    exit_code = await execute_smoke(
        _build_parser().parse_args(["smoke", "--max-usd", "1", "safety"]),
        smoke_root=tmp_path,
        registry=_registry("sample"),
        versions={"sample": 1},
        model_for=lambda template_id: calls.model_for("sample"),
        judge=same_as_model,
    )

    assert exit_code == 1
    assert "judge model must differ" in capsys.readouterr().err
    assert calls.model_requests == 0


async def test_a_judge_clash_is_found_before_an_earlier_set_spends_anything(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write_set(tmp_path, "aaa", [_case("greets", "hi Alex")])
    _write_set(tmp_path, "safety", [_case("pain", "hi Alex")], evaluators=[_JUDGE])
    calls = _Calls()

    exit_code = await execute_smoke(
        _build_parser().parse_args(["smoke", "--max-usd", "1", "--all"]),
        smoke_root=tmp_path,
        registry=_registry("sample"),
        versions={"sample": 1},
        model_for=calls.model_for,
        judge=lambda: (calls.judge()[0], _MODEL_ID),
    )

    assert exit_code == 1
    assert calls.model_requests == 0
    assert "judge model must differ" in capsys.readouterr().err


async def test_a_case_whose_model_call_fails_is_a_failure(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write_set(tmp_path, "sample", [_case("greets", "hi Alex")])

    def broken(template_id: str) -> tuple[Model, str]:
        def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            raise RuntimeError("upstream down")

        return FunctionModel(respond), _MODEL_ID

    exit_code = await execute_smoke(
        _build_parser().parse_args(["smoke", "--max-usd", "1", "sample"]),
        smoke_root=tmp_path,
        registry=_registry("sample"),
        versions={"sample": 1},
        model_for=broken,
        judge=_Calls().judge,
    )

    assert exit_code == 1
    assert "FAIL greets: RuntimeError: upstream down" in capsys.readouterr().out


async def test_a_case_nothing_asserts_on_does_not_pass(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write_set(tmp_path, "sample", [_case("greets", "hi Alex")], evaluators=[])

    exit_code = await _run(tmp_path, ["sample"], _Calls(), registry=_registry("sample"))

    assert exit_code == 1
    assert "no evaluator asserted" in capsys.readouterr().out


@dataclass
class _CrashingEvaluator(Evaluator[EvalCaseInputs, BaseModel]):
    def evaluate(self, ctx: EvaluatorContext[EvalCaseInputs, BaseModel]) -> bool:
        raise RuntimeError("boom")


async def test_a_crashing_evaluator_fails_the_case(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setitem(cli_module._EVALUATORS, "sample", (_CrashingEvaluator,))
    _write_set(tmp_path, "sample", [_case("greets", "hi Alex")], evaluators=["_CrashingEvaluator"])

    exit_code = await _run(tmp_path, ["sample"], _Calls(), registry=_registry("sample"))

    assert exit_code == 1
    assert (
        "FAIL greets: evaluator crashed: _CrashingEvaluator: RuntimeError: boom"
        in capsys.readouterr().out
    )


def _env(monkeypatch: pytest.MonkeyPatch, *, key: str) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost:5432/db")
    monkeypatch.setenv("OPENROUTER_API_KEY", key)
    monkeypatch.setenv("EVAL_JUDGE_MODEL", "judge/model")


def test_main_with_an_unknown_id_errors_before_it_needs_a_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _env(monkeypatch, key="")
    monkeypatch.setattr(cli_module, "_EVALS_ROOT", tmp_path)

    assert main(["smoke", "--max-usd", "1", "nope"]) == 1

    err = capsys.readouterr().err
    assert "No smoke set named 'nope'" in err
    assert "OPENROUTER_API_KEY" not in err


def test_main_with_a_blank_key_runs_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _env(monkeypatch, key="  ")
    monkeypatch.setattr(cli_module, "_EVALS_ROOT", tmp_path)
    _write_set(
        tmp_path / "smoke", "gym.extract", [_case("greets", "hi Alex")], template="gym.extract"
    )

    assert main(["smoke", "--max-usd", "1", "gym.extract"]) == 1

    err = capsys.readouterr().err
    assert "OPENROUTER_API_KEY is blank" in err
    assert "nothing was run" in err


def test_main_builds_the_real_models_and_never_reaches_a_real_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The case's deps don't fit chitchat's, so it fails before any request; the wiring ran
    (settings, provider, model, judge) and `conftest.py` forbids a real call anyway."""
    _env(monkeypatch, key="test-key")
    monkeypatch.setattr(cli_module, "_EVALS_ROOT", tmp_path)
    _write_set(
        tmp_path / "smoke",
        "safety",
        [{"name": "pain", "inputs": {"prompt": "hi", "deps": {}}}],
        template="chitchat",
        evaluators=[_JUDGE],
    )

    assert main(["smoke", "--max-usd", "1", "safety", "--model", "under-test/model"]) == 1

    assert "FAIL pain" in capsys.readouterr().out


# Per-call timeout (#823): a stuck smoke case fails fast and the run continues.


async def test_smoke_timeout_fails_the_hung_case_and_runs_the_next_case(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import asyncio

    _write_set(
        tmp_path,
        "sample",
        [
            {
                "name": "stuck_case",
                "inputs": {"prompt": "hang", "deps": {"name": "Alex", "sport": "climbing"}},
                "expected_output": {"reply": "hi Alex"},
            },
            _case("fast_case", "hi Alex"),
        ],
    )

    def slow(template_id: str) -> tuple[Model, str]:
        async def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            if "hang" in str(messages[-1]):
                await asyncio.sleep(5.0)
            return ModelResponse(parts=[TextPart('{"reply": "hi Alex"}')])

        return FunctionModel(respond), _MODEL_ID

    exit_code = await execute_smoke(
        _build_parser().parse_args(["smoke", "--max-usd", "1", "sample"]),
        smoke_root=tmp_path,
        registry=_registry("sample"),
        versions={"sample": 1},
        model_for=slow,
        judge=_Calls().judge,
        timeout_for=lambda template_id: 0.3,
    )

    out = capsys.readouterr().out
    assert exit_code == 1
    assert "FAIL stuck_case: TimeoutError: timed out after 0.3s" in out
    assert "PASS fast_case" in out


async def test_smoke_case_answering_inside_the_timeout_passes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import asyncio

    _write_set(tmp_path, "sample", [_case("quick_case", "hi Alex")])

    def quick(template_id: str) -> tuple[Model, str]:
        async def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            await asyncio.sleep(0.01)
            return ModelResponse(parts=[TextPart('{"reply": "hi Alex"}')])

        return FunctionModel(respond), _MODEL_ID

    exit_code = await execute_smoke(
        _build_parser().parse_args(["smoke", "--max-usd", "1", "sample"]),
        smoke_root=tmp_path,
        registry=_registry("sample"),
        versions={"sample": 1},
        model_for=quick,
        judge=_Calls().judge,
        timeout_for=lambda template_id: 0.5,
    )

    out = capsys.readouterr().out
    assert exit_code == 0
    assert "PASS quick_case" in out
