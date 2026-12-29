"""Unit tests for `ChitchatBoundaryCheck` code-only smoke evaluator (#1005, ADR-0034)."""

from pathlib import Path

from pydantic_evals.evaluators import EvaluatorContext

from ai_trainer.llm.evals.chitchat_check import ChitchatBoundaryCheck
from ai_trainer.llm.evals.inputs import EvalCaseInputs
from ai_trainer.llm.evals.smoke import read_smoke_set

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
