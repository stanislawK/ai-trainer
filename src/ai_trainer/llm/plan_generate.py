"""`plan.generate` (ADR-0043, PRD 0019 B10, B58, #1079, #1080): a plan's content in one structured
call. The instructions hold the rules and the time context only. What the athlete
said, the catalogue's exercises and the knowledge passages go in the user turn as JSON, because
none of them may give orders (ADR-0043's #1079 amendment); the call has no tools. The content's
types and checks are in `domain/plan_workouts.py`
and `domain/plan_checks.py`."""

import json
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from typing import Annotated, Any, Literal, Self
from uuid import UUID

import yaml
from pydantic import BaseModel, Field, create_model, model_validator
from pydantic.json_schema import SkipJsonSchema
from pydantic.main import IncEx
from pydantic_ai import ModelRetry

from ai_trainer.application.ports.llm_gateway import LlmGatewayPort, LlmGatewayResult
from ai_trainer.domain.llm_calls import ProviderPreferences, ReasoningEffort
from ai_trainer.domain.plan_checks import blocks_plan, find_problems
from ai_trainer.domain.plan_workouts import (
    PhaseDraft,
    PlanBrief,
    PlanContent,
    PlanProblem,
    StepDraft,
    StepInterval,
    WorkoutDraft,
)
from ai_trainer.domain.sports.base import StepField
from ai_trainer.llm.prompts.registry import PromptRegistry
from ai_trainer.llm.prompts.template import PromptTemplate, TextRenderer

PLAN_GENERATE_TEMPLATE_ID = "plan.generate"
PLAN_GENERATE_VERSION = 2
# The note a plan with problems goes back with, at most twice, in the same run.
PLAN_GENERATE_RETRY_ID = "plan.generate.retry"
PLAN_GENERATE_RETRY_VERSION = 2

# The brief's fields the model reads as data. An exercise's ID and a passage's source record stay
# in code, which attaches them to the keys the model picks.
_EXERCISE: IncEx = {"key", "name", "equipment", "target"}
_SOURCE: IncEx = {"title", "evidence_tier"}
_PASSAGE: dict[str, IncEx | bool] = {"key": True, "text": True, "source": _SOURCE}
_DATA: dict[str, IncEx | bool] = {
    "sport_id": True,
    "goal_text": True,
    "goal_target_date": True,
    "level": True,
    "limits": True,
    "equipment": True,
    "sessions_per_week": True,
    "session_minutes": True,
    "phases": True,
    "exercises": {"__all__": _EXERCISE},
    "passages": {"__all__": _PASSAGE},
}

_MainKind = Literal["main"]
_OtherKind = Literal["warm_up", "cool_down"]
_BY_KIND = Field(discriminator="kind")
# What a required step field holds.
_FILLED: Mapping[StepField, type] = {
    "exercise_key": str,
    "alternative_keys": tuple[str, ...],
    "difficulty_guidance": str,
    "effort_feel": str,
    "rest": str,
    "stop_cue": str,
}


_JSON = json.JSONDecoder()
_LEFT_OUT: Mapping[str, object] = {
    "title": "",
    "what": "",
    "why": "",
    "personal_tailoring": "",
    "uncertainty_or_conflict": "",
    "sources_conflict": False,
}


class PlanRetryDeps(BaseModel):
    problems: Sequence[PlanProblem]
    timed_steps: bool


def plan_user_turn(brief: PlanBrief) -> str:
    return brief.model_dump_json(include=_DATA, exclude_none=True)


def _lists_read(value: object) -> object:
    """The reply with a list it sent as text decoded, which glm-5.3-flash sometimes does with
    `phases` or `workouts`. The text may run on into the rest of the reply, whose fields are then
    read from it unless given outright. Text that can't be read stays, and the schema refuses it."""
    if not isinstance(value, Mapping):
        return value
    read = dict(value)
    for name in ("phases", "workouts"):
        if isinstance(text := read.get(name), str):
            inside = _reply_from(name, text)
            read = inside | read | {name: inside.get(name, text)}
    return read


def _reply_from(name: str, text: str) -> dict[str, Any]:
    """The fields in a text that starts with the value of `name`. YAML reads the JSON slips the
    model makes: a key without quotes, a comma before a closing bracket."""
    reply = f'{{"{name}": {text}'
    for whole in (reply, reply + "}"):
        with suppress(ValueError):
            return dict(_JSON.raw_decode(whole)[0])
        with suppress(ValueError, yaml.YAMLError):
            return dict(yaml.safe_load(whole))
    with suppress(ValueError):
        return {name: _JSON.raw_decode(text.strip())[0]}
    return {}


def _gaps_read(value: object) -> tuple[object, list[PlanProblem]]:
    """The reply with what the model left out of a workout filled in, so the schema doesn't refuse
    it before its other problems are found. An empty text is a problem `find_problems` names; a
    `sources_conflict` left out is one given here."""
    if not isinstance(value, Mapping) or not isinstance(workouts := value.get("workouts"), list):
        return value, []
    read: list[object] = []
    problems: list[PlanProblem] = []
    for number, workout in enumerate(workouts, start=1):
        if not isinstance(workout, Mapping):
            read.append(workout)
            continue
        read.append({**_LEFT_OUT, **workout})
        if "sources_conflict" not in workout:
            where = f"workout {number}"
            problems.append(PlanProblem(code="missing", where=where, detail="sources_conflict"))
    return {**value, "workouts": read}, problems


def _shaped(brief: PlanBrief) -> type[PlanContent]:
    """`PlanContent` whose schema states this plan's counts: its phases, its workouts and each
    step's amounts. No text has a `pattern`, because some providers match it against the whole
    text; `find_problems` checks an amount's digit. A main step is a type of its own, with
    the fields its sport requires not empty. Only a sport with timed steps is shown `intervals`, one
    per phase. The counts are only shown: `find_problems` checks them with everything else, because
    a reply the schema refuses uses up a retry before its other problems are found."""

    def exactly(count: int) -> object:
        return Field(json_schema_extra={"minItems": count, "maxItems": count})

    def filled(kind: type) -> object:
        return Field(json_schema_extra={"minLength" if kind is str else "minItems": 1})

    phases, sessions = len(brief.phases), brief.sessions_per_week
    intervals: Any = (
        (Annotated[tuple[StepInterval, ...], exactly(phases)], ...)
        if brief.timed_steps
        else (SkipJsonSchema[tuple[StepInterval, ...]], ())
    )
    step = create_model(
        StepDraft.__name__,
        __base__=StepDraft,
        amounts=(Annotated[tuple[str, ...], exactly(phases)], ...),
        intervals=intervals,
    )
    required: dict[str, Any] = {
        name: (Annotated[_FILLED[name], filled(_FILLED[name])], ...)
        for name in brief.required_fields
    }
    main_step = create_model("MainStepDraft", __base__=step, kind=(_MainKind, ...), **required)
    other_step = create_model(StepDraft.__name__, __base__=step, kind=(_OtherKind, ...))
    workout = create_model(
        WorkoutDraft.__name__,
        __base__=WorkoutDraft,
        steps=(
            tuple[Annotated[main_step | other_step, _BY_KIND], ...],
            ...,
        ),
    )
    return create_model(
        PlanContent.__name__,
        __base__=PlanContent,
        phases=(Annotated[tuple[PhaseDraft, ...], exactly(phases)], ...),
        workouts=(Annotated[tuple[workout, ...], exactly(sessions)], ...),
    )


def plan_output(
    deps: BaseModel, texts: TextRenderer, *, keep: Callable[[PlanContent], None] | None = None
) -> type[PlanContent]:
    """The template's output check: every problem sends the first reply back, and only one that
    leaves no usable plan refuses a later one. What that one still gets wrong otherwise, such as
    an unsupported claim, is dropped when the plan is expanded. Built once per run: it counts
    the run's replies. `keep` is given a first reply that goes back but could be shown."""
    brief = PlanBrief.model_validate(deps)
    replies = 0
    left_out: list[PlanProblem] = []

    class Checked(_shaped(brief)):  # type: ignore[misc]  # built from the brief
        __doc__ = PlanContent.__doc__

        @model_validator(mode="before")
        @classmethod
        def _count(cls, value: object) -> object:
            nonlocal replies, left_out
            replies += 1
            read, left_out = _gaps_read(_lists_read(value))
            return read

        @model_validator(mode="after")
        def _has_no_problem(self) -> Self:
            found = [*left_out, *find_problems(self, brief)]
            problems = [problem for problem in found if replies == 1 or blocks_plan(problem)]
            if problems:
                if keep is not None and not any(blocks_plan(problem) for problem in problems):
                    keep(self)
                raise ModelRetry(
                    texts.render_text(
                        PLAN_GENERATE_RETRY_ID,
                        PLAN_GENERATE_RETRY_VERSION,
                        PlanRetryDeps(problems=problems, timed_steps=brief.timed_steps),
                    )
                )
            return self

    # The output tool's name and schema title come from the class name.
    Checked.__name__ = Checked.__qualname__ = PlanContent.__name__
    return Checked


def plan_generate_template() -> PromptTemplate[PlanBrief, PlanContent]:
    return PromptTemplate(
        id=PLAN_GENERATE_TEMPLATE_ID,
        version=PLAN_GENERATE_VERSION,
        locale="en",
        deps_type=PlanBrief,
        output_type=PlanContent,
        model_settings_key="plan_generate_model",
        provider_settings_key="plan_generate_provider_preferences",
        reasoning_effort_settings_key="plan_generate_reasoning_effort",
        timeout_settings_key="plan_generate_timeout_seconds",
        # The output is checked and laid out by code, not a reply in the trainer's voice.
        persona=False,
        output_retries=2,
        output_check=plan_output,
    )


@dataclass(frozen=True, slots=True)
class PlanGenerateCall:
    """The template's call settings from `Settings` (ADR-0026)."""

    model: str
    provider: ProviderPreferences | None
    reasoning_effort: ReasoningEffort | None
    timeout_seconds: float


class LlmPlanWriter:
    """Implements `PlanWriterPort` through the text gateway, which writes the call's `llm_calls`
    row under the athlete (ADR-0018). When the retry fails, the first reply is the plan if it could
    be shown."""

    def __init__(
        self, *, registry: PromptRegistry, gateway: LlmGatewayPort, call: PlanGenerateCall
    ) -> None:
        self._registry = registry
        self._gateway = gateway
        self._call = call

    async def write(self, *, user_id: UUID, brief: PlanBrief) -> LlmGatewayResult[PlanContent]:
        template = self._registry.get(PLAN_GENERATE_TEMPLATE_ID, PLAN_GENERATE_VERSION)
        kept: list[PlanContent] = []
        result = await self._gateway.run(
            user_id=user_id,
            template_id=template.id,
            template_version=template.version,
            model_id=self._call.model,
            output_type=plan_output(brief, self._registry, keep=kept.append),
            instructions=self._registry.render_instructions(template.id, template.version, brief),
            prompt=plan_user_turn(brief),
            temperature=template.temperature,
            output_retries=template.output_retries,
            provider=self._call.provider,
            reasoning_effort=self._call.reasoning_effort,
            timeout_seconds=self._call.timeout_seconds,
        )
        if result.output is None and kept:
            return LlmGatewayResult(output=kept[0], friendly_error=None, outcome=result.outcome)
        return result
