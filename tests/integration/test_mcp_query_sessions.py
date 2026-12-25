"""`query_sessions` in process on PostgreSQL (ADR-0010, ticket #378): a Pydantic AI run reaches
the tool through the real `process_tool_call` hook with the user from deps, never sees another
user's sessions, stops before the call with no user, recovers from schema-invalid arguments,
and leaves no user ID or athlete text on any span (ADR-0018)."""

from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastmcp import Client
from opentelemetry import trace
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic_ai import Agent
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.instrumented import InstrumentationSettings
from pydantic_ai.models.test import TestModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.orm import GymExerciseEntryOrm, GymSetOrm, TrainingSessionOrm
from ai_trainer.adapters.telemetry import ScrubbingSpanExporter
from ai_trainer.adapters.training_session_repository import SqlAlchemyTrainingSessionRepository
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.application.training_history import TrainingHistory
from ai_trainer.domain.sports.registry import default_sport_registry
from ai_trainer.domain.training import SessionSummary
from ai_trainer.domain.users import NewUser, UserStatus
from ai_trainer.mcp.identity import USER_ID_META_KEY, MissingUserError
from ai_trainer.mcp.server import build_mcp_server
from ai_trainer.mcp.toolset import build_toolset
from tests.activity_support import STORES
from tests.mcp_support import no_exercise_tools

_AT = datetime(2026, 10, 20, 18, 0, tzinfo=UTC)
_ALICE_NOTE = "Left ring finger sore after the crimpy boulder"
_BOB_NOTE = "Bob's knee clicked on the lunges"


@dataclass(frozen=True)
class _Deps:
    user_id: UUID | None


async def _user(factory: Callable[[], AsyncSession], sub: str) -> UUID:
    user = await SqlAlchemyUsersRepository(factory).create(
        NewUser(
            sub=sub, email=f"{sub}@example.com", name=None, locale="en", status=UserStatus.ACTIVE
        )
    )
    return user.id


async def _session(
    factory: Callable[[], AsyncSession],
    user_id: UUID,
    day: date,
    notes: str,
    sport_id: str,
    *,
    payload: Any = None,
    payload_version: int = 1,
) -> UUID:
    session_id = uuid4()
    row = TrainingSessionOrm(
        id=session_id,
        user_id=user_id,
        sport_id=sport_id,
        occurred_on=day,
        timezone="Europe/Warsaw",
        duration_min=75,
        rpe=7,
        feeling="tired",
        notes=notes,
        payload={"sport": sport_id, "activities": []} if payload is None else payload,
        payload_version=payload_version,
        created_at=_AT,
        updated_at=_AT,
    )
    async with factory() as db:
        db.add(row)
        await db.commit()
    return session_id


@dataclass(frozen=True)
class _World:
    alice: UUID
    bob: UUID
    alices_session: UUID
    bobs_session: UUID
    history: _SpyHistory
    history_use_case: TrainingHistory


class _SpyHistory:
    """The real repository, recording each read so a test can prove no read happened."""

    def __init__(self, inner: SqlAlchemyTrainingSessionRepository) -> None:
        self._inner = inner
        self.reads: list[UUID] = []

    async def list_sessions(
        self,
        user_id: UUID,
        *,
        sport_id: str | None,
        since: date | None,
        until: date | None,
        limit: int,
    ) -> Sequence[SessionSummary]:
        self.reads.append(user_id)
        return await self._inner.list_sessions(
            user_id, sport_id=sport_id, since=since, until=until, limit=limit
        )


@pytest.fixture
async def world(db_session_factory: Callable[[], AsyncSession]) -> _World:
    alice = await _user(db_session_factory, f"mcp-alice-{uuid4()}")
    bob = await _user(db_session_factory, f"mcp-bob-{uuid4()}")
    alices = await _session(db_session_factory, alice, date(2026, 10, 19), _ALICE_NOTE, "climbing")
    bobs = await _session(db_session_factory, bob, date(2026, 10, 20), _BOB_NOTE, "gym")
    sessions = SqlAlchemyTrainingSessionRepository(db_session_factory, stores=STORES)
    spy = _SpyHistory(sessions)
    return _World(
        alice, bob, alices, bobs, spy, TrainingHistory(spy, default_sport_registry(), sessions)
    )


def _agent(world: _World, model: TestModel | FunctionModel) -> Agent[_Deps, str]:
    toolset = build_toolset(build_mcp_server(world.history_use_case, *no_exercise_tools()))
    return Agent(model, deps_type=_Deps, toolsets=[toolset])


def _tool_returns(messages: Sequence[ModelMessage]) -> list[ToolReturnPart]:
    return [
        part
        for message in messages
        if isinstance(message, ModelRequest)
        for part in message.parts
        # A validation retry is a `ToolReturnPart` with `outcome="retried"` (pydantic-ai 2.64+).
        if isinstance(part, ToolReturnPart) and part.outcome != "retried"
    ]


# --- AC1: the user ID reaches the tool through meta ----------------------------------------


async def test_agent_run_reaches_tool_with_user_from_deps(world: _World) -> None:
    agent = _agent(world, TestModel(call_tools=["query_sessions"]))

    result = await agent.run("What did I train?", deps=_Deps(world.alice))

    assert world.history.reads == [world.alice]
    (returned,) = _tool_returns(result.all_messages())
    assert str(world.alices_session) in str(returned.content)
    assert str(world.bobs_session) not in str(returned.content)


# --- AC2: tenancy ---------------------------------------------------------------------------


async def test_user_a_never_sees_user_b_sessions(world: _World) -> None:
    server = build_mcp_server(world.history_use_case, *no_exercise_tools())

    async with Client(server) as client:
        alices = await client.call_tool(
            "query_sessions", {"limit": 50}, meta={USER_ID_META_KEY: str(world.alice)}
        )
        bobs = await client.call_tool(
            "query_sessions", {"limit": 50}, meta={USER_ID_META_KEY: str(world.bob)}
        )

    assert str(world.alices_session) in str(alices.structured_content)
    assert str(world.bobs_session) not in str(alices.structured_content)
    assert _BOB_NOTE not in str(alices.structured_content)
    assert str(world.bobs_session) in str(bobs.structured_content)
    assert str(world.alices_session) not in str(bobs.structured_content)


# --- #665: each gym session's exercises -----------------------------------------------------


async def _entry(
    factory: Callable[[], AsyncSession],
    user_id: UUID,
    session_id: UUID,
    name: str,
    *reps: int,
) -> None:
    """A gym entry written as the backfill writes one (no source), with a set per `reps`."""
    entry_id = uuid4()
    async with factory() as db:
        position = 1 + len(
            (
                await db.scalars(
                    select(GymExerciseEntryOrm.id).where(
                        GymExerciseEntryOrm.session_id == session_id
                    )
                )
            ).all()
        )
        db.add(
            GymExerciseEntryOrm(
                id=entry_id,
                user_id=user_id,
                session_id=session_id,
                source_id=None,
                position=position,
                name_as_typed=name,
                measure="reps",
            )
        )
        await db.flush()
        db.add_all(
            GymSetOrm(user_id=user_id, entry_id=entry_id, set_no=number, reps=count)
            for number, count in enumerate(reps, start=1)
        )
        await db.commit()


async def _listed(world: _World, user_id: UUID) -> list[dict[str, Any]]:
    server = build_mcp_server(world.history_use_case, *no_exercise_tools())
    async with Client(server) as client:
        result = await client.call_tool(
            "query_sessions", {"limit": 50}, meta={USER_ID_META_KEY: str(user_id)}
        )
    assert result.structured_content is not None
    sessions: list[dict[str, Any]] = result.structured_content["data"]["sessions"]
    return sessions


async def test_climbing_session_has_no_exercises(world: _World) -> None:
    (climb,) = await _listed(world, world.alice)

    assert climb["id"] == str(world.alices_session)
    assert "exercises" not in climb
    assert "exercises_truncated" not in climb


async def test_exercises_are_the_callers_own(
    world: _World, db_session_factory: Callable[[], AsyncSession]
) -> None:
    alices_gym = await _session(
        db_session_factory, world.alice, date(2026, 10, 21), "push day", "gym"
    )
    await _entry(db_session_factory, world.alice, alices_gym, "Push-up", 15, 12)
    await _entry(db_session_factory, world.alice, alices_gym, "Plank")
    await _entry(db_session_factory, world.bob, world.bobs_session, "Lunge", 12)

    alices = await _listed(world, world.alice)
    bobs = await _listed(world, world.bob)

    gym, climb = alices
    assert gym["id"] == str(alices_gym)
    assert gym["exercises"] == ["Push-up: last set 12 reps", "Plank: last set: no numbers logged"]
    assert "exercises" not in climb
    assert "Lunge" not in str(alices)
    (bobs_gym,) = bobs
    assert bobs_gym["exercises"] == ["Lunge: last set 12 reps"]
    assert "Push-up" not in str(bobs)


# --- AC3: no user in deps stops the run before the call ----------------------------------


async def test_run_without_user_stops_before_the_call(world: _World) -> None:
    requests: list[int] = []

    def call_once(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        requests.append(len(messages))
        return ModelResponse(parts=[ToolCallPart("query_sessions", {})])

    agent = _agent(world, FunctionModel(call_once))

    with pytest.raises(MissingUserError):
        await agent.run("What did I train?", deps=_Deps(None))

    # One model request, no retry prompt back to the model, and the tool never read.
    assert requests == [1]
    assert world.history.reads == []


# --- AC4: schema-invalid arguments leave the run recoverable --------------------------------


async def test_schema_invalid_arguments_leave_the_run_recoverable(world: _World) -> None:
    def correct_itself(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        last = messages[-1]
        assert isinstance(last, ModelRequest)
        if len(messages) == 1:
            return ModelResponse(parts=[ToolCallPart("query_sessions", {"limit": 500})])
        if any(
            isinstance(part, ToolReturnPart) and part.outcome == "retried" for part in last.parts
        ):
            return ModelResponse(parts=[ToolCallPart("query_sessions", {"limit": 5})])
        return ModelResponse(parts=[TextPart("done")])

    agent = _agent(world, FunctionModel(correct_itself))

    result = await agent.run("What did I train?", deps=_Deps(world.alice))

    assert result.output == "done"
    assert world.history.reads == [world.alice]
    (returned,) = _tool_returns(result.all_messages())
    assert str(world.alices_session) in str(returned.content)


# --- AC5: no span carries the user ID or athlete text ---------------------------------------


@pytest.fixture
def spans(monkeypatch: pytest.MonkeyPatch) -> Iterator[InMemorySpanExporter]:
    """A provider wired as `main.py` wires it, behind `ScrubbingSpanExporter`. It is also made
    the global one for this test, so FastMCP's own spans, which `main.py` doesn't record
    today because it never sets a global provider, are checked too."""
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(ScrubbingSpanExporter(exporter)))
    monkeypatch.setattr(trace, "_TRACER_PROVIDER", provider)
    yield exporter
    provider.shutdown()


def _span_text(span: ReadableSpan) -> str:
    events = [(event.name, dict(event.attributes or {})) for event in span.events]
    return repr((span.name, dict(span.attributes or {}), events, span.status.description))


@pytest.mark.parametrize("deps_user", ["alice", None], ids=["with-user", "without-user"])
async def test_tool_call_spans_carry_no_user_id_or_athlete_text(
    world: _World, spans: InMemorySpanExporter, deps_user: str | None
) -> None:
    provider = trace.get_tracer_provider()
    assert isinstance(provider, TracerProvider)
    agent = _agent(world, TestModel(call_tools=["query_sessions"]))
    # As `main.py`'s `Agent.instrument_all`, without changing every other test's agents.
    agent.instrument = InstrumentationSettings(tracer_provider=provider, include_content=False)
    user = world.alice if deps_user else None

    try:
        await agent.run(f"How was my session? {_ALICE_NOTE}", deps=_Deps(user))
    except MissingUserError:
        assert user is None

    recorded = spans.get_finished_spans()
    scopes = {
        span.instrumentation_scope.name
        for span in recorded
        if span.instrumentation_scope is not None and "query_sessions" in span.name
    }
    # Pydantic AI's tool span always; FastMCP's and the MCP SDK's once the call is sent.
    assert scopes == ({"pydantic-ai", "fastmcp", "mcp-python-sdk"} if user else {"pydantic-ai"})
    forbidden = [str(world.alice), world.alice.hex, str(world.alices_session), _ALICE_NOTE]
    for span in recorded:
        text = _span_text(span)
        for value in forbidden:
            assert value not in text, (span.name, value)


# --- #941: cycling ride figures & page totals ------------------------------------------------


async def _page_data(
    world: _World,
    user_id: UUID,
    *,
    sport: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    server = build_mcp_server(world.history_use_case, *no_exercise_tools())
    args: dict[str, Any] = {"limit": limit}
    if sport is not None:
        args["sport"] = sport
    async with Client(server) as client:
        result = await client.call_tool(
            "query_sessions", args, meta={USER_ID_META_KEY: str(user_id)}
        )
    assert result.structured_content is not None
    assert result.structured_content["success"] is True
    data: dict[str, Any] = result.structured_content["data"]
    return data


async def test_query_sessions_returns_pre_table_cycling_rides_and_totals(
    world: _World, db_session_factory: Callable[[], AsyncSession]
) -> None:
    """AC 1: A ride saved before `cycling_rides` existed (payload only, no `cycling_rides` rows)
    returns its line and counts in `ride_totals`."""
    ride_1_id = await _session(
        db_session_factory,
        world.alice,
        date(2026, 10, 22),
        "hill loop",
        "cycling",
        payload={
            "sport": "cycling",
            "activities": [
                {
                    "distance": {"original": "42.5 km", "value": 42.5, "unit": "km", "km": 42.5},
                    "moving_time_min": 95,
                    "elevation": {"original": "650 m", "value": 650.0, "unit": "m", "m": 650},
                }
            ],
        },
        payload_version=1,
    )
    ride_2_id = await _session(
        db_session_factory,
        world.alice,
        date(2026, 10, 21),
        "flat spin",
        "cycling",
        payload={
            "sport": "cycling",
            "activities": [
                {
                    "distance": {"original": "20 km", "value": 20.0, "unit": "km", "km": 20.0},
                    "moving_time_min": 45,
                }
            ],
        },
        payload_version=1,
    )

    data = await _page_data(world, world.alice, sport="cycling")

    first, second = data["sessions"]
    assert first["id"] == str(ride_1_id)
    assert first["rides"] == ["42.5 km, 1 h 35 min, 650 m climbing"]
    assert "rides_truncated" not in first
    assert second["id"] == str(ride_2_id)
    assert second["rides"] == ["20 km, 45 min"]
    assert data["ride_totals"] == {
        "rides": 2,
        "distance": {"km": 62.5, "rides": 2},
        "moving_time": {"minutes": 140, "rides": 2},
        "climbing": {"m": 650, "rides": 1},
        "partial": False,
    }


async def test_query_sessions_marks_ride_totals_partial_when_truncated(
    world: _World, db_session_factory: Callable[[], AsyncSession]
) -> None:
    """AC 2: Totals are marked partial when the page is truncated."""
    await _session(
        db_session_factory,
        world.alice,
        date(2026, 10, 22),
        "newer ride",
        "cycling",
        payload={
            "sport": "cycling",
            "activities": [
                {"distance": {"original": "30 km", "value": 30.0, "unit": "km", "km": 30.0}}
            ],
        },
    )
    await _session(
        db_session_factory,
        world.alice,
        date(2026, 10, 21),
        "older ride",
        "cycling",
        payload={
            "sport": "cycling",
            "activities": [
                {"distance": {"original": "50 km", "value": 50.0, "unit": "km", "km": 50.0}}
            ],
        },
    )

    data = await _page_data(world, world.alice, sport="cycling", limit=1)

    assert data["truncated"] is True
    assert len(data["sessions"]) == 1
    assert data["ride_totals"] == {
        "rides": 1,
        "distance": {"km": 30.0, "rides": 1},
        "partial": True,
    }


async def test_query_sessions_gym_response_unchanged(
    world: _World, db_session_factory: Callable[[], AsyncSession]
) -> None:
    """AC 3: Gym sessions return exactly what they do today — no ride fields or `ride_totals`."""
    await _entry(db_session_factory, world.bob, world.bobs_session, "Squat", 5)

    data = await _page_data(world, world.bob, sport="gym")

    assert set(data.keys()) == {"sessions", "truncated"}
    assert "ride_totals" not in data
    (gym,) = data["sessions"]
    assert gym["exercises"] == ["Squat: last set 5 reps"]
    assert "rides" not in gym
    assert "rides_truncated" not in gym


async def test_query_sessions_omits_rides_for_unreadable_cycling_payload(
    world: _World, db_session_factory: Callable[[], AsyncSession]
) -> None:
    """AC 4: An unreadable cycling payload returns its session without ride figures,
    not an error."""
    valid_id = await _session(
        db_session_factory,
        world.alice,
        date(2026, 10, 22),
        "good ride",
        "cycling",
        payload={
            "sport": "cycling",
            "activities": [
                {"distance": {"original": "25 km", "value": 25.0, "unit": "km", "km": 25.0}}
            ],
        },
    )
    broken_id = await _session(
        db_session_factory,
        world.alice,
        date(2026, 10, 21),
        "bad payload ride",
        "cycling",
        payload={"sport": "cycling", "activities": [{"moving_time_min": -5}]},
        payload_version=1,
    )

    data = await _page_data(world, world.alice, sport="cycling")

    first, second = data["sessions"]
    assert first["id"] == str(valid_id)
    assert first["rides"] == ["25 km"]
    assert second["id"] == str(broken_id)
    assert "rides" not in second
    assert "rides_truncated" not in second
    assert data["ride_totals"] == {
        "rides": 1,
        "distance": {"km": 25.0, "rides": 1},
        "partial": False,
    }


async def test_query_sessions_excludes_other_athletes_rides_from_lines_and_totals(
    world: _World, db_session_factory: Callable[[], AsyncSession]
) -> None:
    """AC 5: Another athlete's rides never appear in lines or totals."""
    await _session(
        db_session_factory,
        world.alice,
        date(2026, 10, 22),
        "alice ride",
        "cycling",
        payload={
            "sport": "cycling",
            "activities": [
                {
                    "distance": {"original": "31 km", "value": 31.0, "unit": "km", "km": 31.0},
                    "moving_time_min": 60,
                }
            ],
        },
    )
    await _session(
        db_session_factory,
        world.bob,
        date(2026, 10, 22),
        "bob ride",
        "cycling",
        payload={
            "sport": "cycling",
            "activities": [
                {
                    "distance": {"original": "99 km", "value": 99.0, "unit": "km", "km": 99.0},
                    "moving_time_min": 180,
                }
            ],
        },
    )

    alice_data = await _page_data(world, world.alice, sport="cycling")
    bob_data = await _page_data(world, world.bob, sport="cycling")

    assert alice_data["sessions"][0]["rides"] == ["31 km, 1 h"]
    assert "99 km" not in str(alice_data)
    assert alice_data["ride_totals"] == {
        "rides": 1,
        "distance": {"km": 31.0, "rides": 1},
        "moving_time": {"minutes": 60, "rides": 1},
        "partial": False,
    }
    assert bob_data["sessions"][0]["rides"] == ["99 km, 3 h"]
    assert "31 km" not in str(bob_data)
    assert bob_data["ride_totals"] == {
        "rides": 1,
        "distance": {"km": 99.0, "rides": 1},
        "moving_time": {"minutes": 180, "rides": 1},
        "partial": False,
    }
