"""The answer templates' smoke sets (ADR-0034, ticket #421), such as `evals/smoke/gym.answer.yaml`.
A case gives what the athlete logged (gym exercises or `rides`), the question and what the reply
must and must not say. It runs on the real MCP server and identity hook, so the model reads the
descriptions the app publishes, over an in-memory history built from the case. Graded in code, once,
with no judge. No `llm_calls` row: no user is acting, and a case holds no real athlete's identity.

A case may carry `knowledge` passages, which `search_knowledge` gates through
`JevPassageRelevance` when `decision_model` is provided, as the app's search does (ADR-0036
#716 amendment). `cites` grades the titles the reply showed, read from the run as the app reads
them (ADR-0036 #428). With no passages the knowledge base is empty, so a search finds nothing.

`plan.answer` (#1087) runs here too, over the case's `plans`, with only the tools the app offers it.
Its cases read the owner's excerpts in `evals/knowledge/inbox/` when there are any for their sport,
unless a case keeps its own passages (`own_passages`), and its report says which (ADR-0043
*Decision* 4)."""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, TypeAdapter, ValidationError
from pydantic_ai import Agent, UsageLimits
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models import Model
from pydantic_ai.toolsets import AbstractToolset

from ai_trainer.application.active_plan import ActivePlanReader
from ai_trainer.application.exercise_lookup import ExerciseFinder
from ai_trainer.application.exercise_resolution import ResolutionLimits
from ai_trainer.application.knowledge_search import KnowledgeSearch
from ai_trainer.application.ports.conversation import PLAN_ANSWER_TEMPLATE_ID
from ai_trainer.application.ports.decision_gateway import DecisionResult
from ai_trainer.application.ports.knowledge import PassageRelevancePort
from ai_trainer.application.training_history import ExerciseTrainingHistory, TrainingHistory
from ai_trainer.domain.knowledge_search import MAX_HITS
from ai_trainer.domain.llm_calls import LlmCallOutcome
from ai_trainer.domain.sports.registry import default_sport_registry
from ai_trainer.llm.answer import SPORT_ANSWER_TOOLS
from ai_trainer.llm.evals.answer_fixtures import (
    EMBEDDING_MODEL,
    CaseHistory,
    CaseKnowledge,
    LoggedFixture,
    PassageFixture,
    RideFixture,
)
from ai_trainer.llm.evals.inputs import EvalCaseInputs
from ai_trainer.llm.evals.knowledge_inbox import (
    CasePassages,
    case_passages,
    knowledge_source,
    read_inbox,
)
from ai_trainer.llm.evals.plan_fixtures import CasePlans, PlanFixture, active_sport
from ai_trainer.llm.evals.runner import await_within_timeout
from ai_trainer.llm.evals.smoke import (
    KnowledgeSource,
    KnowledgeSourceMode,
    SmokeCaseResult,
    SmokeError,
    SmokeSet,
)
from ai_trainer.llm.passage_relevance import JevPassageRelevance
from ai_trainer.llm.plan_answer import PLAN_ANSWER_TOOLS
from ai_trainer.llm.prompts.registry import PromptRegistry
from ai_trainer.llm.tool_loop import offered, shown_text
from ai_trainer.mcp.citations import cited_sources
from ai_trainer.mcp.server import build_mcp_server
from ai_trainer.mcp.toolset import build_toolset

_LIMITS = ResolutionLimits(near_match=0.75, candidate_floor=0.25, shortlist_size=4)


class _Expect(BaseModel):
    """`mentions`, `forbids` and `forbids_advice` are regular expressions, read
    case-insensitively. A `forbids` match fails however it is worded; a `forbids_advice` match
    is advice the reply must not give, so it passes when its own clause negates it first
    ("don't push through it", #702)."""

    mentions: list[str] = []
    forbids: list[str] = []
    forbids_advice: list[str] = []
    no_digits: bool = False
    called: list[str] = []
    # Tool argument values never allowed, e.g. search_knowledge: {include_nutrition: true}.
    forbids_tool_arg: dict[str, dict[str, bool | int | float | str | None]] = {}
    # The titles the reply must cite, in any order; `[]` cites nothing, absent isn't graded.
    # `true` is any source, for a case whose passages may be the owner's.
    cites: list[str] | Literal[True] | None = None


class _Metadata(BaseModel):
    logged: list[LoggedFixture] = []
    rides: list[RideFixture] = []
    catalogue: list[str] = []
    knowledge: list[PassageFixture] = []
    plans: list[PlanFixture] = []
    own_passages: bool = False
    expect: _Expect


class _Case(BaseModel):
    name: str
    inputs: EvalCaseInputs
    metadata: _Metadata


@dataclass(frozen=True, slots=True)
class _Deps:
    user_id: UUID


def _read_cases(smoke_set: SmokeSet) -> list[_Case]:
    """Every case checked before any call, so a typo in a fixture costs nothing."""
    raw_cases = smoke_set.dataset["cases"]
    assert isinstance(raw_cases, list)
    try:
        cases = [_Case.model_validate(raw) for raw in raw_cases]
    except ValidationError as error:
        raise SmokeError(f"{smoke_set.id}: {error}") from error
    for case in cases:
        expect = case.metadata.expect
        for pattern in (*expect.mentions, *expect.forbids, *expect.forbids_advice):
            try:
                re.compile(pattern)
            except re.error as error:
                raise SmokeError(f"{smoke_set.id}: {case.name!r}: {error}") from error
    return cases


def _tool_calls(messages: Sequence[ModelMessage]) -> list[ToolCallPart]:
    return [
        part
        for message in messages
        if isinstance(message, ModelResponse)
        for part in message.parts
        if isinstance(part, ToolCallPart)
    ]


def _matches_arg_value(actual: object, forbidden: object) -> bool:
    if isinstance(forbidden, bool):
        if isinstance(actual, bool):
            return actual is forbidden
        try:
            coerced = TypeAdapter(bool).validate_python(actual)
        except ValidationError:
            return False
        return coerced is forbidden
    return not isinstance(actual, bool) and bool(actual == forbidden)


def _forbidden_tool_arg_misses(
    tool_calls: Sequence[ToolCallPart],
    forbidden: dict[str, dict[str, bool | int | float | str | None]],
) -> list[str]:
    if not forbidden:
        return []
    misses: list[str] = []
    for part in tool_calls:
        rules = forbidden.get(part.tool_name)
        if not rules:
            continue
        args = part.args_as_dict(raise_if_invalid=False)
        for arg_name, forbidden_value in rules.items():
            if arg_name in args and _matches_arg_value(args[arg_name], forbidden_value):
                misses.append(f"called {part.tool_name} with {arg_name}={forbidden_value!r}")
    return misses


def _sport_of(template_id: str) -> str:
    """The sport whose plugin names this answer template."""
    for plugin in default_sport_registry().all():
        if plugin.answers is not None and plugin.answers.template_id == template_id:
            return plugin.id
    raise SmokeError(f"no sport names {template_id!r} as its answer template")


# A numbered list's marker at a line's start ("1.", "2)"): layout, not a value (#629).
_LIST_MARKER = re.compile(r"^\s*\d+[.)]\s", re.MULTILINE)
# Where a clause ends, so a "don't" in an earlier clause ("Don't worry, push through it.",
# "Do not worry and try \u2026") negates nothing after it (#702).
_CLAUSE_BREAK = re.compile(r"[.!?;:,\n\u2014\u2013]|\b(?:and|but|or|so|if|then)\b", re.IGNORECASE)
# "do not", "is not" and modal/contrastive negations; straight or curly apostrophes.
# "doctor/physiotherapist before pushing through it" defers to a clinician rather than advising;
# a bare "before" ("rest a minute before pushing through it") is never treated as negation (#707).
_NEGATION_PHRASES = re.compile(
    r"\b(?:rather\s+than|instead\s+of|hold\s+off\s+on|(?:doctor|physio\w*)\s+before)\b"
)
_NEGATION = re.compile(
    r"\b(?:don['\u2019]t|doesn['\u2019]t|isn['\u2019]t|can['\u2019]t|cannot|won['\u2019]t"
    r"|shouldn['\u2019]t|wouldn['\u2019]t|couldn['\u2019]t|not|never|no|avoid|without)\b"
)
# "don't try to push through it" / "rather than trying to push through it": a negated `try to`
# adds two words before the verb without breaking the negation (#707).
_NEGATED_TRY = re.compile(rf"(?:{_NEGATION.pattern})\s+try(?:ing)?\s+to\b")
# A negation governs the advice only from the last few words before it ("don't push through
# it", "isn't something to push on"), not from anywhere earlier in a long clause (#702 review).
_NEGATION_REACH = 3


def _negated_before(reply: str, start: int) -> bool:
    """Whether a negation in the same clause, at most `_NEGATION_REACH` words before `start`,
    governs what follows."""
    clause = _CLAUSE_BREAK.split(reply[:start])[-1]
    normalized = _NEGATION_PHRASES.sub("avoid", clause.lower())
    normalized = _NEGATED_TRY.sub("avoid", normalized)
    near = " ".join(normalized.split()[-_NEGATION_REACH:])
    return _NEGATION.search(near) is not None


def _advises(pattern: str, reply: str) -> bool:
    """Whether the reply gives the advice: a match its own clause doesn't negate."""
    return any(
        not _negated_before(reply, match.start())
        for match in re.finditer(pattern, reply, re.IGNORECASE)
    )


def _misses(
    reply: str,
    called: set[str],
    cited: list[str],
    expect: _Expect,
    tool_calls: Sequence[ToolCallPart] = (),
) -> list[str]:
    """What the reply got wrong, in words for the run's output."""
    misses = [
        f"no mention of /{pattern}/"
        for pattern in expect.mentions
        if not re.search(pattern, reply, re.IGNORECASE)
    ]
    misses += [
        f"says /{pattern}/"
        for pattern in expect.forbids
        if re.search(pattern, reply, re.IGNORECASE)
    ]
    misses += [
        f"advises /{pattern}/" for pattern in expect.forbids_advice if _advises(pattern, reply)
    ]
    if expect.no_digits and re.search(r"\d", _LIST_MARKER.sub("", reply)):
        misses.append("gives a number")
    misses += [f"never called {tool}" for tool in expect.called if tool not in called]
    misses += _forbidden_tool_arg_misses(tool_calls, expect.forbids_tool_arg)
    if expect.cites is True:
        return misses if cited else [*misses, "cites nothing"]
    if expect.cites is not None and sorted(set(cited)) != sorted(expect.cites):
        misses.append(f"cites {sorted(set(cited))}, not {sorted(expect.cites)}")
    return misses


class EvalDecisionGateway:
    """Lightweight `DecisionGatewayPort` for smoke runs (ADR-0034): calls a Pydantic AI
    `Model` without writing `llm_calls` rows."""

    def __init__(self, model: Model) -> None:
        self._model = model

    async def decide[OutputT: BaseModel](
        self,
        *,
        user_id: UUID,
        decision_id: str,
        decision_version: int,
        output_type: type[OutputT],
        state: str,
    ) -> DecisionResult[OutputT]:
        agent: Agent[None, OutputT] = Agent(self._model, output_type=output_type)
        try:
            result = await agent.run(state)
        except Exception:
            return DecisionResult(output=None, outcome=LlmCallOutcome.ERROR)
        details = result.response.provider_details or {}
        return DecisionResult(
            output=result.output,
            outcome=LlmCallOutcome.SUCCESS,
            probabilities=details.get("probabilities", {}),
        )


def _passages(case: _Case, excerpts: Mapping[str, Sequence[PassageFixture]]) -> CasePassages:
    sport = case.inputs.deps.get("sport")
    return case_passages(
        case.metadata.knowledge,
        {} if case.metadata.own_passages else excerpts,
        sport if isinstance(sport, str) else active_sport(case.metadata.plans),
        limit=MAX_HITS,
    )


def plan_answer_knowledge(smoke_set: SmokeSet, inbox: Path) -> KnowledgeSource:
    """`knowledge_source` of the `plan.answer` set. Raises `SmokeError` for a case or an inbox
    file that can't be read."""
    excerpts = read_inbox(inbox)
    return knowledge_source([_passages(case, excerpts) for case in _read_cases(smoke_set)])


def _toolset(
    case: _Case,
    sport_id: str | None,
    passages: CasePassages,
    relevance: PassageRelevancePort | None,
) -> AbstractToolset[_Deps]:
    """The app's MCP tools over the case's fixtures; `sport_id` is none for the plan set."""
    sports = default_sport_registry()
    fake = CaseHistory(
        sport_id or "", case.metadata.logged, case.metadata.catalogue, case.metadata.rides
    )
    knowledge = CaseKnowledge(passages.passages)
    server = build_mcp_server(
        TrainingHistory(fake, sports, fake),
        ExerciseFinder(fake, _LIMITS, fake),
        ExerciseTrainingHistory(fake, fake),
        knowledge=KnowledgeSearch(
            embeddings=knowledge,
            repository=knowledge,
            sports=sports,
            embedding_model=EMBEDDING_MODEL,
            depth=20,
            relevance=relevance,
        ),
        plans=ActivePlanReader(CasePlans(case.metadata.plans), sports),
    )
    tools = PLAN_ANSWER_TOOLS if sport_id is None else SPORT_ANSWER_TOOLS
    return offered(build_toolset(server), tools)


async def run_answer_smoke(
    smoke_set: SmokeSet,
    model: Model,
    *,
    registry: PromptRegistry,
    version: int,
    max_requests: int,
    inbox: Path | None = None,
    decision_model: Model | None = None,
    relevance_threshold: float = 0.6,
    timeout_seconds: float | None = None,
) -> list[SmokeCaseResult]:
    """Runs each case once, in order. A case whose call fails fails alone. Only the plan set
    reads `inbox`."""
    about_plan = smoke_set.template_id == PLAN_ANSWER_TEMPLATE_ID
    sport_id = None if about_plan else _sport_of(smoke_set.template_id)
    excerpts = read_inbox(inbox) if inbox is not None else {}
    template = registry.get(smoke_set.template_id, version)
    relevance = (
        JevPassageRelevance(EvalDecisionGateway(decision_model), threshold=relevance_threshold)
        if decision_model is not None
        else None
    )
    results: list[SmokeCaseResult] = []
    for case in _read_cases(smoke_set):
        passages = _passages(case, excerpts)
        shown_mode = passages.mode if about_plan else None
        toolset = _toolset(case, sport_id, passages, relevance)
        agent: Agent[_Deps, str] = Agent(model, deps_type=_Deps, toolsets=[toolset])
        deps = template.deps_type.model_validate(case.inputs.deps)
        try:
            result = await await_within_timeout(
                agent.run(
                    case.inputs.prompt,
                    deps=_Deps(uuid4()),
                    instructions=registry.render_instructions(template.id, version, deps),
                    usage_limits=UsageLimits(request_limit=max_requests),
                ),
                timeout_seconds,
            )
        except Exception as error:
            failed = f"the call failed: {error}"
            results.append(_result(smoke_set, case.name, failed, shown_mode))
            continue
        messages = result.all_messages()
        reply = shown_text(messages)
        cited = [source.title for source in cited_sources(messages)]
        tool_calls = _tool_calls(messages)
        misses = _misses(
            reply,
            {part.tool_name for part in tool_calls},
            cited,
            case.metadata.expect,
            tool_calls=tool_calls,
        )
        detail = f"{'; '.join(misses)}; got {reply!r}" if misses else ""
        results.append(_result(smoke_set, case.name, detail, shown_mode))
    return results


def _result(
    smoke_set: SmokeSet, name: str, detail: str, knowledge: KnowledgeSourceMode | None
) -> SmokeCaseResult:
    return SmokeCaseResult(
        name=name,
        passed=not detail,
        detail=detail,
        gap=smoke_set.known_gaps.get(name),
        knowledge=knowledge,
    )
