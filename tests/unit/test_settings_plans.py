"""Unit tests for Settings -> Training plans (PRD 0019 B11, F29; ADR-0043; #1085)."""

from collections.abc import Collection, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Literal, cast
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ai_trainer.application.plan_creation import (
    PlanCreation,
    PlanNotCreated,
    PlanPreview,
    PlanStep,
)
from ai_trainer.application.plan_generation import PlansNotSupportedError
from ai_trainer.application.plan_questions import PlanQuestion
from ai_trainer.application.venues import MyGyms
from ai_trainer.domain.clarification import (
    PLAN_PENDING,
    ChoiceOption,
    Clarification,
    PlanPurpose,
    UnknownOptionError,
)
from ai_trainer.domain.plan_inputs import (
    PlanAssumptionKey,
    PlanInputChanges,
    PlanInputs,
)
from ai_trainer.domain.plans import (
    ActivePlanExistsError,
    NewPlanDraft,
    PlanAction,
    PlanAssumptionsNotConfirmedError,
    PlanBase,
    PlanDraft,
    PlanDraftNotFoundError,
    PlanDraftResolvedError,
    PlanNotFoundError,
    PlanPhase,
    PlanProposal,
    PlanSession,
    PlanStatus,
    PlanVersion,
    ProposedSession,
    StoredPhase,
    TrainingPlan,
    next_status,
)
from ai_trainer.domain.sports.registry import default_sport_registry
from ai_trainer.domain.users import User, UserStatus
from ai_trainer.web.settings import build_settings_router
from ai_trainer.web.settings_plans import build_settings_plans_router
from ai_trainer.web.templating import build_templates
from tests.chat_support import sign_in_as
from tests.unit.test_external_connections import FakeConnections
from tests.unit.test_settings_route import FakeSports, FakeUsersRepository, NoGyms

_START = date(2027, 1, 4)  # Monday
_NOW = datetime(2027, 1, 5, 10, 0, tzinfo=UTC)  # Tuesday of Week 1


class _Clock:
    def now(self) -> datetime:
        return _NOW


def _make_user() -> User:
    return User(
        id=uuid4(),
        sub=f"sub-{uuid4()}",
        email="athlete@example.com",
        name="Kasia",
        locale="en",
        timezone="Europe/Warsaw",
        status=UserStatus.ACTIVE,
        onboarded_at=_NOW - timedelta(days=1),
        created_at=_NOW - timedelta(days=2),
    )


def _make_proposal(
    *,
    title: str = "First 8 weeks",
    weeks_count: int = 8,
    day_offsets: tuple[int, ...] = (0, 3),
    inputs: PlanInputs | None = None,
) -> PlanProposal:
    sessions = tuple(
        ProposedSession(
            week_number=week,
            scheduled_date=_START + timedelta(weeks=week - 1, days=offset),
            title=f"Session {idx + 1} W{week}",
            duration_min=45,
            effort_label="Steady",
            why_line="Builds base.",
            workout={"steps": [{"name": "Squat", "sets": 3}]},
        )
        for week in range(1, weeks_count + 1)
        for idx, offset in enumerate(day_offsets)
    )
    return PlanProposal(
        title=title,
        goal_text="Feel comfortable at the gym",
        weeks_count=weeks_count,
        start_date=_START,
        assumptions=("Access to basic gym machines",),
        why_summary="Balanced schedule.",
        phases=(
            PlanPhase(name="Learn", start_week=1, end_week=4, focus_summary="Technique"),
            PlanPhase(
                name="Build",
                start_week=5,
                end_week=weeks_count,
                focus_summary="Steady progression",
            ),
        ),
        sessions=sessions,
        inputs=inputs,
    )


def _make_plan(
    sport_id: str,
    *,
    title: str = "First 8 weeks",
    status: PlanStatus = "active",
    weeks_count: int = 8,
    day_offsets: tuple[int, ...] = (0, 3),
) -> TrainingPlan:
    prop = _make_proposal(title=title, weeks_count=weeks_count, day_offsets=day_offsets)
    phases = tuple(StoredPhase(id=uuid4(), **phase.model_dump()) for phase in prop.phases)
    sessions = tuple(
        PlanSession(
            id=uuid4(),
            phase_id=phases[prop.phase_index(s.week_number)].id,
            sport_id=sport_id,
            status="planned",
            difficulty_feedback=None,
            **s.model_dump(),
        )
        for s in prop.sessions
    )
    return TrainingPlan(
        id=uuid4(),
        sport_id=sport_id,
        status=status,
        version=1,
        parent_plan_id=None,
        title=prop.title,
        goal_text=prop.goal_text,
        goal_target_date=prop.goal_target_date,
        weeks_count=prop.weeks_count,
        start_date=prop.start_date,
        assumptions=prop.assumptions,
        why_summary=prop.why_summary,
        evidence_notes=prop.evidence_notes,
        created_at=_NOW - timedelta(days=1),
        updated_at=_NOW - timedelta(days=1),
        phases=phases,
        sessions=sessions,
    )


class _FakePlansRepo:
    def __init__(self, initial: dict[UUID, list[TrainingPlan]] | None = None) -> None:
        self._plans: dict[UUID, list[TrainingPlan]] = initial or {}
        self._drafts: dict[tuple[UUID, UUID], PlanDraft] = {}

    async def active_plan(self, user_id: UUID, sport_id: str) -> TrainingPlan | None:
        return next(
            (
                p
                for p in self._plans.get(user_id, [])
                if p.sport_id == sport_id and p.status == "active"
            ),
            None,
        )

    async def current_plans(self, user_id: UUID) -> list[TrainingPlan]:
        return [p for p in self._plans.get(user_id, []) if p.status in ("active", "paused")]

    async def save_draft(self, user_id: UUID, draft: NewPlanDraft, *, when: datetime) -> PlanDraft:
        saved = PlanDraft(
            id=uuid4(),
            sport_id=draft.sport_id,
            kind=draft.kind,
            base=draft.base,
            proposal=draft.proposal,
            diff_summary=draft.diff_summary,
            status="pending",
            created_at=when,
        )
        self._drafts[(user_id, saved.id)] = saved
        return saved

    async def get_draft(self, user_id: UUID, draft_id: UUID) -> PlanDraft:
        draft = self._drafts.get((user_id, draft_id))
        if draft is None:
            raise PlanDraftNotFoundError
        return draft

    async def discard_draft(self, user_id: UUID, draft_id: UUID) -> PlanDraft:
        draft = await self.get_draft(user_id, draft_id)
        if draft.status != "pending":
            raise PlanDraftResolvedError
        discarded = draft.model_copy(update={"status": "discarded"})
        self._drafts[(user_id, draft_id)] = discarded
        return discarded

    async def confirm_draft(self, user_id: UUID, draft_id: UUID, *, when: datetime) -> TrainingPlan:
        draft = await self.get_draft(user_id, draft_id)
        if draft.status != "pending":
            raise PlanDraftResolvedError
        plans = self._plans.setdefault(user_id, [])
        if draft.base is not None:
            for idx, existing in enumerate(plans):
                if existing.id == draft.base.plan_id:
                    plans[idx] = existing.model_copy(
                        update={"status": "archived", "updated_at": when}
                    )
        elif any(p.sport_id == draft.sport_id and p.status == "active" for p in plans):
            raise ActivePlanExistsError
        plan = _make_plan(
            draft.sport_id,
            title=draft.proposal.title,
            weeks_count=draft.proposal.weeks_count,
        )
        plans.append(plan)
        self._drafts[(user_id, draft_id)] = draft.model_copy(update={"status": "confirmed"})
        return plan

    async def history(self, user_id: UUID, plan_id: UUID) -> list[PlanVersion]:
        raise NotImplementedError

    async def change_status(
        self, user_id: UUID, plan_id: UUID, action: PlanAction, *, when: datetime
    ) -> TrainingPlan:
        plans = self._plans.get(user_id, [])
        for idx, existing in enumerate(plans):
            if existing.id == plan_id:
                after = next_status(action, existing.status)
                if after == "active" and any(
                    other.id != plan_id
                    and other.sport_id == existing.sport_id
                    and other.status == "active"
                    for other in plans
                ):
                    raise ActivePlanExistsError
                updated = existing.model_copy(update={"status": after, "updated_at": when})
                plans[idx] = updated
                return updated
        raise PlanNotFoundError


class _FakePlanCreation:
    def __init__(
        self,
        repo: _FakePlansRepo,
        *,
        start_step: PlanStep | None = None,
        answer_step: PlanStep | None = None,
        revise_step: PlanStep | None = None,
    ) -> None:
        self.repo = repo
        self.start_step = start_step
        self.answer_step = answer_step
        self.revise_step = revise_step
        self.raise_on_start: Exception | None = None
        self.raise_on_answer: Exception | None = None
        self.raise_on_revise: Exception | None = None
        self.calls: list[str] = []

    async def start(
        self,
        user: User,
        sport_id: str,
        *,
        text: str | None = None,
        inputs: PlanInputs | None = None,
        answering: PlanPurpose | None = None,
    ) -> PlanStep:
        self.calls.append(f"start:{sport_id}")
        if self.raise_on_start is not None:
            raise self.raise_on_start
        assert self.start_step is not None
        return self.start_step

    async def answer(
        self, user: User, inputs: PlanInputs, purpose: PlanPurpose, option_id: str
    ) -> PlanStep:
        self.calls.append(f"answer:{purpose}:{option_id}")
        if self.raise_on_answer is not None:
            raise self.raise_on_answer
        assert self.answer_step is not None
        return self.answer_step

    async def revise(self, user: User, draft_id: UUID, changes: PlanInputChanges) -> PlanStep:
        self.calls.append(f"revise:{draft_id}")
        if self.raise_on_revise is not None:
            raise self.raise_on_revise
        assert self.revise_step is not None
        return self.revise_step

    async def confirm(
        self, user: User, draft_id: UUID, accepted: Collection[PlanAssumptionKey]
    ) -> TrainingPlan:
        self.calls.append(f"confirm:{draft_id}")
        draft = await self.repo.get_draft(user.id, draft_id)
        assert draft.proposal.inputs is not None
        expected = {
            a.key
            for a in draft.proposal.inputs.assumptions(
                weeks_count=draft.proposal.weeks_count,
                start_date=draft.proposal.start_date,
            )
        }
        if set(accepted) != expected:
            raise PlanAssumptionsNotConfirmedError
        return await self.repo.confirm_draft(user.id, draft_id, when=_NOW)


def _client(
    user: User,
    *,
    sports: Sequence[str],
    repo: _FakePlansRepo,
    creation: _FakePlanCreation,
) -> TestClient:
    app = FastAPI()
    templates = build_templates()
    registry = default_sport_registry()
    clock = _Clock()
    profile = FakeSports(*sports)
    app.include_router(
        build_settings_router(
            templates,
            users=FakeUsersRepository(user),
            profile=profile,
            connections=FakeConnections(),
            sync_window_days=14,
            gyms=MyGyms(NoGyms(), clock),
            plans=repo,
            sports=registry,
            clock=clock,
        )
    )
    app.include_router(
        build_settings_plans_router(
            templates,
            profile=profile,
            plans=repo,
            creation=cast(PlanCreation, creation),
            sports=registry,
            clock=clock,
        )
    )
    sign_in_as(app, user)
    return TestClient(app)


def test_settings_displays_active_paused_and_no_plan_sports() -> None:
    """AC 1: Settings displays each sport's current plan state matching the #1076 mock."""
    user = _make_user()
    gym_plan = _make_plan("gym", title="First 8 weeks", status="active", day_offsets=(0, 3))
    climb_plan = _make_plan(
        "climbing", title="Easy technique", status="paused", weeks_count=6, day_offsets=(1, 6)
    )
    repo = _FakePlansRepo({user.id: [gym_plan, climb_plan]})
    creation = _FakePlanCreation(repo)
    client = _client(user, sports=("gym", "climbing", "cycling"), repo=repo, creation=creation)

    response = client.get("/settings")

    assert response.status_code == 200
    html = response.text
    assert "Training plans" in html
    assert "First 8 weeks" in html
    assert "Active · Mon &amp; Thu · Week 1 of 8" in html
    assert "Easy technique" in html
    assert "Paused · won&#39;t show in Today" in html or "Paused · won't show in Today" in html
    assert "Cycling" in html
    assert "No active plan" in html
    assert "Create a plan" in html
    assert "Pause" in html
    assert "Resume" in html
    assert "Replace" in html
    assert "Archive" in html
    assert "mat-content" in html
    assert "lg-tinted" in html
    assert "lg-clear" in html
    assert "lg-ghost" in html
    assert "lg-quiet" in html
    assert "past workout logs stay safe" in html.lower()
    assert creation.calls == []


def test_pause_resume_and_archive_run_with_zero_llm_calls() -> None:
    """AC 2: Pause, Resume, and Archive work with zero LLM calls and enforce tenancy (404)."""
    alice = _make_user()
    bob = _make_user()
    alice_plan = _make_plan("gym", title="First 8 weeks", status="active")
    bob_plan = _make_plan("gym", title="Bob Secret", status="active")
    repo = _FakePlansRepo({alice.id: [alice_plan], bob.id: [bob_plan]})
    creation = _FakePlanCreation(repo)
    client = _client(alice, sports=("gym",), repo=repo, creation=creation)

    # Tenancy: Alice cannot pause, resume, or archive Bob's plan.
    for action in ("pause", "resume", "archive"):
        denied = client.post(f"/settings/plans/{bob_plan.id}/{action}")
        assert denied.status_code == 404

    paused = client.post(f"/settings/plans/{alice_plan.id}/pause")
    assert paused.status_code == 200
    assert "Resume" in paused.text
    assert "Paused" in paused.text

    resumed = client.post(f"/settings/plans/{alice_plan.id}/resume")
    assert resumed.status_code == 200
    assert "Pause" in resumed.text
    assert "Active" in resumed.text

    archived = client.post(f"/settings/plans/{alice_plan.id}/archive")
    assert archived.status_code == 200
    assert "No active plan" in archived.text

    # Zero LLM calls across all deterministic transitions.
    assert creation.calls == []


async def test_create_and_replace_route_through_shared_preview_and_confirm() -> None:
    """AC 3: Create and Replace go through shared PlanQuestion -> PlanPreview -> Confirm."""
    user = _make_user()
    repo = _FakePlansRepo({user.id: []})
    inputs_missing = PlanInputs(
        sport_id="gym", level="new", sessions_per_week=2, session_minutes=45
    )
    inputs_ready = inputs_missing.model_copy(update={"goal_text": "Feel comfortable at the gym"})
    draft = await repo.save_draft(
        user.id,
        NewPlanDraft(
            sport_id="gym",
            kind="create",
            proposal=_make_proposal(title="Your first 8 weeks at the gym", inputs=inputs_ready),
        ),
        when=_NOW,
    )
    assumptions = inputs_ready.assumptions(weeks_count=8, start_date=_START)
    question = PlanQuestion(
        clarification=Clarification(
            question="What is your main goal?",
            options=(
                ChoiceOption(
                    id="comfort",
                    copy_key="plan_goal",
                    params={"value": "Feel comfortable at the gym"},
                ),
            ),
            pending=PLAN_PENDING,
            sport="gym",
            context=inputs_missing.model_dump(mode="json"),
        ),
        purpose="plan_goal",
        default_option_id="comfort",
        inputs=inputs_missing,
    )
    preview = PlanPreview(draft=draft, assumptions=assumptions, replaces=None)
    creation = _FakePlanCreation(repo, start_step=question, answer_step=preview)
    client = _client(user, sports=("gym",), repo=repo, creation=creation)

    step1 = client.post("/settings/plans/create", data={"sport_id": "gym"})
    assert step1.status_code == 200
    assert "What is your main goal?" in step1.text
    assert "comfort" in step1.text

    step2 = client.post(
        "/settings/plans/answer",
        data={
            "inputs_json": inputs_missing.model_dump_json(),
            "purpose": "plan_goal",
            "option_id": "comfort",
        },
    )
    assert step2.status_code == 200
    assert "Your first 8 weeks at the gym" in step2.text
    assert "Use this plan" in step2.text

    # Confirming without accepting every assumption is refused (422) and keeps preview open.
    unaccepted = client.post(f"/settings/plans/drafts/{draft.id}/confirm", data={})
    assert unaccepted.status_code == 422
    assert "Your first 8 weeks at the gym" in unaccepted.text

    # Accepting every shown assumption confirms the plan.
    confirmed = client.post(
        f"/settings/plans/drafts/{draft.id}/confirm",
        data={"accepted": [a.key for a in assumptions]},
    )
    assert confirmed.status_code == 200
    assert "Your first 8 weeks at the gym" in confirmed.text
    assert "Active" in confirmed.text

    # Replace names the active plan being replaced and confirms past logs stay safe.
    active = await repo.active_plan(user.id, "gym")
    assert active is not None
    replace_draft = await repo.save_draft(
        user.id,
        NewPlanDraft(
            sport_id="gym",
            kind="replace",
            base=PlanBase(plan_id=active.id, version=active.version),
            proposal=_make_proposal(title="Strength 8 weeks", inputs=inputs_ready),
        ),
        when=_NOW,
    )
    replace_preview = PlanPreview(draft=replace_draft, assumptions=assumptions, replaces=active)
    creation.start_step = replace_preview
    creation.revise_step = replace_preview

    replaced_step = client.post("/settings/plans/create", data={"sport_id": "gym"})
    assert replaced_step.status_code == 200
    assert "Replaces your active" in replaced_step.text
    assert active.title in replaced_step.text
    assert "Your past workout logs stay safe" in replaced_step.text
    assert "Replace with this plan" in replaced_step.text

    # Revise and Discard work through the flow.
    revised = client.post(
        f"/settings/plans/drafts/{replace_draft.id}/revise",
        data={"limits": "Mild knee soreness"},
    )
    assert revised.status_code == 200
    assert f"revise:{replace_draft.id}" in creation.calls

    discarded = client.post(f"/settings/plans/drafts/{replace_draft.id}/discard")
    assert discarded.status_code == 200
    assert (await repo.get_draft(user.id, replace_draft.id)).status == "discarded"


@pytest.mark.parametrize(
    ("code", "expected_snippet"),
    [
        ("daily_cap_reached", "Daily AI limit reached"),
        ("provider_credit_exhausted", "We saved your choices"),
        ("temporary_error", "We saved your choices"),
    ],
    ids=["daily_cap", "http_402", "temporary_error"],
)
def test_spend_cap_and_402_show_recovery_while_pause_resume_archive_still_work(
    code: Literal["daily_cap_reached", "provider_credit_exhausted", "temporary_error"],
    expected_snippet: str,
) -> None:
    """AC 3: Spend cap, HTTP 402, and temporary error preserve inputs while deterministic actions
    remain available at $0."""
    user = _make_user()
    active = _make_plan("gym", title="First 8 weeks", status="active")
    repo = _FakePlansRepo({user.id: [active]})
    saved_inputs = PlanInputs(
        sport_id="gym",
        goal_text="Get stronger",
        level="new",
        sessions_per_week=2,
        session_minutes=45,
    )
    creation = _FakePlanCreation(
        repo,
        start_step=PlanNotCreated(
            code=code,
            scope="app" if code == "daily_cap_reached" else None,
            inputs=saved_inputs,
        ),
    )
    client = _client(user, sports=("gym",), repo=repo, creation=creation)

    failed = client.post("/settings/plans/create", data={"sport_id": "gym"})
    assert failed.status_code == 200
    assert expected_snippet in failed.text
    assert "Get stronger" in failed.text  # preserved inside inputs_json for retry

    # Deterministic Pause still works at $0 while AI creation is unavailable.
    calls_before = len(creation.calls)
    paused = client.post(f"/settings/plans/{active.id}/pause")
    assert paused.status_code == 200
    assert "Paused" in paused.text
    assert len(creation.calls) == calls_before


def test_create_and_answer_handle_typed_fallback_and_validation_errors() -> None:
    user = _make_user()
    repo = _FakePlansRepo({user.id: []})
    saved_inputs = PlanInputs(
        sport_id="gym",
        goal_text="Get stronger",
        level="new",
        sessions_per_week=2,
        session_minutes=45,
    )
    creation = _FakePlanCreation(
        repo, start_step=PlanNotCreated(code="temporary_error", inputs=saved_inputs)
    )
    client = _client(user, sports=("gym", "cycling"), repo=repo, creation=creation)

    assert client.post("/settings/plans/create", data={}).status_code == 422
    assert (
        client.post(
            "/settings/plans/create", data={"sport_id": "gym", "inputs_json": "{not-json"}
        ).status_code
        == 422
    )

    creation.raise_on_start = PlansNotSupportedError("cycling")
    unsupported = client.post("/settings/plans/create", data={"sport_id": "cycling"})
    assert unsupported.status_code == 422
    assert "aren't available for this sport yet" in unsupported.text

    creation.raise_on_start = None
    assert client.post("/settings/plans/answer", data={"purpose": "plan_goal"}).status_code == 422

    # Typed fallback (no option_id) routes through creation.start.
    typed = client.post(
        "/settings/plans/answer",
        data={
            "inputs_json": saved_inputs.model_dump_json(),
            "purpose": "plan_goal",
            "text": "Build strength",
        },
    )
    assert typed.status_code == 200

    creation.raise_on_answer = UnknownOptionError(["bogus"])
    bad_opt = client.post(
        "/settings/plans/answer",
        data={
            "inputs_json": saved_inputs.model_dump_json(),
            "purpose": "plan_goal",
            "option_id": "bogus",
        },
    )
    assert bad_opt.status_code == 422


async def test_revise_confirm_and_discard_handle_full_fields_and_domain_errors() -> None:
    user = _make_user()
    repo = _FakePlansRepo({user.id: []})
    saved_inputs = PlanInputs(
        sport_id="gym",
        goal_text="Get stronger",
        level="new",
        sessions_per_week=2,
        session_minutes=45,
    )
    draft = await repo.save_draft(
        user.id,
        NewPlanDraft(
            sport_id="gym",
            kind="create",
            proposal=_make_proposal(title="Starter", inputs=saved_inputs),
        ),
        when=_NOW,
    )
    preview = PlanPreview(
        draft=draft,
        assumptions=saved_inputs.assumptions(weeks_count=8, start_date=_START),
        replaces=None,
    )
    creation = _FakePlanCreation(repo, revise_step=preview)
    client = _client(user, sports=("gym",), repo=repo, creation=creation)

    # Revise with all assumption fields populated.
    revised = client.post(
        f"/settings/plans/drafts/{draft.id}/revise",
        data={
            "limits": "None",
            "equipment": "Dumbbells",
            "weeks_count": "6",
            "start_date": "2027-01-11",
        },
    )
    assert revised.status_code == 200

    # Malformed weeks_count returns 422.
    bad_weeks = client.post(
        f"/settings/plans/drafts/{draft.id}/revise", data={"weeks_count": "not-an-int"}
    )
    assert bad_weeks.status_code == 422

    # Unknown draft returns 404 on revise, confirm, and discard.
    missing = uuid4()
    creation.raise_on_revise = PlanDraftNotFoundError()
    assert client.post(f"/settings/plans/drafts/{missing}/revise", data={}).status_code == 404
    assert client.post(f"/settings/plans/drafts/{missing}/confirm", data={}).status_code == 404
    assert client.post(f"/settings/plans/drafts/{missing}/discard").status_code == 404


def test_paused_plan_hides_replace_and_coexists_with_active_plan() -> None:
    """Paused rows offer Resume and Archive only (ADR-0043: only active plans can be replaced),
    and multiple current plans for the same sport all remain visible in Settings."""
    user = _make_user()
    paused_only = _make_plan("gym", title="Paused Gym", status="paused")
    repo = _FakePlansRepo({user.id: [paused_only]})
    client = _client(user, sports=("gym",), repo=repo, creation=_FakePlanCreation(repo))

    html = client.get("/settings").text
    assert "Paused Gym" in html
    assert "Resume" in html
    assert "Archive" in html
    assert ">Replace<" not in html

    # When both an active and a paused plan exist for the same sport, both render.
    active = _make_plan("gym", title="Active Gym", status="active")
    repo_both = _FakePlansRepo({user.id: [active, paused_only]})
    client_both = _client(
        user, sports=("gym",), repo=repo_both, creation=_FakePlanCreation(repo_both)
    )
    html_both = client_both.get("/settings").text
    assert "Active Gym" in html_both
    assert "Paused Gym" in html_both
    assert ">Replace<" in html_both


def test_domain_error_matches_exception_subclasses() -> None:
    """Subclassing a mapped domain error still resolves via isinstance rather than KeyError."""

    class _CustomNotFoundError(PlanDraftNotFoundError):
        pass

    user = _make_user()
    repo = _FakePlansRepo({user.id: []})
    creation = _FakePlanCreation(repo)
    creation.raise_on_revise = _CustomNotFoundError()
    client = _client(user, sports=("gym",), repo=repo, creation=creation)

    resp = client.post(f"/settings/plans/drafts/{uuid4()}/revise", data={})
    assert resp.status_code == 404


def test_confirm_assumptions_race_with_deleted_draft_returns_404() -> None:
    """If confirm raises PlanAssumptionsNotConfirmedError and the draft vanished concurrently,
    the route returns a friendly 404 instead of an unhandled 500."""

    class _RaceCreation(_FakePlanCreation):
        async def confirm(
            self, user: User, draft_id: UUID, accepted: Collection[PlanAssumptionKey]
        ) -> TrainingPlan:
            raise PlanAssumptionsNotConfirmedError

    user = _make_user()
    repo = _FakePlansRepo({user.id: []})
    client = _client(user, sports=("gym",), repo=repo, creation=_RaceCreation(repo))

    resp = client.post(f"/settings/plans/drafts/{uuid4()}/confirm", data={})
    assert resp.status_code == 404
    assert "could not be found" in resp.text
