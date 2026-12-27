"""Unit tests for typed machine phrases in gym logs (PRD-0014 B49, ADR-0037, ticket #684)."""

from collections.abc import Collection, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

import httpx2
import pytest
from pydantic import JsonValue, ValidationError
from pydantic_ai import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from ai_trainer.adapters.machine_repository import SqlAlchemyMachineRepository
from ai_trainer.application.exercise_resolution import ResolutionLimits, ResolveExercises
from ai_trainer.application.reply import ReplyDone, start_reply
from ai_trainer.domain.chat import ChatRole
from ai_trainer.domain.conversation import Intent
from ai_trainer.domain.exercises import ExerciseCandidate, ExerciseLabel
from ai_trainer.domain.sports.gym.extraction import GymExtraction
from ai_trainer.domain.sports.gym.machines import MachineCandidate, MachineExercise
from ai_trainer.domain.sports.gym.payload import (
    GYM_PAYLOAD_VERSION,
    GymPayload,
    MachineNew,
)
from ai_trainer.domain.sports.registry import default_sport_registry
from ai_trainer.domain.training import SessionDraft, SessionSpan, StoredDraft
from ai_trainer.llm.conversation import build_prompt_registry
from ai_trainer.llm.extract import build_extract_deps
from ai_trainer.main import build_draft_settlers
from ai_trainer.settings import Settings
from tests.chat_support import (
    FROZEN_NOW,
    InMemoryChatRepository,
    InMemoryClarificationRepository,
    InMemoryDraftRepository,
    InMemoryProfile,
    InMemoryTrainingSessions,
    ScriptedConversation,
    reply_services,
)
from tests.ingestion_support import FrozenClock
from tests.picker_support import ScriptedPicker
from tests.unit.test_llm_gateway import FakeLlmCallsRepository

_PROMPTS_ROOT = Path(__file__).parents[2] / "src" / "ai_trainer" / "llm" / "prompts"
_LEG_PRESS_EX = ExerciseCandidate(id=uuid4(), name="Sled 45° Leg Press", equipment="sled machine")
_CHEST_PRESS_EX = ExerciseCandidate(id=uuid4(), name="Lever Chest Press", equipment="leverage")
_LIMITS = ResolutionLimits(
    near_match=0.75, candidate_floor=0.25, shortlist_size=4, machine_match_threshold=0.25
)


class _FakeNames:
    def __init__(self, aliases: Mapping[str, UUID] | None = None) -> None:
        self.aliases = dict(aliases or {})

    async def match_user_aliases(
        self, user_id: UUID, *, sport_id: str, names: Sequence[str], near: float
    ) -> Mapping[str, UUID]:
        return {name: self.aliases[name] for name in names if name in self.aliases}

    async def shortlist(
        self,
        user_id: UUID,
        *,
        sport_id: str,
        name: str,
        measure: str,
        floor: float,
        limit: int,
        equipment: Collection[str] | None = None,
    ) -> Sequence[ExerciseCandidate]:
        return (_LEG_PRESS_EX, _CHEST_PRESS_EX)[:limit]

    async def labels(
        self, user_id: UUID, *, named: Mapping[str, UUID], near: float
    ) -> Mapping[str, ExerciseLabel]:
        return {typed: ExerciseLabel(name=typed) for typed in named}


class _FakeMachines:
    def __init__(self, by_query: Mapping[str, Sequence[MachineCandidate]] | None = None) -> None:
        self.by_query = {k.casefold(): tuple(v) for k, v in (by_query or {}).items()}
        self.shortlisted: list[tuple[UUID, str, float, int]] = []

    async def shortlist(
        self, user_id: UUID, query: str, *, threshold: float, limit: int
    ) -> Sequence[MachineCandidate]:
        self.shortlisted.append((user_id, query, threshold, limit))
        return self.by_query.get(query.strip().casefold(), ())[:limit]

    async def get(self, user_id: UUID, machine_id: UUID) -> MachineCandidate | None:
        return None  # pragma: no cover -- not called by ResolveExercises

    async def label_set(self, user_id: UUID) -> frozenset[str]:
        return frozenset()  # pragma: no cover -- not called by ResolveExercises

    async def exercises_on_machine(
        self, user_id: UUID, machine_id: UUID
    ) -> Sequence[MachineExercise]:
        return ()  # pragma: no cover -- not called by ResolveExercises

    async def rename(
        self, user_id: UUID, machine_id: UUID, label: str, *, updated_at: datetime
    ) -> MachineCandidate:
        raise NotImplementedError  # pragma: no cover -- not called by ResolveExercises


def _machine(label: str, kind: str, *, brand: str | None = None) -> MachineCandidate:
    return MachineCandidate(id=uuid4(), label=label, kind=kind, brand=brand, model=None)


def _extraction(*activities: dict[str, Any]) -> GymExtraction:
    return GymExtraction.model_validate(
        {
            "occurred_on": FROZEN_NOW.date().isoformat(),
            "date_source": "assumed_today",
            "activities": list(activities),
        }
    )


async def _run_reply(
    *,
    extraction: GymExtraction,
    names: _FakeNames,
    machines: _FakeMachines | None,
    latest_session: SessionSpan | None = None,
) -> tuple[StoredDraft, ReplyDone, ScriptedConversation, ScriptedPicker]:
    user_id = uuid4()
    chat = InMemoryChatRepository()
    drafts = InMemoryDraftRepository()
    clarifications = InMemoryClarificationRepository()
    sessions = InMemoryTrainingSessions()
    if latest_session is not None:
        sessions.latest[(user_id, "gym")] = latest_session
        drafts.spans[latest_session.id] = latest_session
    conversation = ScriptedConversation(
        intents=[[Intent(kind="log_session", sport="gym")]],
        extractions=[extraction],
    )
    picker = ScriptedPicker()
    services = reply_services(
        chat,
        drafts=drafts,
        clarifications=clarifications,
        sessions=sessions,
        profile=InMemoryProfile({user_id: ["gym"]}),
        conversation=conversation,
        settlers={
            "gym": ResolveExercises(
                names,
                picker,
                question=conversation.exercise_question,
                limits=_LIMITS,
                machines=machines,
            )
        },
    )
    conversation_id = await chat.conversation_of(user_id)
    message = await chat.add(user_id, conversation_id, ChatRole.USER, "gym log", FROZEN_NOW)
    events = await start_reply(user_id, message.id, timezone="Europe/Warsaw", services=services)
    *_, done = [event async for event in events]
    assert isinstance(done, ReplyDone)
    [draft] = done.drafts
    return draft, done, conversation, picker


async def test_typed_machine_phrase_drafts_saved_machine() -> None:
    """AC 1: '3x10 60 leg press on the Technogym' with that machine saved drafts it with the
    machine and calls no model beyond the extraction itself."""
    technogym = _machine("Technogym leg press", "leg press", brand="Technogym")
    machines = _FakeMachines({"Technogym": [technogym]})
    extraction = _extraction(
        {
            "name": "leg press",
            "sets": 3,
            "reps": 10,
            "load": {"original": "60", "value": 60},
            "machine_phrase": "Technogym",
        }
    )

    draft, done, conversation, picker = await _run_reply(
        extraction=extraction,
        names=_FakeNames({"leg press": _LEG_PRESS_EX.id}),
        machines=machines,
    )

    assert done.clarifications == ()
    assert picker.asked == []
    assert len(conversation.extracted) == 1
    assert len(machines.shortlisted) == 1
    _, query, threshold, limit = machines.shortlisted[0]
    assert (query, threshold, limit) == ("Technogym", 0.25, _LIMITS.shortlist_size + 1)
    [entry] = GymPayload.model_validate(draft.draft.payload).activities
    assert entry.machine_id == technogym.id
    assert entry.machine_new is None
    assert entry.machine_phrase is None
    assert entry.exercise_id == _LEG_PRESS_EX.id


async def test_unmatched_machine_phrase_leaves_draft_without_machine_and_asks_nothing() -> None:
    """AC 2: a typed machine phrase matching no saved machine leaves the draft without one and
    asks nothing."""
    machines = _FakeMachines({})
    extraction = _extraction(
        {
            "name": "leg press",
            "sets": 3,
            "reps": 10,
            "load": {"original": "60", "value": 60},
            "machine_phrase": "Cybex",
        }
    )

    draft, done, _, _ = await _run_reply(
        extraction=extraction,
        names=_FakeNames({"leg press": _LEG_PRESS_EX.id}),
        machines=machines,
    )

    assert done.clarifications == ()
    [entry] = GymPayload.model_validate(draft.draft.payload).activities
    assert entry.machine_id is None
    assert entry.machine_new is None
    assert entry.machine_phrase is None


def _draft(payload: Mapping[str, JsonValue]) -> SessionDraft:
    return SessionDraft(
        occurred_on=FROZEN_NOW.date(),
        date_source="assumed_today",
        timezone="Europe/Warsaw",
        payload=dict(payload),
    )


@pytest.mark.parametrize(
    ("candidates", "exercise_name"),
    [
        (
            [
                _machine("Technogym Selection leg press", "leg press", brand="Technogym"),
                _machine("Technogym Pure leg press", "leg press", brand="Technogym"),
            ],
            "leg press",
        ),
        (
            [
                _machine("Technogym leg press", "leg press", brand="Technogym"),
                _machine("Technogym chest press", "chest press", brand="Technogym"),
            ],
            "squats",
        ),
        (
            [
                _machine("Technogym leg press", "leg press", brand="Technogym"),
                _machine("Technogym chest press", "chest press", brand="Technogym"),
            ],
            "press",
        ),
        (
            [
                _machine("Technogym leg press", "leg press", brand="Technogym"),
                _machine("Technogym chest press", "chest press", brand="Technogym"),
            ],
            "---",
        ),
    ],
    ids=["two-same-kind", "no-kind-match", "bare-press-no-guess", "punctuation-only-name"],
)
async def test_ambiguous_candidates_without_unique_kind_match_leave_machine_unset(
    candidates: list[MachineCandidate], exercise_name: str
) -> None:
    machines = _FakeMachines({"Technogym": candidates})
    resolver = ResolveExercises(
        _FakeNames({exercise_name: _LEG_PRESS_EX.id}),
        ScriptedPicker(),
        question=ScriptedConversation().exercise_question,
        limits=_LIMITS,
        machines=machines,
    )
    payload = _extraction(
        {"name": exercise_name, "sets": 3, "reps": 10, "machine_phrase": "Technogym"}
    ).to_payload()

    settled = await resolver.settle(uuid4(), _draft(payload.model_dump(mode="json")))

    [entry] = GymPayload.model_validate(settled.payload).activities
    assert entry.machine_id is None
    assert entry.machine_phrase is None


async def test_truncated_shortlist_page_leaves_machine_unset() -> None:
    """When more than `shortlist_size` machines match the phrase, the page is truncated so kind
    narrowing cannot prove uniqueness; leave `machine_id` unset instead of guessing."""
    candidates = [
        _machine("Technogym leg press", "leg press", brand="Technogym"),
        _machine("Technogym chest press", "chest press", brand="Technogym"),
        _machine("Technogym lat pulldown", "lat pulldown", brand="Technogym"),
        _machine("Technogym seated row", "seated row", brand="Technogym"),
        _machine("Technogym shoulder press", "shoulder press", brand="Technogym"),
    ]
    assert len(candidates) == _LIMITS.shortlist_size + 1
    machines = _FakeMachines({"Technogym": candidates})
    resolver = ResolveExercises(
        _FakeNames({"leg press": _LEG_PRESS_EX.id}),
        ScriptedPicker(),
        question=ScriptedConversation().exercise_question,
        limits=_LIMITS,
        machines=machines,
    )
    payload = _extraction(
        {"name": "leg press", "sets": 3, "reps": 10, "machine_phrase": "Technogym"}
    ).to_payload()

    settled = await resolver.settle(uuid4(), _draft(payload.model_dump(mode="json")))

    [entry] = GymPayload.model_validate(settled.payload).activities
    assert entry.machine_id is None
    assert entry.machine_phrase is None
    assert await resolver.next_question(uuid4(), settled) is None


async def test_multiple_trigram_candidates_links_unique_kind_match() -> None:
    """When trigram returns >1 candidates, narrowing by normalized candidate.kind against
    exercise.name_as_typed links a unique match and caches the shortlist per normalized phrase."""
    leg_press = _machine("Technogym leg press", "leg press", brand="Technogym")
    chest_press = _machine("Technogym chest press", "chest press", brand="Technogym")
    machines = _FakeMachines({"Technogym": [leg_press, chest_press]})
    resolver = ResolveExercises(
        _FakeNames({"leg press": _LEG_PRESS_EX.id, "seated chest press": _CHEST_PRESS_EX.id}),
        ScriptedPicker(),
        question=ScriptedConversation().exercise_question,
        limits=_LIMITS,
        machines=machines,
    )
    payload = _extraction(
        {"name": "leg press", "sets": 3, "reps": 10, "machine_phrase": "Technogym"},
        {"name": "seated chest press", "sets": 3, "reps": 12, "machine_phrase": "technogym"},
        {"name": "squat", "sets": 3, "reps": 8},
    ).to_payload()

    settled = await resolver.settle(uuid4(), _draft(payload.model_dump(mode="json")))

    first, second, third = GymPayload.model_validate(settled.payload).activities
    assert first.machine_id == leg_press.id
    assert second.machine_id == chest_press.id
    assert third.machine_id is None
    assert (first.machine_phrase, second.machine_phrase, third.machine_phrase) == (None, None, None)
    assert len(machines.shortlisted) == 1


def test_neighbouring_sets_on_different_machines_do_not_merge() -> None:
    diff_machines = _extraction(
        {
            "name": "leg press",
            "sets": 2,
            "reps": 10,
            "load": {"original": "60kg", "value": 60, "unit": "kg"},
            "machine_phrase": "Technogym",
        },
        {
            "name": "leg press",
            "sets": 2,
            "reps": 10,
            "load": {"original": "70kg", "value": 70, "unit": "kg"},
            "machine_phrase": "Cybex",
        },
    ).to_payload()
    one_with_machine = _extraction(
        {
            "name": "leg press",
            "sets": 2,
            "reps": 10,
            "load": {"original": "60kg", "value": 60, "unit": "kg"},
            "machine_phrase": "Technogym",
        },
        {
            "name": "leg press",
            "sets": 2,
            "reps": 10,
            "load": {"original": "70kg", "value": 70, "unit": "kg"},
        },
    ).to_payload()
    same_machine_case = _extraction(
        {
            "name": "leg press",
            "sets": 2,
            "reps": 10,
            "load": {"original": "60kg", "value": 60, "unit": "kg"},
            "machine_phrase": "Technogym",
        },
        {
            "name": "leg press",
            "sets": 2,
            "reps": 10,
            "load": {"original": "70kg", "value": 70, "unit": "kg"},
            "machine_phrase": "technogym",
        },
    ).to_payload()

    assert [e.machine_phrase for e in diff_machines.activities] == ["Technogym", "Cybex"]
    assert [e.machine_phrase for e in one_with_machine.activities] == ["Technogym", None]
    [merged] = same_machine_case.activities
    assert len(merged.sets) == 4
    assert merged.machine_phrase == "Technogym"


def test_blank_machine_phrase_normalizes_to_none() -> None:
    blank = _extraction(
        {"name": "leg press", "sets": 3, "reps": 10, "machine_phrase": ""},
        {"name": "squat", "sets": 3, "reps": 10, "machine_phrase": "   "},
        {"name": "chest press", "sets": 3, "reps": 10, "machine_phrase": "  Matrix  "},
    )

    assert [e.machine_phrase for e in blank.activities] == [None, None, "Matrix"]
    assert [e.machine_phrase for e in blank.to_payload().activities] == [None, None, "Matrix"]
    with pytest.raises(ValidationError):
        _extraction({"name": "leg press", "sets": 3, "machine_phrase": 123})


async def test_no_machine_phrase_skips_machine_lookup() -> None:
    """Without a machine_phrase (or when machine_id/machine_new is already present, or when
    machines=None), shortlist is skipped and any transient machine_phrase is cleared."""
    technogym = _machine("Technogym leg press", "leg press", brand="Technogym")
    machines = _FakeMachines({"Technogym": [technogym]})
    resolver = ResolveExercises(
        _FakeNames({"leg press": _LEG_PRESS_EX.id}),
        ScriptedPicker(),
        question=ScriptedConversation().exercise_question,
        limits=_LIMITS,
        machines=machines,
    )

    plain = _extraction({"name": "leg press", "sets": 3, "reps": 10}).to_payload()
    await resolver.settle(uuid4(), _draft(plain.model_dump(mode="json")))
    assert machines.shortlisted == []

    already_linked = GymPayload.model_validate(
        {
            "activities": [
                {
                    "exercise_id": str(_LEG_PRESS_EX.id),
                    "name_as_typed": "leg press",
                    "measure": "reps",
                    "sets": [{"reps": 10}],
                    "machine_id": str(technogym.id),
                    "machine_phrase": "Other",
                },
                {
                    "exercise_id": str(_CHEST_PRESS_EX.id),
                    "name_as_typed": "chest press",
                    "measure": "reps",
                    "sets": [{"reps": 10}],
                    "machine_new": MachineNew(
                        label="Matrix chest press", kind="chest press"
                    ).model_dump(mode="json"),
                    "machine_phrase": "Other",
                },
            ]
        }
    )
    settled_linked = await resolver.settle(uuid4(), _draft(already_linked.model_dump(mode="json")))
    assert machines.shortlisted == []
    first, second = GymPayload.model_validate(settled_linked.payload).activities
    assert first.machine_id == technogym.id
    assert first.machine_phrase is None
    assert second.machine_new is not None
    assert second.machine_phrase is None

    no_port_resolver = ResolveExercises(
        _FakeNames({"leg press": _LEG_PRESS_EX.id}),
        ScriptedPicker(),
        question=ScriptedConversation().exercise_question,
        limits=_LIMITS,
    )
    with_phrase = _extraction(
        {"name": "leg press", "sets": 3, "reps": 10, "machine_phrase": "Technogym"}
    ).to_payload()
    settled_no_port = await no_port_resolver.settle(
        uuid4(), _draft(with_phrase.model_dump(mode="json"))
    )
    [entry] = GymPayload.model_validate(settled_no_port.payload).activities
    assert entry.machine_id is None
    assert entry.machine_phrase is None


async def test_machine_phrase_resolves_when_already_settled_or_same_session_first() -> None:
    """_resolve_machine_phrases runs before the `not still_open` early return and regardless of
    `pick=False` (same-session question first)."""
    technogym = _machine("Technogym leg press", "leg press", brand="Technogym")
    machines = _FakeMachines({"Technogym": [technogym]})
    morning = SessionSpan(
        id=uuid4(),
        occurred_on=FROZEN_NOW.date(),
        first_logged_at=FROZEN_NOW.replace(hour=6),
        last_logged_at=FROZEN_NOW.replace(hour=7),
    )
    extraction = _extraction(
        {"name": "leg press", "sets": 3, "reps": 10, "machine_phrase": "Technogym"}
    )

    draft, done, _, picker = await _run_reply(
        extraction=extraction,
        names=_FakeNames({}),
        machines=machines,
        latest_session=morning,
    )

    assert len(done.clarifications) == 1
    assert picker.asked == []
    [entry] = GymPayload.model_validate(draft.draft.payload).activities
    assert entry.machine_id == technogym.id
    assert entry.machine_phrase is None

    resolver = ResolveExercises(
        _FakeNames({}),
        ScriptedPicker(),
        question=ScriptedConversation().exercise_question,
        limits=_LIMITS,
        machines=machines,
    )
    already_settled: dict[str, JsonValue] = {
        "activities": [
            {
                "exercise_id": str(_LEG_PRESS_EX.id),
                "name_as_typed": "leg press",
                "measure": "reps",
                "sets": [{"reps": 10}],
                "machine_phrase": "Technogym",
            }
        ]
    }
    settled = await resolver.settle(uuid4(), _draft(already_settled))
    [settled_entry] = GymPayload.model_validate(settled.payload).activities
    assert settled_entry.machine_id == technogym.id
    assert settled_entry.machine_phrase is None


def test_v9_payload_reads_unchanged_with_no_machine_phrase() -> None:
    assert GYM_PAYLOAD_VERSION == 10
    v9: dict[str, Any] = {
        "sport": "gym",
        "activities": [
            {
                "exercise_id": None,
                "keep_name": False,
                "jev_pick": False,
                "candidate_scores": {},
                "name_as_typed": "leg press",
                "measure": "load_reps",
                "per_side": False,
                "implements": None,
                "rir": None,
                "sets": [{"reps": 10}],
                "circuit": None,
                "rounds": None,
                "machine_id": None,
                "machine_new": None,
            }
        ],
    }

    payload = GymPayload.model_validate(v9)

    assert payload.activities[0].machine_phrase is None
    assert GymPayload.model_validate(payload.model_dump(mode="json")) == payload


async def test_prompt_v10_loads_and_parses_machine_phrase() -> None:
    registry = build_prompt_registry(_PROMPTS_ROOT, default_sport_registry())
    agent = registry.build_agent("gym.extract", 10)
    deps = build_extract_deps(
        message="3x10 60 leg press on the Technogym",
        history=[],
        now=FROZEN_NOW,
        timezone="Europe/Warsaw",
        history_turns=4,
    )

    instructions = registry.render_instructions("gym.extract", 10, deps)
    assert "machine_phrase" in instructions
    assert "Technogym" in instructions

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return ModelResponse(
            parts=[
                ToolCallPart(
                    info.output_tools[0].name,
                    {
                        "occurred_on": "2026-12-09",
                        "date_source": "assumed_today",
                        "activities": [
                            {
                                "name": "leg press",
                                "sets": 3,
                                "reps": 10,
                                "load": {"original": "60", "value": 60, "unit": None},
                                "machine_phrase": "Technogym",
                            }
                        ],
                    },
                )
            ]
        )

    result = await agent.run(
        "3x10 60 leg press on the Technogym", deps=deps, model=FunctionModel(respond)
    )
    assert isinstance(result.output, GymExtraction)
    assert result.output.activities[0].machine_phrase == "Technogym"


async def test_build_draft_settlers_wires_machine_repository_and_threshold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@localhost:5432/db")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-v1-test")
    monkeypatch.setenv("EVAL_JUDGE_MODEL", "test/judge-model")
    monkeypatch.setenv("MACHINE_MATCH_THRESHOLD", "0.33")
    settings = Settings(_env_file=None)

    async with httpx2.AsyncClient() as client:
        settlers = build_draft_settlers(
            settings,
            cast(Any, lambda: None),
            ScriptedConversation(),
            cast(Any, object()),
            sports=default_sport_registry(),
            calls_repository=FakeLlmCallsRepository(),
            http_client=client,
            clock=FrozenClock(),
            budget=None,
        )

    gym = settlers["gym"]
    assert isinstance(gym, ResolveExercises)
    assert isinstance(gym._machines, SqlAlchemyMachineRepository)
    assert gym._limits.machine_match_threshold == 0.33
