"""Answer templates (`<sport>.answer`): a training question answered from the athlete's own saved
training, through the MCP tools (B40, ADR-0008, ADR-0010). Each plugin names its template, so a new
sport needs no edit here. The reply is text, so it streams (F1)."""

from collections.abc import Sequence
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, computed_field

from ai_trainer.domain.goals import Goal, GoalKind
from ai_trainer.domain.sports.base import AnswerSpec
from ai_trainer.domain.sports.registry import SportRegistry
from ai_trainer.llm.prompts.template import PromptTemplate
from ai_trainer.llm.router import ChatTurn, recent_turns

# The tools a sport's answer specialist is offered: what the athlete did, and the knowledge base.
# Their plan has its own specialist (`plan_answer.py`, ADR-0008 amendment 2027-01-01).
SPORT_ANSWER_TOOLS = frozenset(
    {
        "query_sessions",
        "find_exercise",
        "exercise_history",
        "search_knowledge",
        "cite_sources",
    }
)


class AnswerGoal(BaseModel):
    """A goal as an answer frames its reply around it (B46): its words and its confirmed kind,
    if one was placed on it (B45). No target date and no sport: the answer needs neither."""

    model_config = ConfigDict(frozen=True)

    text: str
    kind: GoalKind | None = None


class AnswerDeps(BaseModel):
    """Every answer template's variables (ADR-0008): the message, the recent turns, the time
    context (ADR-0014), and the athlete's goals in the answered sport or in none, and their limits
    (B46, ADR-0028). The athlete's identity is no variable: the host's hook sends it to the tools
    (ADR-0010). Weeks run Monday to Sunday and are worked out here from `today`, because a wrong
    range gives a wrong total (PRD 0015 B54, #944)."""

    message: str
    history: list[ChatTurn] = []
    today: date
    now_local: datetime
    timezone: str
    goals: list[AnswerGoal] = []
    limits: str | None = None

    @computed_field  # type: ignore[prop-decorator]  # pydantic's documented property form
    @property
    def this_week_start(self) -> date:
        return self.today - timedelta(days=self.today.weekday())

    @computed_field  # type: ignore[prop-decorator]  # pydantic's documented property form
    @property
    def last_week_start(self) -> date:
        return self.this_week_start - timedelta(days=7)

    @computed_field  # type: ignore[prop-decorator]  # pydantic's documented property form
    @property
    def last_week_end(self) -> date:
        return self.this_week_start - timedelta(days=1)


def build_answer_deps(
    *,
    message: str,
    history: list[ChatTurn],
    now: datetime,
    timezone: str,
    history_turns: int,
    goals: Sequence[Goal] = (),
    limits: str | None = None,
    sport_id: str | None = None,
) -> AnswerDeps:
    """`now` comes from the `Clock` port; the local day is resolved in the athlete's timezone
    (ADR-0014). Only goals of `sport_id`, or of no sport, are kept, in their order."""
    now_local = now.astimezone(ZoneInfo(timezone))
    return AnswerDeps(
        message=message,
        history=recent_turns(history, limit=history_turns),
        today=now_local.date(),
        now_local=now_local,
        timezone=timezone,
        goals=[
            AnswerGoal(text=goal.text, kind=goal.kind)
            for goal in goals
            if goal.sport_id in (None, sport_id)
        ],
        limits=limits,
    )


def answer_template(spec: AnswerSpec) -> PromptTemplate[AnswerDeps, str]:
    return PromptTemplate(
        id=spec.template_id,
        version=spec.version,
        locale="en",
        deps_type=AnswerDeps,
        output_type=str,
        model_settings_key="answer_model",
        provider_settings_key="answer_provider_preferences",
        reasoning_effort_settings_key="answer_reasoning_effort",
        timeout_settings_key="answer_call_timeout_seconds",
    )


def answer_templates(sports: SportRegistry) -> list[PromptTemplate[AnswerDeps, str]]:
    """Each sport's answer template, in registry order."""
    return [answer_template(plugin.answers) for plugin in sports.all() if plugin.answers]
