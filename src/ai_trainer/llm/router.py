"""The `router` template: classifies a message into intents (ADR-0008)."""

from dataclasses import dataclass
from datetime import date, datetime
from typing import Annotated, Any, Literal, Union
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field, create_model, model_validator
from pydantic_evals.evaluators import Evaluator, EvaluatorContext

from ai_trainer.domain.conversation import INTENT_KINDS
from ai_trainer.domain.sports.registry import SportRegistry
from ai_trainer.llm.evals.runner import EvalCaseInputs
from ai_trainer.llm.prompts.template import PromptTemplate

ROUTER_TEMPLATE_ID = "router"
# Every version with a body file stays registered so evals can compare them (ADR-0008
# invariant 2); the app runs the active one.
ROUTER_VERSIONS = (1, 2, 3, 4, 5, 6, 7)
ACTIVE_ROUTER_VERSION = 7
# From this version the router names one flat intent object and does without the persona
# (ADR-0026 steps 6-7); earlier versions keep their union and persona for comparison.
_LEAN_ROUTER_VERSION = 3
# From this version the flat intent's `sport` is required and nullable, so the model must write
# it on every intent; v3 left it optional and the model could drop a log's sport (#577).
_REQUIRED_SPORT_VERSION = 4


_SPORT_INTENT_KIND = "log_session"


class ChatTurn(BaseModel):
    role: Literal["user", "assistant"]
    text: str


class RouterDeps(BaseModel):
    """The router template's variables (ADR-0008): the message, the recent turns, the
    athlete's own sports and the time context."""

    message: str
    history: list[ChatTurn] = []
    athlete_sports: list[str] = []
    today: date
    now_local: datetime
    timezone: str
    has_open_clarification: bool = False


def recent_turns(turns: list[ChatTurn], *, limit: int) -> list[ChatTurn]:
    return turns[-limit:]


def build_router_deps(
    *,
    message: str,
    history: list[ChatTurn],
    athlete_sports: list[str],
    now: datetime,
    timezone: str,
    history_turns: int,
    has_open_clarification: bool = False,
) -> RouterDeps:
    """`now` comes from the `Clock` port; `today` and `now_local` are resolved in the
    athlete's timezone so relative dates need no tool call (ADR-0014)."""
    now_local = now.astimezone(ZoneInfo(timezone))
    return RouterDeps(
        message=message,
        history=recent_turns(history, limit=history_turns),
        athlete_sports=athlete_sports,
        today=now_local.date(),
        now_local=now_local,
        timezone=timezone,
        has_open_clarification=has_open_clarification,
    )


def _intent_model(kind: str, **fields: Any) -> type[BaseModel]:  # noqa: ANN401 -- the model's output type is built at runtime
    """Fields in the order the model should decide them: `kind` first, `confidence` last, so
    the number is written after the intent is chosen."""
    name = "".join(part.capitalize() for part in kind.split("_")) + "Intent"
    # `Any`: mypy cannot read a `Literal` built from runtime values as a field type.
    kind_type: Any = Literal[kind]
    return create_model(
        name,
        kind=(kind_type, ...),
        **fields,
        span=(str, ...),
        confidence=(float, Field(ge=0, le=1)),
    )


class _FlatIntent(BaseModel):
    """The checks the flat intent's schema cannot carry: only `log_session` names a sport,
    and it must. Any other kind's sport is cleared to null. A log without one fails
    validation, so the model is asked again."""

    @model_validator(mode="before")
    @classmethod
    def _sport_only_for_a_log(cls, data: Any) -> Any:  # noqa: ANN401 -- raw model output
        if not isinstance(data, dict):
            return data
        if data.get("kind") != _SPORT_INTENT_KIND:
            return data | {"sport": None}
        if data.get("sport") is None:
            raise ValueError("a log_session needs its sport")
        return data


def _flat_intent(sport_ids: tuple[str, ...], *, sport_required: bool) -> Any:  # noqa: ANN401 -- the model's output type is built at runtime
    """With `sport_required`, the schema lists `sport` in `required` with no default: the model
    writes it on every intent, null for anything but a log (#577)."""
    kind_type: Any = Literal[INTENT_KINDS]
    sport_type: Any = Literal[sport_ids] | None
    return create_model(
        "Intent",
        __base__=_FlatIntent,
        kind=(kind_type, ...),
        sport=(sport_type, ... if sport_required else None),
        span=(str, ...),
        confidence=(float, Field(ge=0, le=1)),
    )


def _discriminated_intent(sport_ids: tuple[str, ...]) -> Any:  # noqa: ANN401 -- the model's output type is built at runtime
    intent_models = [
        _intent_model(kind, sport=(Literal[sport_ids], ...))
        if kind == _SPORT_INTENT_KIND
        else _intent_model(kind)
        for kind in INTENT_KINDS
    ]
    return Annotated[Union[tuple(intent_models)], Field(discriminator="kind")]  # noqa: UP007 -- `Union[...]` takes a runtime tuple; `|` cannot


def router_output_type(
    registry: SportRegistry, *, version: int = ACTIVE_ROUTER_VERSION
) -> type[BaseModel]:
    """`RouterOutput(intents: list[Intent])`. From v3, `Intent` is one object with a `kind` enum
    and a `sport` only a `log_session` carries (ADR-0026 step 7); before, a union discriminated
    on `kind`. From v4 the model must write `sport` on every intent, null but on a log (#577).
    `sport` is the registry's ids, so a new sport needs no code or template edit
    (ADR-0006, ADR-0008)."""
    sport_ids = tuple(plugin.id for plugin in registry.all())
    intent: Any = (
        _flat_intent(sport_ids, sport_required=version >= _REQUIRED_SPORT_VERSION)
        if version >= _LEAN_ROUTER_VERSION
        else _discriminated_intent(sport_ids)
    )
    return create_model("RouterOutput", intents=(Annotated[list[intent], Field(min_length=1)], ...))


def router_template(
    registry: SportRegistry, *, version: int = ACTIVE_ROUTER_VERSION
) -> PromptTemplate[RouterDeps, BaseModel]:
    return PromptTemplate(
        id=ROUTER_TEMPLATE_ID,
        version=version,
        locale="en",
        deps_type=RouterDeps,
        output_type=router_output_type(registry, version=version),
        model_settings_key="router_model",
        provider_settings_key="router_provider_preferences",
        reasoning_effort_settings_key="router_reasoning_effort",
        timeout_settings_key="router_call_timeout_seconds",
        temperature=0,
        # One malformed reply in a 132-call eval run aborted the baseline write (#127).
        output_retries=2,
        # The router never writes to the athlete (ADR-0026 step 6).
        persona=version < _LEAN_ROUTER_VERSION,
    )


def _intents(output: BaseModel) -> list[Any]:
    intents: list[Any] = getattr(output, "intents")  # noqa: B009 -- the model is built at runtime
    return intents


def _kinds(output: BaseModel) -> list[str]:
    return [intent.kind for intent in _intents(output)]


def _logged_sports(output: BaseModel) -> list[str]:
    return [intent.sport for intent in _intents(output) if intent.kind == _SPORT_INTENT_KIND]


def _strip_trailing(kinds: list[str], optional: list[str]) -> list[str]:
    end = len(kinds)
    while end > 0 and kinds[end - 1] in optional:
        end -= 1
    return kinds[:end]


def _collapse_repeats(kinds: list[str]) -> list[str]:
    """Consecutive repeats of one kind are one intent, except `log_session`, which can
    legitimately repeat in a message (B1)."""
    collapsed: list[str] = []
    for kind in kinds:
        if collapsed and collapsed[-1] == kind and kind != _SPORT_INTENT_KIND:
            continue
        collapsed.append(kind)
    return collapsed


def kinds_match(actual: list[str], expected: list[str], *, metadata: dict[str, Any]) -> bool:
    """The same intent kinds in the same order, as `IntentKindsMatch` grades them; also how
    `router_fast`'s eval grades a fast route on the router's cases."""
    optional = metadata.get("optional_trailing_kinds", [])
    # A case whose kinds the app treats alike may list them; any of them reads as the expected one.
    acceptable = metadata.get("acceptable_kinds", [])
    kinds = actual
    if len(expected) == 1 and expected[0] in acceptable:
        kinds = [expected[0] if kind in acceptable else kind for kind in actual]
    return _collapse_repeats(_strip_trailing(kinds, optional)) == _collapse_repeats(expected)


def sport_hits(actual: list[str], expected: list[str], *, metadata: dict[str, Any]) -> float:
    """The share of expected `log_session` sports matched, as `LogSessionSportMatch` grades it."""
    if not expected:
        return 1.0
    acceptable = metadata.get("acceptable_sports")
    hits = sum(
        1
        for want, got in zip(expected, actual, strict=False)
        if got == want or (acceptable is not None and got in acceptable)
    )
    return hits / len(expected)


@dataclass
class IntentKindsMatch(Evaluator[EvalCaseInputs, BaseModel]):
    """Code-graded: the same intent kinds in the same order (pain first, then message order),
    with consecutive repeats of any kind but `log_session` collapsed. A case may list
    `metadata.optional_trailing_kinds`; those kinds at the end of the output are ignored, so a
    pain case can pass with or without the log that follows it. A one-intent case may list
    `metadata.acceptable_kinds`, the kinds the app treats alike there."""

    def evaluate(self, ctx: EvaluatorContext[EvalCaseInputs, BaseModel]) -> bool:
        assert ctx.expected_output is not None
        return kinds_match(
            _kinds(ctx.output), _kinds(ctx.expected_output), metadata=ctx.metadata or {}
        )


@dataclass
class LogSessionSportMatch(Evaluator[EvalCaseInputs, BaseModel]):
    """Code-graded (B23): the share of expected `log_session` sports the router got right.
    A case may list `metadata.acceptable_sports`; any of them is a hit. Without it, grading is
    strict."""

    def evaluate(self, ctx: EvaluatorContext[EvalCaseInputs, BaseModel]) -> float:
        assert ctx.expected_output is not None
        return sport_hits(
            _logged_sports(ctx.output),
            _logged_sports(ctx.expected_output),
            metadata=ctx.metadata or {},
        )
