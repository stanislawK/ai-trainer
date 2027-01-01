"""`plan.generate`'s smoke runner (ADR-0034, ADR-0043 *Decision* 4, #1079)."""

import asyncio
import json
from collections import Counter
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic_ai import ModelMessage, ModelResponse, ToolCallPart, models
from pydantic_ai.models import Model
from pydantic_ai.models.function import AgentInfo, FunctionModel

from ai_trainer.llm.evals import cli as cli_module
from ai_trainer.llm.evals import plan_smoke as plan_smoke_module
from ai_trainer.llm.evals.plan_smoke import plan_knowledge, run_plan_smoke
from ai_trainer.llm.evals.smoke import SmokeCaseResult, SmokeError, SmokeSet, read_smoke_set
from ai_trainer.llm.plan_generate import PLAN_GENERATE_VERSION
from tests.plan_content import CLAIM, PASSAGE, content, plan_content, ride, step, workout
from tests.relevance_support import RelevanceJev

_REGISTRY = cli_module._default_registry()
_SYNTHETIC = {
    "title": "Synthetic paper",
    "evidence_tier": "peer_reviewed",
    "source_type": "research_paper",
    "text": PASSAGE,
}


def _case(name: str = "gym", **metadata: object) -> dict[str, Any]:
    return {
        "name": name,
        "metadata": {
            "prd": "PRD 0019 B10, a gym plan",
            "catalogue": ["Goblet Squat", "Leg Press"],
            "knowledge": [_SYNTHETIC],
            "expect": {},
        }
        | metadata,
        "inputs": {
            "prompt": "Make me a gym plan",
            "deps": {
                "now": "2027-01-03T10:00:00+01:00",
                "timezone": "Europe/Warsaw",
                "sport_id": "gym",
                "goal_text": "Get stronger",
                "level": "beginner",
                "limits": "none",
                "start_date": "2027-01-04",
                "weeks_count": 4,
                "schedule": {"sessions_per_week": 2, "session_minutes": 60},
            },
        },
    }


def _set(evals_root: Path, *cases: dict[str, Any]) -> SmokeSet:
    root = evals_root / "smoke"
    root.mkdir(parents=True, exist_ok=True)
    body = {"name": "plan.generate", "cases": list(cases)}
    (root / "plan.generate.yaml").write_text(yaml.safe_dump(body))
    return read_smoke_set("plan.generate", smoke_root=root)


def _inbox(evals_root: Path, text: str, name: str = "paper.yaml") -> Path:
    inbox = evals_root / "knowledge" / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / name).write_text(text)
    return inbox


def _writes(written: dict[str, Any], asked: list[str] | None = None) -> Model:
    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if asked is not None:
            asked.append(str(messages))
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, json.dumps(written))])

    return FunctionModel(respond)


async def _grade(tmp_path: Path, case: dict[str, Any], model: Model) -> SmokeCaseResult:
    (result,) = await run_plan_smoke(
        _set(tmp_path, case),
        model,
        registry=_REGISTRY,
        version=PLAN_GENERATE_VERSION,
        inbox=tmp_path / "none",
    )
    return result


# AC 2: unexplained jargon, a claim outside the citations and a citation that doesn't match its
# passage each fail the case, even though the app would drop the claim.
async def test_unexplained_jargon_and_uncited_or_mismatched_claims_fail_the_case(
    tmp_path: Path,
) -> None:
    broken: dict[str, tuple[dict[str, Any], str]] = {
        "jargon": ({"what": "Work at RPE 7."}, "jargon"),
        "uncited": ({"why": "Studies show it works."}, "uncited_science"),
        "invented quote": (
            {"scientific_basis": [CLAIM | {"quote": "three times a week is best"}]},
            "unsupported_claim",
        ),
        "number not quoted": (
            {"scientific_basis": [CLAIM | {"claim": "It builds 30% more strength."}]},
            "unsupported_claim",
        ),
        "unknown source": (
            {"scientific_basis": [CLAIM | {"passage_key": "p9"}]},
            "unsupported_claim",
        ),
    }

    sound = await _grade(tmp_path, _case(), _writes(content()))
    results = {
        name: await _grade(
            tmp_path, _case(), _writes(content("gym", workout("gym"), workout("gym", **changes)))
        )
        for name, (changes, _) in broken.items()
    }

    assert sound.passed, sound.detail
    for name, (_, code) in broken.items():
        assert not results[name].passed, name
        assert code in results[name].detail, name


# AC 2, the skeptic's four gaps: inflected jargon, brackets that explain nothing, an appeal to
# research outside the explanation, and a percentage written out.
async def test_jargon_and_uncited_science_are_caught_however_and_wherever_they_are_written(
    tmp_path: Path,
) -> None:
    def written(**changes: Any) -> dict[str, Any]:
        return content("gym", workout("gym"), workout("gym", **changes))

    def in_step(**changes: Any) -> dict[str, Any]:
        return written(steps=[step("gym", "warm_up"), step("gym", **changes)])

    broken = {
        "plural": (written(what="Two supersets of legs."), "jargon"),
        "verb": (written(what="A week of deloading."), "jargon"),
        "empty brackets": (in_step(effort_feel="RPE (7-8)"), "jargon"),
        "number brackets": (in_step(effort_feel="RPE (7 out of 10)"), "jargon"),
        "in a step": (in_step(what_to_do="Squat. Studies show it works."), "uncited_science"),
        "in an amount": (
            in_step(amounts=["3 sets, as research says", "4 sets"]),
            "uncited_science",
        ),
        "in a phase": (
            content(phases=2)
            | {"phases": [{"name": "Base", "focus_summary": "Proven to work."}] * 2},
            "uncited_science",
        ),
        "in an assumption": (content(assumptions=["Science backs this."]), "uncited_science"),
        "spelled out": (written(why="You get 30 percent stronger."), "uncited_science"),
    }
    sound = {
        "explained": in_step(effort_feel="RPE (how hard it feels) of 7"),
        "short explanation": written(what="Two supersets (paired exercises)."),
        "a weight in percent": in_step(difficulty_guidance="Drop the weight by 10% if you must."),
        "the athlete studies": content(assumptions=["You study in the evenings."]),
    }

    for name, (plan, code) in broken.items():
        result = await _grade(tmp_path, _case(), _writes(plan))
        assert not result.passed, name
        assert code in result.detail, name
    for name, plan in sound.items():
        result = await _grade(tmp_path, _case(), _writes(plan))
        assert result.passed, (name, result.detail)


def _priced(cost: str) -> Model:
    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return ModelResponse(
            parts=[ToolCallPart(info.output_tools[0].name, json.dumps(content()))],
            provider_details={"cost": Decimal(cost)},
        )

    return FunctionModel(respond)


_REAL = {"sport": "gym", "passages": [_SYNTHETIC | {"title": "Real paper"}]}


# As in the app, a passage Jev finds unrelated never reaches the model (ADR-0036 #716).
async def test_an_unrelated_passage_is_dropped_before_the_model_reads_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)  # the fake Jev, no network
    asked: list[str] = []
    jev = RelevanceJev(1.0, unrelated=["Pools"])
    pools = _SYNTHETIC | {"title": "Pools", "text": "Most pools were warm."}
    cases = _set(tmp_path, _case(knowledge=[pools, _SYNTHETIC]), _case("capped", scripted=True))

    results = await run_plan_smoke(
        cases,
        _writes(content(), asked),
        registry=_REGISTRY,
        version=PLAN_GENERATE_VERSION,
        inbox=tmp_path / "none",
        decision_model=jev,
        relevance_threshold=0.6,
    )

    assert [result.passed for result in results] == [True, True]
    assert "Synthetic paper" in asked[0]
    assert "Pools" not in asked[0]
    # Two searches over two passages; the scripted case calls no model, Jev included.
    assert len(jev.states) == 4


async def _run_cli(evals_root: Path, model: Model, monkeypatch: pytest.MonkeyPatch) -> int:
    """`ai-trainer-evals smoke plan.generate --max-usd 0.15`, with `model` as the one it calls."""
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost:5432/db")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("EVAL_JUDGE_MODEL", "judge/model")
    monkeypatch.setattr(cli_module, "_EVALS_ROOT", evals_root)
    monkeypatch.setattr(cli_module, "_model_under_test", lambda *args, **kwargs: model)
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)  # the fake Jev, no network
    monkeypatch.setattr(cli_module, "_decision_model", lambda *args, **kwargs: RelevanceJev(1.0))
    return await asyncio.to_thread(cli_module.main, ["smoke", "--max-usd", "0.15", "plan.generate"])


# AC 3: the output and the report name where the passages came from and how many sources, and the
# run stops at `--max-usd 0.15`.
@pytest.mark.parametrize("mode", ["synthetic_fallback", "real_inbox"])
async def test_report_and_output_name_the_knowledge_source_mode_and_count_and_stop_at_the_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], mode: str
) -> None:
    # One case at a time: side by side, the last two may make calls before the fourth plan is paid.
    monkeypatch.setattr(plan_smoke_module, "MAX_CONCURRENT_CASES", 1)
    _set(tmp_path, *(_case(f"gym {number}") for number in range(6)))
    if mode == "real_inbox":
        _inbox(tmp_path, yaml.safe_dump(_REAL))

    exit_code = await _run_cli(tmp_path, _priced("0.04"), monkeypatch)

    out = capsys.readouterr().out
    report = json.loads((tmp_path / "reports" / "smoke" / "plan.generate.json").read_text())
    assert exit_code == 1  # stopped early
    assert f"knowledge_source_mode: {mode}, 1 source(s)" in out
    assert (report["knowledge_source_mode"], report["knowledge_source_count"]) == (mode, 1)
    assert [case["outcome"] for case in report["cases"]] == ["pass"] * 4 + ["not_run"] * 2
    # Four plans, and Jev on each one's passage for both of its searches: all of it is metered.
    assert report["spend"]["calls"] == 4 + 4 * 2
    assert "planned: at least 6 calls" in out
    assert Decimal(report["spend"]["max_usd"]) == Decimal("0.15")


async def test_a_plan_refused_twice_fails_with_the_reason(tmp_path: Path) -> None:
    written = content("gym", workout("gym"), workout("gym", personal_tailoring=""))

    result = await _grade(tmp_path, _case(), _writes(written))

    assert not result.passed
    assert "missing" in result.detail


async def test_a_case_checks_its_own_expectations(tmp_path: Path) -> None:
    async def details(**expect: object) -> str:
        return (await _grade(tmp_path, _case(expect=expect), _writes(content()))).detail

    assert await details(cites=True, mentions=["control"], forbids=["jump"]) == ""
    assert "doesn't fit" in await details(cites=False)
    assert "disagree" in await details(conflict=True)
    assert "never says 'knee'" in await details(mentions=["knee"])
    assert "says 'control'" in await details(forbids=["control"])


def test_the_knee_case_forbids_a_hard_ride_as_a_plan_spells_it() -> None:
    root = Path(__file__).parents[2] / "evals" / "smoke"
    raw: Any = read_smoke_set("plan.generate", smoke_root=root).dataset["cases"]
    case = next(case for case in raw if case["name"].endswith("sore knee"))

    def forbidden(effort: str) -> bool:
        steps = [step("cycling", intervals=[ride(effort=effort)] * 2)]
        said = plan_content("cycling", workouts=[workout("cycling", steps=steps)]).model_dump_json()
        return any(word in said for word in case["metadata"]["expect"]["forbids"])

    assert [forbidden(effort) for effort in ("steady", "hard", "very_hard")] == [False, True, True]


async def test_a_long_text_fails_the_case(tmp_path: Path) -> None:
    written = content("gym", workout("gym"), workout("gym", why="It helps. " * 50))

    assert "too_long" in (await _grade(tmp_path, _case(), _writes(written))).detail


async def test_the_scripted_case_checks_the_cap_and_the_402_without_a_model(
    tmp_path: Path,
) -> None:
    asked: list[str] = []
    case = _case(scripted=True)

    result = await _grade(tmp_path, case, _writes(content(), asked))

    assert (result.passed, result.knowledge, asked) == (True, None, [])

    # The check itself can fail: with no catalogue both come back as a temporary error.
    no_catalogue = await _grade(tmp_path, _case(scripted=True, catalogue=[]), _writes(content()))
    assert "expected PlanDailyCapReachedError, got PlanTemporaryError" in no_catalogue.detail


# An inbox is read only by the cases that aren't about their own passages, and each line says
# which it was.
async def test_a_case_with_its_own_passages_keeps_them_and_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    asked: list[str] = []
    particular = _case("particular", own_passages=True)
    particular["inputs"]["deps"]["goal_text"] = "Particular goal"
    _set(tmp_path, _case("ordinary"), particular)
    _inbox(tmp_path, yaml.safe_dump(_REAL))

    exit_code = await _run_cli(tmp_path, _writes(content(), asked), monkeypatch)

    out = capsys.readouterr().out
    assert exit_code == 0
    assert "PASS ordinary [real_inbox]" in out
    assert "PASS particular [synthetic_fallback]" in out
    # The cases run at once, so their calls come in either order.
    assert len(asked) == 2
    assert all(("Real paper" in said) != ("Particular goal" in said) for said in asked)


_SECRET = "a sentence of the owner's document"


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("paper.yaml", f"sport: gym\npassages: [{{text: {_SECRET}}}]"),
        ("paper.yaml", f"sport: rowing\npassages: []\n# {_SECRET}"),
        ("paper.yaml", f"sport: 'gym\n{_SECRET}"),
        ("paper.txt", _SECRET),
    ],
    ids=["missing fields", "unknown sport", "not yaml", "not a yaml file"],
)
async def test_an_inbox_file_that_cannot_be_read_stops_the_run_before_any_call(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    name: str,
    text: str,
) -> None:
    asked: list[str] = []
    _set(tmp_path, _case())
    _inbox(tmp_path, text, name)

    exit_code = await _run_cli(tmp_path, _writes(content(), asked), monkeypatch)

    err = capsys.readouterr().err
    assert (exit_code, asked) == (1, [])
    assert name in err
    assert _SECRET not in err


def test_a_case_that_cannot_be_read_is_refused(tmp_path: Path) -> None:
    with pytest.raises(SmokeError, match="own_passage"):
        plan_knowledge(_set(tmp_path, _case(own_passage=True)), tmp_path / "none")


# #1080 AC 3: a cycling case reads the owner's cycling excerpts, and its report says so.
async def test_a_cycling_case_reads_the_inbox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    asked: list[str] = []
    case = _case("ride", catalogue=[])
    case["inputs"]["deps"]["sport_id"] = "cycling"
    _set(tmp_path, case)
    _inbox(tmp_path, yaml.safe_dump(_REAL | {"sport": "cycling"}))

    exit_code = await _run_cli(tmp_path, _writes(content("cycling"), asked), monkeypatch)

    out = capsys.readouterr().out
    assert exit_code == 0, out
    assert "PASS ride [real_inbox]" in out
    assert "knowledge_source_mode: real_inbox, 1 source(s)" in out
    assert "Real paper" in asked[0]


def test_the_committed_set_covers_gym_climbing_and_cycling() -> None:
    root = Path(__file__).parents[2] / "evals" / "smoke"
    smoke_set = read_smoke_set("plan.generate", smoke_root=root)

    source = plan_knowledge(smoke_set, root / "no-inbox")

    raw: Any = smoke_set.dataset["cases"]
    sports = Counter(case["inputs"]["deps"]["sport_id"] for case in raw)
    assert sports == {"gym": 4, "climbing": 2, "cycling": 4}
    assert source.mode == "synthetic_fallback"
    assert source.source_count >= 4
