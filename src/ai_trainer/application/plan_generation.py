"""`PlanGenerator` (ADR-0043, PRD 0019 B10, B57, B58, #1079): one model call for a plan's content,
between a deterministic brief and a deterministic schedule. It has no repository to write to: the
caller saves the proposal as a draft the athlete confirms."""

from datetime import date
from itertools import product
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field

from ai_trainer.application.knowledge_search import KnowledgeSearch
from ai_trainer.application.plan_spend import PlanSpendGuard
from ai_trainer.application.ports.clock import ClockPort
from ai_trainer.application.ports.exercises import ExerciseNamesPort
from ai_trainer.application.ports.llm_gateway import LlmGatewayResult
from ai_trainer.application.ports.plans import PlanWriterPort
from ai_trainer.domain.exercises import ExerciseCandidate, ExerciseMeasure
from ai_trainer.domain.knowledge_search import (
    CitedSource,
    KnowledgeHit,
    KnowledgeSearchFailed,
    KnowledgeSearchQuery,
)
from ai_trainer.domain.plan_checks import blocks_plan, expand, find_problems, phase_spans
from ai_trainer.domain.plan_scheduler import place_sessions
from ai_trainer.domain.plan_workouts import (
    PlanBrief,
    PlanContent,
    PlanExercise,
    PlanPassage,
)
from ai_trainer.domain.plans import PlanProposal, PlanTemporaryError
from ai_trainer.domain.report import SportSchedule
from ai_trainer.domain.sports.base import PlanSpec
from ai_trainer.domain.sports.registry import SportRegistry

# How many versions of each movement are offered. The search lists one measure first, so
# bodyweight ones, counted in repetitions, are asked for on their own.
_VARIANTS_PER_MOVEMENT = {ExerciseMeasure.LOAD_REPS: 2, ExerciseMeasure.REPS: 1}
PASSAGES_PER_QUERY = 3


class PlansNotSupportedError(Exception):
    """The sport has no plans yet."""


class PlanRequest(BaseModel):
    """What the athlete confirmed about the plan they want. `level` and `limits` are required:
    a caller asks for a missing level, and sends `UNKNOWN_LIMITS` for missing limits, which the
    athlete is shown and confirms (B57). "none" is an answer the athlete gave."""

    model_config = ConfigDict(frozen=True, str_strip_whitespace=True)

    user_id: UUID
    timezone: str
    sport_id: str
    goal_text: str = Field(min_length=1)
    goal_target_date: date | None = None
    level: str = Field(min_length=1)
    limits: str = Field(min_length=1)
    equipment: str | None = None
    start_date: date
    weeks_count: int
    schedule: SportSchedule


class PlanGenerator:
    def __init__(
        self,
        *,
        sports: SportRegistry,
        exercises: ExerciseNamesPort,
        candidate_floor: float,
        knowledge: KnowledgeSearch,
        writer: PlanWriterPort,
        guard: PlanSpendGuard,
        clock: ClockPort,
    ) -> None:
        self._sports = sports
        self._exercises = exercises
        self._candidate_floor = candidate_floor
        self._knowledge = knowledge
        self._writer = writer
        self._guard = guard
        self._clock = clock

    async def generate(self, request: PlanRequest) -> PlanProposal:
        """The whole plan, or a `PlanSpendError` with nothing left behind. Raises
        `PlansNotSupportedError`, or a `ScheduleError` for dates or an availability no plan fits,
        before anything is spent."""
        spec = self._sports.get(request.sport_id).plan
        if spec is None:
            raise PlansNotSupportedError(request.sport_id)
        now_local = self._clock.now().astimezone(ZoneInfo(request.timezone))
        slots = place_sessions(
            request.start_date, request.weeks_count, request.schedule, today=now_local.date()
        )
        exercises = await self._candidates(request, spec)
        if spec.movements and not exercises:
            # No catalogue to pick from, and a model never names an exercise (ADR-0031).
            raise PlanTemporaryError
        brief = PlanBrief(
            today=now_local.date(),
            now_local=now_local,
            timezone=request.timezone,
            sport_id=request.sport_id,
            goal_text=request.goal_text,
            goal_target_date=request.goal_target_date,
            level=request.level,
            limits=request.limits,
            equipment=request.equipment or None,
            weeks_count=request.weeks_count,
            sessions_per_week=sum(slot.week_number == 1 for slot in slots),
            session_minutes=slots[0].duration_min,
            phases=phase_spans(request.weeks_count),
            required_fields=spec.required_fields,
            jargon=spec.jargon,
            timed_steps=spec.timed_steps,
            exercises=exercises,
        )

        async def write() -> LlmGatewayResult[tuple[PlanContent, PlanBrief]]:
            # Inside the guard: the searches cost a little too, so a reached cap makes none.
            passages = await self._passages(request.user_id, request.sport_id, spec)
            full = brief.model_copy(update={"passages": passages})
            result = await self._writer.write(user_id=request.user_id, brief=full)
            return LlmGatewayResult(
                output=None if result.output is None else (result.output, full),
                friendly_error=result.friendly_error,
                outcome=result.outcome,
                credit_exhausted=result.credit_exhausted,
            )

        content, brief = await self._guard.run(request.user_id, request.timezone, write)
        if any(blocks_plan(problem) for problem in find_problems(content, brief)):
            raise PlanTemporaryError
        return expand(content, brief, start_date=request.start_date, slots=slots)

    async def _candidates(self, request: PlanRequest, spec: PlanSpec) -> tuple[PlanExercise, ...]:
        found: dict[UUID, ExerciseCandidate] = {}
        for movement, (measure, limit) in product(spec.movements, _VARIANTS_PER_MOVEMENT.items()):
            for candidate in await self._exercises.shortlist(
                request.user_id,
                sport_id=request.sport_id,
                name=movement,
                measure=measure,
                floor=self._candidate_floor,
                limit=limit,
            ):
                found.setdefault(candidate.id, candidate)
        return tuple(
            PlanExercise(
                key=f"e{number}",
                id=candidate.id,
                name=candidate.name,
                equipment=candidate.equipment,
                target=candidate.target,
            )
            for number, candidate in enumerate(found.values(), start=1)
        )

    async def _passages(
        self, user_id: UUID, sport_id: str, spec: PlanSpec
    ) -> tuple[PlanPassage, ...]:
        """The passages the plan may cite. A search that fails or finds nothing gives none, and
        the plan then says its evidence is insufficient (B58)."""
        hits: dict[UUID, KnowledgeHit] = {}
        for query in spec.knowledge_queries:
            page = await self._knowledge.search(
                user_id,
                KnowledgeSearchQuery(
                    text=query,
                    sport_id=sport_id,
                    limit=PASSAGES_PER_QUERY,
                    drop_nutrition=True,
                    gate_relevance=True,
                ),
            )
            if not isinstance(page, KnowledgeSearchFailed):
                hits.update({hit.chunk_id: hit for hit in page.hits})
        return tuple(
            PlanPassage(key=f"p{number}", text=hit.text, source=CitedSource.of(hit))
            for number, hit in enumerate(hits.values(), start=1)
        )
