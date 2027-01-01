"""What the pipeline decided for one athlete message, in closed sets only (ADR-0039): never a
word the athlete, a model or a tool wrote."""

from typing import Literal, Self, get_args

from pydantic import BaseModel, ConfigDict, model_validator

from ai_trainer.domain.conversation import LOG_KIND, IntentKind

DecisionStage = Literal["router", "safety", "tool"]
# `failed` covers a stage that started and was cut off; `skipped` one that never ran.
StageOutcome = Literal["completed", "skipped", "failed"]
SafetyResult = Literal["pain", "no_pain"]
# `unsuccessful` is a tool that answered with `success` false; one that raised is a failed stage.
ToolOutcome = Literal["success", "unsuccessful"]
# The MCP server's registered tools (ADR-0010).
ToolName = Literal[
    "query_sessions",
    "find_exercise",
    "exercise_history",
    "search_knowledge",
    "cite_sources",
    "get_active_plan",
]
TOOL_NAMES: tuple[ToolName, ...] = get_args(ToolName)


class RoutingDecision(BaseModel):
    """One stored step. A value is present only on the completed stage that decides it, and a
    called tool keeps its name when it failed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    stage: DecisionStage
    stage_outcome: StageOutcome
    intent_kind: IntentKind | None = None
    sport: str | None = None
    safety_result: SafetyResult | None = None
    tool_name: ToolName | None = None
    tool_outcome: ToolOutcome | None = None

    @model_validator(mode="after")
    def _values_fit_the_stage(self) -> Self:
        completed = self.stage_outcome == "completed"
        expected = {
            "intent_kind": self.stage == "router" and completed,
            "safety_result": self.stage == "safety" and completed,
            "tool_name": self.stage == "tool" and self.stage_outcome != "skipped",
            "tool_outcome": self.stage == "tool" and completed,
        }
        for name, present in expected.items():
            if (getattr(self, name) is not None) is not present:
                raise ValueError(f"{name} does not fit a {self.stage_outcome} {self.stage} stage")
        if self.sport is not None and self.intent_kind != LOG_KIND:
            raise ValueError("only a log has a sport")
        return self
