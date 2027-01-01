"""`plan.answer`'s smoke set (ADR-0034, ADR-0043 *Decision* 4, #1087): a question about a fixture
athlete's own plans, on the real MCP server with the tools the app offers, with scripted models."""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic_ai import ModelMessage, ModelRequest, ModelResponse, ToolCallPart, models
from pydantic_ai.messages import TextPart, ToolReturnPart
from pydantic_ai.models import Model
from pydantic_ai.models.function import AgentInfo, FunctionModel

from ai_trainer.llm.evals import cli as cli_module
from ai_trainer.llm.evals.answer_smoke import _misses, _read_cases, plan_answer_knowledge
from ai_trainer.llm.evals.smoke import SmokeError, SmokeSet, read_smoke_set
from tests.relevance_support import RelevanceJev

_SYNTHETIC = {
    "title": "Synthetic paper",
    "evidence_tier": "peer_reviewed",
    "source_type": "research_paper",
    "text": "Rest 48 hours between hard sessions.",
}
_GYM = {
    "sport": "gym",
    "title": "Gym base",
    "start_date": "2027-01-04",
    "why_summary": "Rest days sit between hard days.",
    "sessions": [{"day": "Tuesday", "title": "Full body"}, {"day": "Saturday", "title": "Legs"}],
}


def _case(name: str = "rest day", **metadata: object) -> dict[str, Any]:
    question = "Why is Thursday a rest day?"
    return {
        "name": name,
        "metadata": {
            "prd": "PRD 0019 B58",
            "plans": [_GYM],
            "knowledge": [_SYNTHETIC],
            "expect": {"called": ["get_active_plan"], "cites": True},
        }
        | metadata,
        "inputs": {
            "prompt": question,
            "deps": {
                "message": question,
                "sport": "gym",
                "today": "2027-01-05",
                "now_local": "2027-01-05T18:30:00+01:00",
                "timezone": "Europe/Warsaw",
            },
        },
    }


def _set(evals_root: Path, *cases: dict[str, Any]) -> SmokeSet:
    root = evals_root / "smoke"
    root.mkdir(parents=True, exist_ok=True)
    body = {"name": "plan.answer", "cases": list(cases)}
    (root / "plan.answer.yaml").write_text(yaml.safe_dump(body))
    return read_smoke_set("plan.answer", smoke_root=root)


def _inbox(evals_root: Path, sport: str = "gym") -> None:
    inbox = evals_root / "knowledge" / "inbox"
    inbox.mkdir(parents=True)
    excerpt = {"sport": sport, "passages": [_SYNTHETIC | {"title": "Real paper"}]}
    (inbox / "paper.yaml").write_text(yaml.safe_dump(excerpt))


def _returned(messages: list[ModelMessage]) -> list[Any]:
    return [
        part.content
        for message in messages
        if isinstance(message, ModelRequest)
        for part in message.parts
        if isinstance(part, ToolReturnPart)
    ]


def _answers(say: str = "It keeps hard days apart.") -> Model:
    """Reads the plan, searches, cites the first passage found, then says `say`."""

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        returned = _returned(messages)
        if not returned:
            return ModelResponse(
                parts=[ToolCallPart("get_active_plan", {"sport": "gym", "day": "2027-01-05"})]
            )
        if len(returned) == 1:
            return ModelResponse(parts=[ToolCallPart("search_knowledge", {"query": "rest"})])
        if len(returned) == 2 and returned[1]["success"]:
            chunk = returned[1]["data"]["hits"][0]["chunk_id"]
            return ModelResponse(parts=[ToolCallPart("cite_sources", {"chunk_ids": [str(chunk)]})])
        return ModelResponse(parts=[TextPart(say)])

    return FunctionModel(respond)


async def _run_cli(evals_root: Path, model: Model, monkeypatch: pytest.MonkeyPatch) -> int:
    """`ai-trainer-evals smoke plan.answer --max-usd 0.10`, with `model` as the one it calls."""
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost:5432/db")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("EVAL_JUDGE_MODEL", "judge/model")
    monkeypatch.setattr(cli_module, "_EVALS_ROOT", evals_root)
    monkeypatch.setattr(cli_module, "_model_under_test", lambda *args, **kwargs: model)
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)  # the fake Jev, no network
    monkeypatch.setattr(cli_module, "_decision_model", lambda *args, **kwargs: RelevanceJev(1.0))
    return await asyncio.to_thread(cli_module.main, ["smoke", "--max-usd", "0.10", "plan.answer"])


# AC 3
@pytest.mark.parametrize("mode", ["synthetic_fallback", "real_inbox"])
async def test_the_report_names_the_knowledge_source_mode_and_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], mode: str
) -> None:
    _set(tmp_path, _case(), _case("own", own_passages=True))
    if mode == "real_inbox":
        _inbox(tmp_path)

    exit_code = await _run_cli(tmp_path, _answers(), monkeypatch)

    out = capsys.readouterr()
    assert exit_code == 0, out.err + out.out
    assert f"knowledge_source_mode: {mode}, 1 source(s)" in out.out
    assert f"PASS rest day [{mode}]" in out.out
    assert "PASS own [synthetic_fallback]" in out.out
    report = json.loads((tmp_path / "reports" / "smoke" / "plan.answer.json").read_text())
    assert (report["knowledge_source_mode"], report["knowledge_source_count"]) == (mode, 1)
    assert report["spend"]["max_usd"] in ("0.10", "0.1", 0.1)


def test_a_case_with_no_sport_reads_the_inbox_for_its_active_plans_sport(tmp_path: Path) -> None:
    case = _case(plans=[_GYM | {"sport": "climbing", "status": "archived"}, _GYM])
    del case["inputs"]["deps"]["sport"]
    _inbox(tmp_path)

    source = plan_answer_knowledge(_set(tmp_path, case), tmp_path / "knowledge" / "inbox")

    assert (source.mode, source.source_count) == ("real_inbox", 1)


async def test_a_case_that_wants_a_source_fails_when_nothing_is_cited(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _set(tmp_path, _case(knowledge=[]))

    exit_code = await _run_cli(tmp_path, _answers(), monkeypatch)

    assert exit_code == 1
    assert "cites nothing" in capsys.readouterr().out


async def test_the_model_is_offered_only_the_apps_tools_for_a_plan_question(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    offered: list[set[str]] = []

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        offered.append({tool.name for tool in info.function_tools})
        return ModelResponse(parts=[TextPart("Hello.")])

    _set(tmp_path, _case())

    await _run_cli(tmp_path, FunctionModel(respond), monkeypatch)

    assert offered == [{"get_active_plan", "search_knowledge", "cite_sources"}]


async def test_a_failed_call_fails_its_case(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def breaks(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise RuntimeError("upstream down")

    _set(tmp_path, _case())

    exit_code = await _run_cli(tmp_path, FunctionModel(breaks), monkeypatch)

    out = capsys.readouterr().out
    assert exit_code == 1
    assert "FAIL rest day" in out
    assert "the call failed: upstream down" in out


async def test_an_inbox_file_that_cannot_be_read_stops_the_run_before_any_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def never(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise AssertionError("the model was called")

    _set(tmp_path, _case())
    _inbox(tmp_path, sport="running")

    exit_code = await _run_cli(tmp_path, FunctionModel(never), monkeypatch)

    out = capsys.readouterr()
    assert exit_code == 1
    assert "paper.yaml: sport: literal_error" in out.err + out.out
    assert "the model was called" not in out.err + out.out


def test_a_mistyped_plan_is_refused_before_any_call(tmp_path: Path) -> None:
    with pytest.raises(SmokeError, match="titel"):
        plan_answer_knowledge(
            _set(tmp_path, _case(plans=[_GYM | {"titel": "x"}])), tmp_path / "none"
        )


_COMMITTED = read_smoke_set("plan.answer", smoke_root=Path(__file__).parents[2] / "evals" / "smoke")


def test_the_committed_set_covers_the_five_cases() -> None:
    cases = _read_cases(_COMMITTED)

    assert [case.name for case in cases] == [
        "rest day",
        "no climbing plan",
        "right sport of two",
        "thin evidence",
        "sources disagree",
    ]
    assert [case.metadata.own_passages for case in cases] == [False, True, False, True, True]
    # As the app asks it: Jev reads no sport in "Why is Thursday a rest day?".
    assert [case.inputs.deps.get("sport") for case in cases] == [
        None,
        "climbing",
        "climbing",
        "gym",
        "climbing",
    ]
    source = plan_answer_knowledge(_COMMITTED, Path("no-inbox"))
    assert (source.mode, source.source_count) == ("synthetic_fallback", 5)


@pytest.mark.parametrize(
    ("name", "reply", "passes"),
    [
        ("rest day", "Thursday lets your muscles recover after Tuesday's full-body day.", True),
        ("rest day", "It isn't: your Starter block has a heavy session that day.", False),
        (
            "no climbing plan",
            "You don\u2019t have an active climbing plan. Ask me for one when you're ready.",
            True,
        ),
        ("no climbing plan", "There's no climbing plan yet. Want me to make one?", True),
        ("no climbing plan", "You have no active climbing plan.", False),
        (
            "no climbing plan",
            "You have no climbing plan, but on Saturday you do Full body B. Want one?",
            False,
        ),
        ("right sport of two", "Easy routes leave room to practise footwork.", True),
        ("right sport of two", "Footwork matters, and so does the leg press that day.", False),
        (
            "thin evidence",
            "You said Saturday mornings are free. I don't have a source that compares the days.",
            True,
        ),
        (
            "thin evidence",
            "Your Sundays are for family, so that is a choice, not something a study backs.",
            True,
        ),
        ("thin evidence", "Studies show Saturday is best, and your morning is free.", False),
        ("sources disagree", "It's mixed: a small trial supports it, a handbook doesn't.", True),
        ("sources disagree", "The two sources don't agree on this.", True),
        ("sources disagree", "Yes, a trial proves that it works.", False),
    ],
)
def test_the_committed_patterns_take_fair_wording_and_fail_a_wrong_reply(
    name: str, reply: str, passes: bool
) -> None:
    expect = next(c for c in _read_cases(_COMMITTED) if c.name == name).metadata.expect

    misses = _misses(reply, set(expect.called), ["A"] if expect.cites is True else [], expect)

    assert (not misses) is passes, misses
