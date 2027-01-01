"""`PlanCreation` on real repositories, with the model ports faked (#1081): a reader that answers
what a test sets, and a writer that gives any brief a sound plan."""

from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

from pydantic import JsonValue
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

import ai_trainer
from ai_trainer.adapters.onboarding_repository import SqlAlchemyOnboardingRepository
from ai_trainer.adapters.orm.training import TrainingSessionOrm
from ai_trainer.adapters.plans_repository import SqlAlchemyPlansRepository
from ai_trainer.adapters.training_session_repository import SqlAlchemyTrainingSessionRepository
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.application.daily_limit import DailyLimit
from ai_trainer.application.knowledge_search import KnowledgeSearch
from ai_trainer.application.plan_creation import PlanCreation, PlanNotCreated, PlanPreview, PlanStep
from ai_trainer.application.plan_facts import PlanFacts
from ai_trainer.application.plan_generation import PlanGenerator
from ai_trainer.application.plan_questions import PlanQuestion, PlanQuestions
from ai_trainer.application.plan_spend import PlanSpendGuard
from ai_trainer.application.ports.llm_gateway import LlmGatewayResult
from ai_trainer.domain.athlete_profile import AthleteProfile
from ai_trainer.domain.goals import Goal
from ai_trainer.domain.llm_calls import LlmCallOutcome
from ai_trainer.domain.onboarding import OnboardingAnswer, OnboardingStep
from ai_trainer.domain.plan_workouts import PlanBrief, PlanContent
from ai_trainer.domain.sport_profile import SportProfile
from ai_trainer.domain.sports.registry import SportRegistry, default_sport_registry
from ai_trainer.domain.users import NewUser, User, UserStatus
from ai_trainer.llm.conversation import build_prompt_registry
from ai_trainer.llm.evals.answer_fixtures import EMBEDDING_MODEL, CaseHistory, CaseKnowledge
from ai_trainer.llm.fixed_replies import fixed_reply
from tests.activity_support import STORES
from tests.plan_content import plan_content, workout

type Factory = Callable[[], AsyncSession]

# A Friday, so a plan starts on Monday the 4th unless the athlete says otherwise.
NOW = datetime(2027, 1, 1, 9, tzinfo=UTC)
TODAY = NOW.date()
MONDAY = date(2027, 1, 4)
COMPLETE = SportProfile(level="beginner", sessions_per_week=2, session_minutes=60)
_TABLES = ("training_plans", "plan_phases", "plan_sessions", "plan_drafts")
_PROFILE_TABLES = ("athlete_profiles", "sport_profiles", "goals", "onboarding_answers")
_REGISTRY = build_prompt_registry(
    Path(ai_trainer.__file__).parent / "llm" / "prompts", default_sport_registry()
)


class Clock:
    def __init__(self) -> None:
        self.time = NOW

    def now(self) -> datetime:
        return self.time


class Spend:
    spent = Decimal(0)

    async def spent_between(self, start: datetime, end: datetime) -> Decimal:
        return self.spent


class Reader:
    """Reads each step as `found` says; a step it doesn't name has nothing in the text."""

    def __init__(self) -> None:
        self.found: dict[OnboardingStep, dict[str, JsonValue] | None] = {}
        self.reads: list[tuple[OnboardingStep, str | None]] = []

    async def read(
        self, user_id: UUID, answer: OnboardingAnswer, *, sport_id: str, timezone: str
    ) -> dict[str, JsonValue] | None:
        self.reads.append((answer.step, answer.text))
        return self.found.get(answer.step, {})


class Writer:
    """Writes a plan that fits the brief, or refuses with the failures queued first."""

    def __init__(self) -> None:
        self.briefs: list[PlanBrief] = []
        self.failures: list[LlmGatewayResult[PlanContent]] = []

    async def write(self, *, user_id: UUID, brief: PlanBrief) -> LlmGatewayResult[PlanContent]:
        self.briefs.append(brief)
        if self.failures:
            return self.failures.pop(0)
        phases = len(brief.phases)
        written = [workout(brief.sport_id, phases) for _ in range(brief.sessions_per_week)]
        return LlmGatewayResult(
            output=plan_content(brief.sport_id, phases=phases, workouts=written),
            friendly_error=None,
            outcome=LlmCallOutcome.SUCCESS,
        )


def refusal(*, credit_exhausted: bool) -> LlmGatewayResult[PlanContent]:
    return LlmGatewayResult(
        output=None,
        friendly_error="No plan.",
        outcome=LlmCallOutcome.ERROR,
        credit_exhausted=credit_exhausted,
    )


class World:
    """One athlete and the flow they use."""

    def __init__(self, factory: Factory, user: User, sports: SportRegistry | None = None) -> None:
        self.factory = factory
        self.user = user
        self.clock, self.spend, self.reader, self.writer = Clock(), Spend(), Reader(), Writer()
        self.plans = SqlAlchemyPlansRepository(factory)
        self.profiles = SqlAlchemyOnboardingRepository(factory)
        sports, knowledge = sports or default_sport_registry(), CaseKnowledge([])
        self.flow = PlanCreation(
            sports=sports,
            facts=PlanFacts(profiles=self.profiles, reader=self.reader),
            questions=PlanQuestions(
                sports=sports,
                history=SqlAlchemyTrainingSessionRepository(factory, stores=STORES),
                question_text=lambda reply_id: fixed_reply(_REGISTRY, reply_id),
            ),
            generator=PlanGenerator(
                sports=sports,
                exercises=CaseHistory("gym", [], ("Goblet Squat", "Leg Press")),
                candidate_floor=0.25,
                knowledge=KnowledgeSearch(
                    embeddings=knowledge,
                    repository=knowledge,
                    sports=sports,
                    embedding_model=EMBEDDING_MODEL,
                    depth=20,
                ),
                writer=self.writer,
                guard=PlanSpendGuard(
                    spend=self.spend,
                    clock=self.clock,
                    daily_cap_usd=Decimal("0.50"),
                    athlete_limit=DailyLimit(limit=10, clock=self.clock),
                ),
                clock=self.clock,
            ),
            plans=self.plans,
            clock=self.clock,
        )

    @classmethod
    async def create(cls, factory: Factory) -> World:
        sub = f"plan-flow-{uuid4()}"
        user = await SqlAlchemyUsersRepository(factory).create(
            NewUser(
                sub=sub,
                email=f"{sub}@example.com",
                name=None,
                locale="en",
                status=UserStatus.ACTIVE,
            )
        )
        return cls(factory, user)

    async def has(
        self,
        profile: SportProfile = COMPLETE,
        *goals: Goal,
        limits: str | None = None,
        sport_id: str = "gym",
    ) -> None:
        """The athlete confirmed this at onboarding."""
        await self.profiles.confirm(
            self.user.id,
            profile=AthleteProfile(limits=limits),
            sport_ids=(sport_id,),
            sport_profiles={sport_id: profile},
            goals=goals,
            timezone="UTC",
            when=NOW,
        )

    async def trained(self, *days_ago: int, sport_id: str = "gym") -> None:
        async with self.factory() as db, db.begin():
            db.add_all(
                TrainingSessionOrm(
                    id=uuid4(),
                    user_id=self.user.id,
                    sport_id=sport_id,
                    occurred_on=TODAY - timedelta(days=days),
                    timezone="UTC",
                    payload={},
                    payload_version=2,
                    created_at=NOW,
                    updated_at=NOW,
                )
                for days in days_ago
            )

    async def _rows(self, tables: tuple[str, ...]) -> Mapping[str, list[str]]:
        async with self.factory() as db:
            return {
                table: sorted(
                    await db.scalars(
                        text(f"SELECT to_jsonb(t)::text FROM {table} t WHERE user_id = :id"),
                        {"id": self.user.id},
                    )
                )
                for table in tables
            }

    async def plan_rows(self) -> Mapping[str, list[str]]:
        return await self._rows(_TABLES)

    async def profile_rows(self) -> Mapping[str, list[str]]:
        return await self._rows(_PROFILE_TABLES)

    async def log_rows(self) -> Mapping[str, list[str]]:
        return await self._rows(("training_sessions",))


def question(step: PlanStep) -> PlanQuestion:
    assert isinstance(step, PlanQuestion), step
    return step


def preview(step: PlanStep) -> PlanPreview:
    assert isinstance(step, PlanPreview), step
    return step


def failure(step: PlanStep) -> PlanNotCreated:
    assert isinstance(step, PlanNotCreated), step
    return step
