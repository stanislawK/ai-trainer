"""The `plan.answer` template (PRD 0019 B8, B58, ADR-0008 amendment 2027-01-01): a question about
the athlete's own training plan, answered from their active plan and the knowledge base. One
template covers every sport, so a sport with no answer template of its own works too. Its model,
provider, effort and timeout are the sport answers' own settings."""

import calendar
from collections.abc import Sequence
from datetime import datetime

from pydantic import computed_field

from ai_trainer.application.ports.conversation import PLAN_ANSWER_TEMPLATE_ID
from ai_trainer.domain.goals import Goal
from ai_trainer.llm.answer import AnswerDeps, build_answer_deps
from ai_trainer.llm.prompts.template import PromptTemplate
from ai_trainer.llm.router import ChatTurn

PLAN_ANSWER_VERSION = 1
PLAN_ANSWER_TOOLS = frozenset({"get_active_plan", "search_knowledge", "cite_sources"})


class PlanAnswerDeps(AnswerDeps):
    """What the sport answers read, plus the sport the question is about, if it names one. The
    weekday is worked out here, since "today" is asked about by its name."""

    sport: str | None = None

    @computed_field  # type: ignore[prop-decorator]  # pydantic's documented property form
    @property
    def weekday(self) -> str:
        return calendar.day_name[self.today.weekday()]


def build_plan_answer_deps(
    *,
    message: str,
    history: list[ChatTurn],
    now: datetime,
    timezone: str,
    history_turns: int,
    goals: Sequence[Goal] = (),
    limits: str | None = None,
    sport_id: str | None = None,
) -> PlanAnswerDeps:
    """`build_answer_deps` with the sport. A question that names none keeps every goal, since it
    may be about any of the athlete's plans."""
    asked_goals = [
        goal if sport_id is not None else goal.model_copy(update={"sport_id": None})
        for goal in goals
    ]
    deps = build_answer_deps(
        message=message,
        history=history,
        now=now,
        timezone=timezone,
        history_turns=history_turns,
        goals=asked_goals,
        limits=limits,
        sport_id=sport_id,
    )
    return PlanAnswerDeps(
        message=deps.message,
        history=deps.history,
        today=deps.today,
        now_local=deps.now_local,
        timezone=deps.timezone,
        goals=deps.goals,
        limits=deps.limits,
        sport=sport_id,
    )


def plan_answer_template() -> PromptTemplate[PlanAnswerDeps, str]:
    return PromptTemplate(
        id=PLAN_ANSWER_TEMPLATE_ID,
        version=PLAN_ANSWER_VERSION,
        locale="en",
        deps_type=PlanAnswerDeps,
        output_type=str,
        model_settings_key="answer_model",
        provider_settings_key="answer_provider_preferences",
        reasoning_effort_settings_key="answer_reasoning_effort",
        timeout_settings_key="answer_call_timeout_seconds",
    )
