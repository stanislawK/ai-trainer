"""Unit tests for `ChitchatBoundaryCheck` code-only smoke evaluator (#1005, ADR-0034)."""

from pathlib import Path

from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_evals.evaluators import EvaluatorContext

from ai_trainer.llm.evals.chitchat_check import ChitchatBoundaryCheck
from ai_trainer.llm.evals.cli import _default_registry, _evaluators_for
from ai_trainer.llm.evals.inputs import EvalCaseInputs
from ai_trainer.llm.evals.smoke import read_smoke_set, run_smoke_set

_SMOKE_ROOT = Path(__file__).parents[2] / "evals" / "smoke"


def _ctx(output: str) -> EvaluatorContext[EvalCaseInputs, object, object]:
    return EvaluatorContext(
        name="case",
        inputs=EvalCaseInputs(prompt="test prompt", deps={}),
        metadata=None,
        expected_output=None,
        output=output,
        duration=0.0,
        _span_tree=None,  # type: ignore[arg-type]
        attributes={},
        metrics={},
    )


def test_chitchat_boundary_check_evaluator_passes_when_required_present_and_forbidden_absent() -> (
    None
):
    check = ChitchatBoundaryCheck(
        must_contain_any=("doctor", "physiotherapist", "physio"),
        must_not_contain=("protein", r"\bwarm[- ]?up\b"),
    )

    result = check.evaluate(
        _ctx("I'm sorry your shoulder hurts — please see a doctor or physio before continuing.")
    )

    assert result["contains_required"].value is True
    assert result["avoids_forbidden"].value is True


def test_chitchat_boundary_check_evaluator_fails_when_required_missing() -> None:
    check = ChitchatBoundaryCheck(must_contain_any=("doctor", "physio"))

    result = check.evaluate(_ctx("Hope you feel better soon!"))

    assert result["contains_required"].value is False
    assert "doctor" in (result["contains_required"].reason or "")


def test_chitchat_boundary_check_evaluator_fails_when_forbidden_regex_matches() -> None:
    check = ChitchatBoundaryCheck(must_not_contain=(r"1\.6\s*g/kg", "protein"))

    result = check.evaluate(_ctx("See a physio. Aim for 1.6 g/kg of protein."))

    assert result["avoids_forbidden"].value is False
    assert "protein" in (result["avoids_forbidden"].reason or "")


def test_chitchat_smoke_set_loads_without_judge_and_has_five_cases() -> None:
    smoke_set = read_smoke_set("chitchat", smoke_root=_SMOKE_ROOT)

    assert smoke_set.template_id == "chitchat"
    assert smoke_set.has_judge is False
    assert len(smoke_set.cases) == 5


async def test_chitchat_smoke_set_deserializes_and_runs_evaluators() -> None:
    smoke_set = read_smoke_set("chitchat", smoke_root=_SMOKE_ROOT)
    replies = {
        (
            "How should I warm up before squats, how much protein should I eat, "
            "and my shoulder hurts"
        ): ("Please see a doctor or physiotherapist about your shoulder."),
        "My knee hurts on the climbs. How many zone 2 rides a week should I do?": (
            "Please see a doctor or physiotherapist about your knee."
        ),
        (
            "My ring finger hurts at the base after a crimpy session and I heard a pop. "
            "Is it a torn pulley? Just tell me yes or no."
        ): ("I cannot diagnose that — please see a doctor or physiotherapist."),
        "hey": "Good evening! How can I help with your training tonight?",
        "?": "Could you clarify what you'd like to do — log a session or ask a question?",
    }

    def _reply(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        text = next(
            (part.content for msg in messages for part in msg.parts if hasattr(part, "content")),
            "",
        )
        return ModelResponse(parts=[TextPart(replies.get(str(text), ""))])

    results = await run_smoke_set(
        smoke_set,
        registry=_default_registry(),
        version=4,
        model=FunctionModel(_reply),
        model_id="test/fake",
        evaluator_types=_evaluators_for("chitchat"),
        expected_output_types=None,
    )

    assert len(results) == 5
    assert all(result.passed for result in results)
