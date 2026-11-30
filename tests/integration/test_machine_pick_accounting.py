"""`machine_pick` on PostgreSQL (B48, ADR-0020 invariant 3, ADR-0037, ticket #679): Jev behind the
real decision gateway as a fake `DecisionModel`, so nothing leaves the machine. Each pick writes
one `llm_calls` row under the athlete with the set's ID and version and a NULL cost, a failure
included, and a failure falls back to "ask"."""

from collections.abc import Callable
from uuid import UUID, uuid4

import httpx2
import pytest
from pydantic import PostgresDsn, SecretStr
from pydantic_ai import models
from pydantic_ai.models.decision import (
    ChoiceAnswer,
    DecisionAnswer,
    DecisionModel,
    DecisionModelSettings,
    DecisionRequest,
    DecisionResponse,
)
from pydantic_ai.usage import RequestUsage
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.llm_calls_repository import SqlAlchemyLlmCallsRepository
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.domain.llm_calls import LlmCallOutcome
from ai_trainer.domain.sports.gym.machines import (
    MachineCandidate,
    MachineDescription,
    MachinePick,
    MachinePickOutcome,
)
from ai_trainer.domain.users import NewUser, UserStatus
from ai_trainer.llm.decision_gateway import OpenRouterDecisionGateway
from ai_trainer.llm.machine_pick import MACHINE_PICK_ID, MACHINE_PICK_VERSION, JevMachinePicker
from ai_trainer.settings import Settings

SessionFactory = Callable[[], AsyncSession]
_LEG_PRESS = MachineCandidate(
    id=uuid4(), label="Technogym leg press", kind="leg press", brand="Technogym", model=None
)
_CHEST_PRESS = MachineCandidate(
    id=uuid4(), label="Chest press", kind="chest press", brand="Life Fitness", model=None
)
_READING = MachineDescription(
    kind="leg press", brand="Technogym", model=None, description="Seated leg press."
)


class _Jev(DecisionModel[None]):
    """Picks the first machine surely, or fails as an upstream would."""

    max_choice_options = 255
    max_score_levels = 10

    def __init__(self, *, fail: bool = False) -> None:
        super().__init__()
        self._fail = fail
        self.states: list[object] = []

    @property
    def model_name(self) -> str:
        return "typesafe/jev-1.13"

    @property
    def system(self) -> str:
        return "fake"

    @property
    def base_url(self) -> str:
        return "https://jev.invalid"

    async def decide(
        self, request: DecisionRequest, model_settings: DecisionModelSettings
    ) -> DecisionResponse:
        self.states.append(request.state)
        if self._fail:
            raise RuntimeError("upstream is down")
        answers: dict[str, DecisionAnswer] = {
            "machine": ChoiceAnswer(
                choice="machine_1", confidence=0.96, probabilities={"machine_1": 0.96}
            )
        }
        return DecisionResponse(
            answers=answers, model_name=self.model_name, usage=RequestUsage(input_tokens=150)
        )


def _refuse(request: httpx2.Request) -> httpx2.Response:
    raise AssertionError(f"a test reached the network: {request.url}")


async def _athlete(factory: SessionFactory) -> UUID:
    user = await SqlAlchemyUsersRepository(factory).create(
        NewUser(
            sub=f"sub-{uuid4()}",
            email=f"zz-machine-pick-{uuid4()}@example.com",
            name=None,
            locale="en",
            status=UserStatus.ACTIVE,
        )
    )
    return user.id


async def _pick(
    factory: SessionFactory, athlete: UUID, jev: _Jev
) -> tuple[MachinePick, SqlAlchemyLlmCallsRepository]:
    calls = SqlAlchemyLlmCallsRepository(factory)
    settings = Settings(
        _env_file=None,
        database_url=PostgresDsn("postgresql+psycopg://u:p@localhost:5432/db"),
        openrouter_api_key=SecretStr("test-key"),
        eval_judge_model="test/judge-model",
    )
    async with httpx2.AsyncClient(transport=httpx2.MockTransport(_refuse)) as client:
        decisions = OpenRouterDecisionGateway(settings, calls, http_client=client)
        picker = JevMachinePicker(decisions, threshold=settings.machine_pick_threshold)
        with decisions.agent.override(model=jev):
            picked = await picker.pick(athlete, _READING, [_LEG_PRESS, _CHEST_PRESS])
    return picked, calls


@pytest.fixture
def _allow_fake_decisions(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(models, "ALLOW_MODEL_REQUESTS", True)


@pytest.mark.usefixtures("_allow_fake_decisions")
async def test_pick_writes_one_row_with_set_id_and_version(
    db_session_factory: SessionFactory,
) -> None:
    athlete = await _athlete(db_session_factory)
    jev = _Jev()

    picked, calls = await _pick(db_session_factory, athlete, jev)

    assert picked == MachinePick(outcome=MachinePickOutcome.MACHINE, machine=_LEG_PRESS)
    [row] = await calls.list_for_user(athlete)
    assert (row.user_id, row.template_id, row.template_version) == (
        athlete,
        MACHINE_PICK_ID,
        MACHINE_PICK_VERSION,
    )
    assert row.outcome is LlmCallOutcome.SUCCESS
    assert row.cost is None
    # Jev reads the reading's text only: no athlete or machine ID (ADR-0020 invariant 9).
    [state] = jev.states
    for identity in (athlete, _LEG_PRESS.id, _CHEST_PRESS.id):
        assert str(identity) not in str(state)


@pytest.mark.usefixtures("_allow_fake_decisions")
async def test_gateway_failure_asks_and_writes_one_row(db_session_factory: SessionFactory) -> None:
    """AC: a gateway failure falls back to "ask" and writes an `llm_calls` row."""
    athlete = await _athlete(db_session_factory)

    picked, calls = await _pick(db_session_factory, athlete, _Jev(fail=True))

    assert picked == MachinePick(outcome=MachinePickOutcome.ASK)
    [row] = await calls.list_for_user(athlete)
    assert (row.template_id, row.template_version) == (MACHINE_PICK_ID, MACHINE_PICK_VERSION)
    assert row.outcome is LlmCallOutcome.ERROR
    assert row.cost is None
