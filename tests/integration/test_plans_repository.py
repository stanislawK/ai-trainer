"""Plans and their drafts on PostgreSQL (ADR-0043, PRD 0019 B9 and B11, #1077): one active plan
per sport, a stale draft never confirmed, and a refused change leaving every row as it was."""

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ai_trainer.adapters.db import build_engine
from ai_trainer.adapters.plans_repository import SqlAlchemyPlansRepository
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.application.daily_limit import DailyLimit
from ai_trainer.application.plan_spend import PlanSpendGuard
from ai_trainer.application.ports.llm_gateway import LlmGatewayResult
from ai_trainer.domain.llm_calls import LlmCallOutcome
from ai_trainer.domain.plans import (
    ActivePlanExistsError,
    InvalidPlanTransitionError,
    NewPlanDraft,
    PlanBase,
    PlanCreditExhaustedError,
    PlanDailyCapReachedError,
    PlanDraft,
    PlanDraftNotFoundError,
    PlanDraftResolvedError,
    PlanNotFoundError,
    PlanTemporaryError,
    StalePlanDraftError,
    TrainingPlan,
)
from ai_trainer.domain.users import NewUser, UserStatus
from ai_trainer.settings import Settings
from tests.chat_support import FixedClock
from tests.plan_content import plan_content, ride
from tests.plan_support import proposal
from tests.unit.test_plan_generation import _generator, _request, _Writer

type Factory = Callable[[], AsyncSession]

_WHEN = datetime(2027, 1, 2, 9, 0, tzinfo=UTC)
_LATER = _WHEN + timedelta(hours=1)
_TABLES = ("training_plans", "plan_phases", "plan_sessions", "plan_drafts")


class _Athlete:
    def __init__(self, factory: Factory, user_id: UUID) -> None:
        self.factory = factory
        self.user_id = user_id
        self.plans = SqlAlchemyPlansRepository(factory)

    @classmethod
    async def create(cls, factory: Factory) -> _Athlete:
        sub = f"plans-{uuid4()}"
        user = await SqlAlchemyUsersRepository(factory).create(
            NewUser(
                sub=sub,
                email=f"{sub}@example.com",
                name=None,
                locale="en",
                status=UserStatus.ACTIVE,
            )
        )
        return cls(factory, user.id)

    async def new_draft(self, title: str = "First", sport_id: str = "gym") -> PlanDraft:
        draft = NewPlanDraft(sport_id=sport_id, kind="create", proposal=proposal(title))
        return await self.plans.save_draft(self.user_id, draft, when=_WHEN)

    async def change_draft(
        self, plan: TrainingPlan, kind: Literal["adjust", "replace"], title: str = "Changed"
    ) -> PlanDraft:
        draft = NewPlanDraft(
            sport_id=plan.sport_id,
            kind=kind,
            base=PlanBase(plan_id=plan.id, version=plan.version),
            proposal=proposal(title),
            diff_summary=("Shorter Thursdays",),
        )
        return await self.plans.save_draft(self.user_id, draft, when=_WHEN)

    async def confirm(self, draft: PlanDraft) -> TrainingPlan:
        return await self.plans.confirm_draft(self.user_id, draft.id, when=_LATER)

    async def plan(self, title: str = "First", sport_id: str = "gym") -> TrainingPlan:
        return await self.confirm(await self.new_draft(title, sport_id))

    async def rows(self) -> dict[str, list[str]]:
        """Every plan row the athlete has, as JSON text."""
        async with self.factory() as db:
            return {
                table: list(
                    await db.scalars(
                        text(
                            f"SELECT to_jsonb(t)::text FROM {table} t WHERE user_id = :id "
                            "ORDER BY id"
                        ),
                        {"id": self.user_id},
                    )
                )
                for table in _TABLES
            }


@pytest.fixture
async def ada(db_session_factory: Factory) -> _Athlete:
    return await _Athlete.create(db_session_factory)


async def test_a_confirmed_draft_is_the_active_plan(ada: _Athlete) -> None:
    draft = await ada.new_draft()
    assert await ada.plans.get_draft(ada.user_id, draft.id) == draft
    assert await ada.plans.active_plan(ada.user_id, "gym") is None

    plan = await ada.confirm(draft)

    assert await ada.plans.active_plan(ada.user_id, "gym") == plan
    assert (plan.status, plan.version, plan.parent_plan_id) == ("active", 1, None)
    assert (plan.title, plan.assumptions, plan.created_at) == ("First", ("One day a week",), _LATER)
    learn, build = plan.phases
    assert [(s.week_number, s.phase_id, s.status) for s in plan.sessions] == [
        (1, learn.id, "planned"),
        (2, learn.id, "planned"),
        (3, build.id, "planned"),
        (4, build.id, "planned"),
    ]
    assert plan.sessions[0].workout == {"steps": [{"name": "Squat", "sets": 3}]}
    assert (await ada.plans.get_draft(ada.user_id, draft.id)).status == "confirmed"


async def test_current_plans_returns_active_and_paused_user_scoped(
    ada: _Athlete, db_session_factory: Factory
) -> None:
    bob = await _Athlete.create(db_session_factory)
    gym = await ada.plan("Gym Active", "gym")
    climbing = await ada.plan("Climbing Paused", "climbing")
    paused_climbing = await ada.plans.change_status(ada.user_id, climbing.id, "pause", when=_LATER)
    old_gym = await ada.plan("Other Sport Archived", "cycling")
    await ada.plans.change_status(ada.user_id, old_gym.id, "archive", when=_LATER)
    await bob.plan("Bob Secret Plan", "gym")

    found = await ada.plans.current_plans(ada.user_id)

    assert [(p.id, p.status) for p in found] == [
        (gym.id, "active"),
        (paused_climbing.id, "paused"),
    ]


# #1080 AC 2: the numbers a ride could be exported from are saved with each planned session.
async def test_a_cycling_plan_keeps_its_intervals(ada: _Athlete) -> None:
    generator = _generator(_Writer(plan_content("cycling")), sport_id="cycling")
    generated = await generator.generate(_request("cycling", user_id=ada.user_id))
    draft = NewPlanDraft(sport_id="cycling", kind="create", proposal=generated)
    await ada.confirm(await ada.plans.save_draft(ada.user_id, draft, when=_WHEN))

    plan = await ada.plans.active_plan(ada.user_id, "cycling")

    assert plan is not None
    assert len(plan.sessions) == 8
    for session in plan.sessions:
        steps: Any = session.workout["steps"]
        repeats = 4 if session.week_number <= 2 else 5
        assert [s["intervals"] for s in steps] == [ride(), ride(120, repeats, 60, "hard"), ride()]


async def test_confirm_rejects_draft_based_on_older_version(ada: _Athlete) -> None:
    first = await ada.plan()
    stale = await ada.change_draft(first, "adjust", "Stale")
    current = await ada.confirm(await ada.change_draft(first, "adjust", "Current"))
    before = await ada.rows()

    with pytest.raises(StalePlanDraftError):
        await ada.confirm(stale)

    assert await ada.rows() == before
    assert await ada.plans.active_plan(ada.user_id, "gym") == current
    assert await ada.plans.get_draft(ada.user_id, stale.id) == stale


async def test_an_adjusted_plan_is_the_next_version_with_its_history(ada: _Athlete) -> None:
    first = await ada.plan()
    draft = await ada.change_draft(first, "adjust", "Second")
    assert draft.base == PlanBase(plan_id=first.id, version=1)

    second = await ada.confirm(draft)

    assert (second.version, second.parent_plan_id, second.status) == (2, first.id, "active")
    history = await ada.plans.history(ada.user_id, second.id)
    assert [(v.id, v.title, v.status) for v in history] == [
        (second.id, "Second", "active"),
        (first.id, "First", "archived"),
    ]


async def test_a_replacement_archives_the_plan_and_starts_at_version_one(ada: _Athlete) -> None:
    first = await ada.confirm(await ada.change_draft(await ada.plan(), "adjust"))

    new = await ada.confirm(await ada.change_draft(first, "replace", "New"))

    assert (new.version, new.parent_plan_id, new.status) == (1, None, "active")
    assert [v.id for v in await ada.plans.history(ada.user_id, new.id)] == [new.id]
    [old, _] = await ada.plans.history(ada.user_id, first.id)
    assert old.status == "archived"


async def test_a_new_plan_beside_an_active_one_is_refused(ada: _Athlete) -> None:
    await ada.plan()
    draft = await ada.new_draft("Second")
    before = await ada.rows()

    with pytest.raises(ActivePlanExistsError):
        await ada.confirm(draft)

    assert await ada.rows() == before
    # Another sport has a plan of its own.
    assert (await ada.plan("Climb", "climbing")).status == "active"


async def test_a_resolved_draft_is_not_confirmed_or_discarded_again(ada: _Athlete) -> None:
    draft = await ada.new_draft()
    assert (await ada.plans.discard_draft(ada.user_id, draft.id)).status == "discarded"

    with pytest.raises(PlanDraftResolvedError):
        await ada.confirm(draft)
    with pytest.raises(PlanDraftResolvedError):
        await ada.plans.discard_draft(ada.user_id, draft.id)
    assert await ada.plans.active_plan(ada.user_id, "gym") is None


async def test_pause_resume_and_archive(ada: _Athlete) -> None:
    plan = await ada.plan()

    paused = await ada.plans.change_status(ada.user_id, plan.id, "pause", when=_LATER)
    assert paused.status == "paused"
    assert await ada.plans.active_plan(ada.user_id, "gym") is None
    # A paused plan can't be changed until it is resumed.
    draft = await ada.change_draft(plan, "adjust")
    with pytest.raises(InvalidPlanTransitionError):
        await ada.confirm(draft)

    resumed = await ada.plans.change_status(ada.user_id, plan.id, "resume", when=_LATER)
    assert resumed == plan
    done = _LATER + timedelta(days=1)
    archived = await ada.plans.change_status(ada.user_id, plan.id, "archive", when=done)
    assert (archived.status, archived.updated_at) == ("archived", done)
    with pytest.raises(InvalidPlanTransitionError):
        await ada.plans.change_status(ada.user_id, plan.id, "resume", when=done)


async def test_resume_is_refused_while_another_plan_is_active(ada: _Athlete) -> None:
    first = await ada.plan()
    await ada.plans.change_status(ada.user_id, first.id, "pause", when=_LATER)
    second = await ada.plan("Second")
    before = await ada.rows()

    with pytest.raises(ActivePlanExistsError):
        await ada.plans.change_status(ada.user_id, first.id, "resume", when=_LATER)

    assert await ada.rows() == before
    assert await ada.plans.active_plan(ada.user_id, "gym") == second


async def test_another_athletes_plan_and_draft_are_not_found(
    ada: _Athlete, db_session_factory: Factory
) -> None:
    bob = await _Athlete.create(db_session_factory)
    plan = await ada.plan()
    draft = await ada.change_draft(plan, "adjust")
    before = await ada.rows()

    for call in (
        bob.plans.get_draft(bob.user_id, draft.id),
        bob.plans.discard_draft(bob.user_id, draft.id),
        bob.confirm(draft),
    ):
        with pytest.raises(PlanDraftNotFoundError):
            await call
    for refused in (
        bob.plans.history(bob.user_id, plan.id),
        bob.plans.change_status(bob.user_id, plan.id, "archive", when=_LATER),
        bob.change_draft(plan, "replace"),
    ):
        with pytest.raises(PlanNotFoundError):
            await refused
    assert await bob.plans.active_plan(bob.user_id, "gym") is None
    assert await ada.rows() == before


async def test_a_draft_names_a_plan_in_its_own_sport(ada: _Athlete) -> None:
    plan = await ada.plan()
    with pytest.raises(PlanNotFoundError):
        await ada.change_draft(plan.model_copy(update={"sport_id": "climbing"}), "adjust")


async def test_deleting_a_planned_session_keeps_the_log(ada: _Athlete) -> None:
    planned = (await ada.plan()).sessions[0]
    log = uuid4()
    async with ada.factory() as db:
        await db.execute(
            text(
                "INSERT INTO training_sessions (id, user_id, sport_id, occurred_on, timezone, "
                "payload_version, payload, created_at, updated_at, plan_session_id) VALUES "
                "(:id, :user, 'gym', '2027-01-04', 'UTC', 1, '{}', now(), now(), :planned)"
            ),
            {"id": log, "user": ada.user_id, "planned": planned.id},
        )
        await db.execute(text("DELETE FROM plan_sessions WHERE id = :id"), {"id": planned.id})
        link = await db.execute(
            text("SELECT plan_session_id, user_id FROM training_sessions WHERE id = :id"),
            {"id": log},
        )
        assert link.one() == (None, ada.user_id)


class _Spent:
    def __init__(self, usd: str) -> None:
        self._usd = Decimal(usd)

    async def spent_between(self, start: datetime, end: datetime) -> Decimal:
        return self._usd


@pytest.mark.parametrize(
    ("spent", "credit_exhausted", "error"),
    [
        ("0.50", False, PlanDailyCapReachedError),
        ("0", True, PlanCreditExhaustedError),
        ("0", False, PlanTemporaryError),
    ],
    ids=["cap", "http-402", "failure"],
)
async def test_failed_generation_leaves_plans_and_drafts_unchanged(
    ada: _Athlete, spent: str, credit_exhausted: bool, error: type[Exception]
) -> None:
    plan = await ada.plan()
    await ada.change_draft(plan, "adjust")
    before = await ada.rows()
    clock = FixedClock()
    guard = PlanSpendGuard(
        spend=_Spent(spent),
        clock=clock,
        daily_cap_usd=Decimal("0.50"),
        athlete_limit=DailyLimit(limit=10, clock=clock),
    )

    async def generate() -> LlmGatewayResult[PlanDraft]:
        return LlmGatewayResult(
            output=None,
            friendly_error=None,
            outcome=LlmCallOutcome.ERROR,
            credit_exhausted=credit_exhausted,
        )

    with pytest.raises(error):
        await guard.run(ada.user_id, "Europe/Warsaw", generate)

    assert await ada.rows() == before


async def test_two_confirms_at_once_leave_one_active_plan() -> None:
    """Two tabs, each on its own connection, as two requests have."""
    engine = build_engine(str(Settings().database_url))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    ada = await _Athlete.create(factory)
    try:
        for drafts, refused in (
            ([await ada.new_draft("One"), await ada.new_draft("Two")], ActivePlanExistsError),
            (None, StalePlanDraftError),
        ):
            if drafts is None:
                active = await ada.plans.active_plan(ada.user_id, "gym")
                assert active is not None
                drafts = [await ada.change_draft(active, "adjust", title) for title in "AB"]
            results = await asyncio.gather(*map(ada.confirm, drafts), return_exceptions=True)
            [won] = [r for r in results if isinstance(r, TrainingPlan)]
            [lost] = [r for r in results if not isinstance(r, TrainingPlan)]
            assert isinstance(lost, refused)
            assert await ada.plans.active_plan(ada.user_id, "gym") == won
    finally:
        await SqlAlchemyUsersRepository(factory).delete(ada.user_id)
        await engine.dispose()
