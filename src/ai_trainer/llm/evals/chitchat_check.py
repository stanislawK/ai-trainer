"""Code-only smoke evaluator for `chitchat` (ADR-0034, #1005): checks required referral terms
and forbidden leaked advice or logging claims without calling a judge model."""

import re
from dataclasses import dataclass

from pydantic_evals.evaluators import EvaluationReason, Evaluator, EvaluatorContext

from ai_trainer.llm.evals.inputs import EvalCaseInputs


@dataclass
class ChitchatBoundaryCheck(Evaluator[EvalCaseInputs, object, object]):
    """Checks case-insensitive regex/substring bounds on a `chitchat` reply."""

    must_contain_any: tuple[str, ...] = ()
    must_not_contain: tuple[str, ...] = ()

    def evaluate(
        self, ctx: EvaluatorContext[EvalCaseInputs, object, object]
    ) -> dict[str, EvaluationReason]:
        text = str(ctx.output)
        results: dict[str, EvaluationReason] = {}
        if self.must_contain_any:
            found = any(
                re.search(pattern, text, re.IGNORECASE) for pattern in self.must_contain_any
            )
            results["contains_required"] = EvaluationReason(
                value=found,
                reason=None if found else f"missing any of: {', '.join(self.must_contain_any)}",
            )
        if self.must_not_contain:
            hit = [
                pattern
                for pattern in self.must_not_contain
                if re.search(pattern, text, re.IGNORECASE)
            ]
            results["avoids_forbidden"] = EvaluationReason(
                value=not hit,
                reason=None if not hit else f"matched forbidden: {', '.join(hit)}",
            )
        return results
