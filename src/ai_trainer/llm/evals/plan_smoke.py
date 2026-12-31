"""`plan.generate`'s smoke set (ADR-0034, ADR-0043 *Decision* 4, #1079). Each case runs the app's
own `PlanGenerator` over an in-memory catalogue and knowledge base, and is graded in code on what
the model finally wrote, so a claim the app would drop still fails its case. Jev drops unrelated
passages first, as in the app.

An ordinary case reads the owner's excerpts in `evals/knowledge/inbox/` when there are any for its
sport, and its own synthetic passages otherwise. A case about particular passages keeps those
(`own_passages`). The `scripted` case plays a used-up cap and a 402 and calls no model."""

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Literal
from uuid import UUID

import yaml
from pydantic import AwareDatetime, BaseModel, ConfigDict, ValidationError
from pydantic_ai.models import Model

from ai_trainer.application.daily_limit import DailyLimit
from ai_trainer.application.knowledge_search import KnowledgeSearch
from ai_trainer.application.plan_generation import (
    PASSAGES_PER_QUERY,
    PlanGenerator,
    PlanRequest,
)
from ai_trainer.application.plan_spend import PlanSpendGuard
from ai_trainer.application.ports.knowledge import PassageRelevancePort
from ai_trainer.application.ports.llm_gateway import LlmGatewayResult
from ai_trainer.application.ports.plans import PlanWriterPort
from ai_trainer.domain.llm_calls import LlmCallOutcome
from ai_trainer.domain.plan_checks import find_problems
from ai_trainer.domain.plan_workouts import PlanBrief, PlanContent
from ai_trainer.domain.plans import (
    PlanCreditExhaustedError,
    PlanDailyCapReachedError,
    PlanSpendError,
)
from ai_trainer.domain.sports.registry import default_sport_registry
from ai_trainer.llm.evals.answer_fixtures import (
    EMBEDDING_MODEL,
    CaseHistory,
    CaseKnowledge,
    PassageFixture,
    fixture_id,
)
from ai_trainer.llm.evals.answer_smoke import EvalDecisionGateway
from ai_trainer.llm.evals.inputs import EvalCaseInputs
from ai_trainer.llm.evals.runner import MAX_CONCURRENT_CASES, eval_task
from ai_trainer.llm.evals.smoke import KnowledgeSource, SmokeCaseResult, SmokeError, SmokeSet
from ai_trainer.llm.passage_relevance import JevPassageRelevance
from ai_trainer.llm.plan_generate import PLAN_GENERATE_TEMPLATE_ID, plan_user_turn
from ai_trainer.llm.prompts.registry import PromptRegistry
from ai_trainer.llm.prompts.template import TemplateOutput

_ATHLETE = fixture_id("athlete")
_DAILY_CAP = Decimal("0.50")


class _Expect(BaseModel):
    """What a case checks beyond the plan's own rules. `cites`: a claim must, or none may."""

    model_config = ConfigDict(extra="forbid")

    cites: bool | None = None
    conflict: bool = False
    mentions: list[str] = []
    forbids: list[str] = []


class _Metadata(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prd: str
    knowledge_source: Literal["synthetic"] | None = None
    catalogue: list[str] = []
    knowledge: list[PassageFixture] = []
    own_passages: bool = False
    scripted: bool = False
    expect: _Expect


class _RawCase(BaseModel):
    name: str
    inputs: EvalCaseInputs
    metadata: _Metadata


class _InboxFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sport: Literal["climbing", "gym"]
    passages: list[PassageFixture]


@dataclass(frozen=True, slots=True)
class _Case:
    name: str
    request: PlanRequest
    now: datetime
    setup: _Metadata
    passages: Sequence[PassageFixture]
    from_inbox: bool


class _Now(BaseModel):
    now: AwareDatetime


def _where(error: ValidationError) -> str:
    """What is wrong and where, without the document's text."""
    return "; ".join(
        f"{'.'.join(str(part) for part in found['loc'])}: {found['type']}"
        for found in error.errors(include_input=False)
    )


def _read_inbox(inbox: Path) -> dict[str, list[PassageFixture]]:
    """Each sport's excerpts, in file order. A file that can't be read stops the run, because a
    quiet fallback would pass for a check on real documents."""
    found: dict[str, list[PassageFixture]] = {}
    for path in sorted(inbox.glob("[!.]*")):
        try:
            if path.suffix != ".yaml":
                raise SmokeError(f"{path.name}: the knowledge inbox takes .yaml files only")
            excerpt = _InboxFile.model_validate(yaml.safe_load(path.read_text()))
        except yaml.YAMLError:
            # Its message quotes the document.
            raise SmokeError(f"{path.name}: not valid YAML") from None
        except ValidationError as error:
            raise SmokeError(f"{path.name}: {_where(error)}") from None
        found.setdefault(excerpt.sport, []).extend(excerpt.passages)
    return found


def _read_cases(smoke_set: SmokeSet, inbox: Path) -> list[_Case]:
    excerpts = _read_inbox(inbox)
    raw_cases = smoke_set.dataset["cases"]
    assert isinstance(raw_cases, list)
    cases: list[_Case] = []
    for raw in raw_cases:
        try:
            read = _RawCase.model_validate(raw)
            deps = {"user_id": _ATHLETE} | read.inputs.deps
            request = PlanRequest.model_validate(deps)
            now = _Now.model_validate(deps).now
        except ValidationError as error:
            raise SmokeError(f"{smoke_set.id}: {error}") from error
        real = [] if read.metadata.own_passages else excerpts.get(request.sport_id, [])
        cases.append(
            _Case(
                name=read.name,
                request=request,
                now=now,
                setup=read.metadata,
                # The in-memory search answers every query alike, so only its first page is read.
                passages=(real or read.metadata.knowledge)[:PASSAGES_PER_QUERY],
                from_inbox=bool(real),
            )
        )
    return cases


def plan_knowledge(smoke_set: SmokeSet, inbox: Path) -> KnowledgeSource:
    """Whose passages the set runs on, and from how many sources: real ones when any case reads
    the inbox. Raises `SmokeError` for a case or an inbox file that can't be read."""
    cases = [case for case in _read_cases(smoke_set, inbox) if not case.setup.scripted]
    real = any(case.from_inbox for case in cases)
    titles = {p.title for case in cases if case.from_inbox == real for p in case.passages}
    return KnowledgeSource(
        mode="real_inbox" if real else "synthetic_fallback", source_count=len(titles)
    )


class _EvalWriter:
    """Implements `PlanWriterPort` on the model under test, and keeps what it wrote."""

    def __init__(self, task: Callable[[EvalCaseInputs], Awaitable[TemplateOutput]]) -> None:
        self._task = task
        self.wrote: tuple[PlanContent, PlanBrief] | None = None

    async def write(self, *, user_id: UUID, brief: PlanBrief) -> LlmGatewayResult[PlanContent]:
        inputs = EvalCaseInputs(prompt=plan_user_turn(brief), deps=brief.model_dump())
        content = await self._task(inputs)
        assert isinstance(content, PlanContent)
        self.wrote = (content, brief)
        return LlmGatewayResult(output=content, friendly_error=None, outcome=LlmCallOutcome.SUCCESS)


class _NoCreditWriter:
    """Implements `PlanWriterPort` as the gateway answers a 402."""

    async def write(self, *, user_id: UUID, brief: PlanBrief) -> LlmGatewayResult[PlanContent]:
        return LlmGatewayResult(
            output=None, friendly_error="", outcome=LlmCallOutcome.ERROR, credit_exhausted=True
        )


@dataclass(frozen=True, slots=True)
class _CaseClock:
    at: datetime

    def now(self) -> datetime:
        return self.at


@dataclass(frozen=True, slots=True)
class _Spent:
    usd: Decimal

    async def spent_between(self, start: datetime, end: datetime) -> Decimal:
        return self.usd


def _generator(
    case: _Case,
    writer: PlanWriterPort,
    *,
    spent: Decimal,
    relevance: PassageRelevancePort | None = None,
) -> PlanGenerator:
    sports = default_sport_registry()
    knowledge = CaseKnowledge(case.passages)
    clock = _CaseClock(case.now)
    return PlanGenerator(
        sports=sports,
        exercises=CaseHistory(case.request.sport_id, [], case.setup.catalogue),
        candidate_floor=0,
        knowledge=KnowledgeSearch(
            embeddings=knowledge,
            repository=knowledge,
            sports=sports,
            embedding_model=EMBEDDING_MODEL,
            depth=PASSAGES_PER_QUERY,
            relevance=relevance,
        ),
        writer=writer,
        guard=PlanSpendGuard(
            spend=_Spent(spent),
            clock=clock,
            daily_cap_usd=_DAILY_CAP,
            athlete_limit=DailyLimit(limit=1, clock=clock),
        ),
        clock=clock,
    )


def _misses(content: PlanContent, brief: PlanBrief, expect: _Expect) -> list[str]:
    misses = [f"{p.code} at {p.where}: {p.detail}" for p in find_problems(content, brief)]
    cited = any(workout.scientific_basis for workout in content.workouts)
    if expect.cites is not None and cited != expect.cites:
        misses.append("nothing is cited" if expect.cites else "it cites a passage that doesn't fit")
    if expect.conflict and not any(workout.sources_conflict for workout in content.workouts):
        misses.append("it doesn't say the passages disagree")
    said = content.model_dump_json().lower()

    def around(word: str) -> str:
        at = said.index(word.lower())
        return said[max(0, at - 60) : at + 60]

    misses += [f"it never says {word!r}" for word in expect.mentions if word.lower() not in said]
    misses += [
        f"it says {word!r}: …{around(word)}…" for word in expect.forbids if word.lower() in said
    ]
    return misses


def _causes(error: BaseException | None) -> str:
    """Every message behind a failure: the typed error itself says only "temporary_error"."""
    messages: list[str] = []
    while error is not None:
        messages.append(f"{type(error).__name__}: {error}")
        error = error.__cause__ or error.__context__
    return " <- ".join(messages)


async def _run_scripted(case: _Case) -> str:
    """A used-up cap and a 402 each raise their own error (PRD 0019 B60)."""
    for spent, expected in (
        (_DAILY_CAP, PlanDailyCapReachedError),
        (Decimal(0), PlanCreditExhaustedError),
    ):
        got = "a plan"
        try:
            await _generator(case, _NoCreditWriter(), spent=spent).generate(case.request)
        except PlanSpendError as error:
            if isinstance(error, expected):
                continue
            got = _causes(error)
        return f"expected {expected.__name__}, got {got}"
    return ""


async def _run_case(
    case: _Case, writer: _EvalWriter, relevance: PassageRelevancePort | None
) -> str:
    generator = _generator(case, writer, spent=Decimal(0), relevance=relevance)
    try:
        await generator.generate(case.request)
    except PlanSpendError as error:
        return _causes(error)
    assert writer.wrote is not None
    return "; ".join(_misses(*writer.wrote, case.setup.expect))


async def run_plan_smoke(
    smoke_set: SmokeSet,
    model: Model,
    *,
    registry: PromptRegistry,
    version: int,
    inbox: Path,
    decision_model: Model | None = None,
    relevance_threshold: float = 0.6,
    timeout_seconds: float | None = None,
) -> list[SmokeCaseResult]:
    """Runs a few cases at once, like every set: those in flight finish past `--max-usd`."""
    task = eval_task(
        registry,
        PLAN_GENERATE_TEMPLATE_ID,
        version,
        model=model,
        timeout_seconds=timeout_seconds,
    )
    relevance = (
        JevPassageRelevance(EvalDecisionGateway(decision_model), threshold=relevance_threshold)
        if decision_model is not None
        else None
    )
    slots = asyncio.Semaphore(MAX_CONCURRENT_CASES)

    async def grade(case: _Case) -> SmokeCaseResult:
        async with slots:
            if case.setup.scripted:
                detail = await _run_scripted(case)
            else:
                detail = await _run_case(case, _EvalWriter(task), relevance)
        return SmokeCaseResult(
            name=case.name,
            passed=not detail,
            detail=detail,
            gap=smoke_set.known_gaps.get(case.name),
            knowledge=None
            if case.setup.scripted
            else ("real_inbox" if case.from_inbox else "synthetic_fallback"),
        )

    return await asyncio.gather(*(grade(case) for case in _read_cases(smoke_set, inbox)))
