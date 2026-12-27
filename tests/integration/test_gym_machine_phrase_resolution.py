"""Typed machine phrase matching on PostgreSQL (PRD-0014 B49, ADR-0037, ticket #684): trigram
matching against `athlete_machines.match_text`, deterministic kind disambiguation when multiple
machines match, tenancy isolation, and asserting nothing is written before confirm."""

from collections.abc import Callable, Sequence
from datetime import date
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.exercise_repository import SqlAlchemyExerciseRepository, custom_row
from ai_trainer.adapters.machine_repository import SqlAlchemyMachineRepository
from ai_trainer.adapters.orm import AthleteMachineOrm, ExerciseAliasOrm
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.application.exercise_resolution import ResolutionLimits, ResolveExercises
from ai_trainer.application.ports.conversation import FixedReply
from ai_trainer.domain.exercises import ExerciseCandidate, ExercisePick
from ai_trainer.domain.sports.gym.extraction import GymExtraction
from ai_trainer.domain.sports.gym.payload import GymPayload
from ai_trainer.domain.training import SessionDraft
from ai_trainer.domain.users import NewUser, UserStatus
from ai_trainer.settings_values import MachinePickSettings
from tests.chat_support import EXERCISE_QUESTION_TEMPLATE, EXERCISE_QUESTION_TEXT

SessionFactory = Callable[[], AsyncSession]
_LIMITS = ResolutionLimits(
    near_match=0.75,
    candidate_floor=0.25,
    shortlist_size=4,
    machine_match_threshold=MachinePickSettings().machine_match_threshold,
)


class _NoCallExercisePicker:
    decision_id = "exercise_shortlist"
    decision_version = 1

    def __init__(self) -> None:
        self.calls: list[tuple[UUID, str]] = []

    async def pick(
        self, user_id: UUID, name: str, candidates: Sequence[ExerciseCandidate]
    ) -> ExercisePick:
        self.calls.append((user_id, name))
        return ExercisePick()


async def _user(factory: SessionFactory, sub: str) -> UUID:
    user = await SqlAlchemyUsersRepository(factory).create(
        NewUser(
            sub=f"{sub}-{uuid4().hex[:8]}",
            email=f"{sub}-{uuid4().hex[:8]}@example.com",
            name=None,
            locale="en",
            status=UserStatus.ACTIVE,
        )
    )
    return user.id


async def _add_machine(
    factory: SessionFactory,
    user_id: UUID,
    *,
    label: str,
    kind: str,
    brand: str | None = None,
    model: str | None = None,
) -> UUID:
    machine_id = uuid4()
    async with factory() as db:
        db.add(
            AthleteMachineOrm(
                id=machine_id,
                user_id=user_id,
                label=label,
                kind=kind,
                brand=brand,
                model=model,
            )
        )
        await db.commit()
    return machine_id


async def _add_alias(factory: SessionFactory, user_id: UUID, *, name: str) -> UUID:
    exercise = custom_row(user_id, sport_id="gym", name=name, measure="load_reps")
    async with factory() as db:
        db.add(exercise)
        await db.flush()
        exercise_id = exercise.id
        db.add(ExerciseAliasOrm(id=uuid4(), exercise_id=exercise_id, user_id=user_id, alias=name))
        await db.commit()
    return exercise_id


async def _table_counts(factory: SessionFactory, user_id: UUID) -> dict[str, int]:
    async with factory() as db:
        counts: dict[str, int] = {}
        for table in ("athlete_machines", "session_drafts", "gym_exercise_entries"):
            val = await db.execute(
                text(f"SELECT count(*) FROM {table} WHERE user_id = :uid"), {"uid": user_id}
            )
            counts[table] = int(val.scalar_one())
        return counts


def _resolver(factory: SessionFactory, picker: _NoCallExercisePicker) -> ResolveExercises:
    return ResolveExercises(
        SqlAlchemyExerciseRepository(factory),
        picker,
        question=lambda: FixedReply(
            text=EXERCISE_QUESTION_TEXT, template=EXERCISE_QUESTION_TEMPLATE
        ),
        limits=_LIMITS,
        machines=SqlAlchemyMachineRepository(factory),
    )


def _draft_payload(name: str, *, machine_phrase: str | None) -> GymPayload:
    return GymExtraction.model_validate(
        {
            "occurred_on": "2026-12-09",
            "date_source": "assumed_today",
            "activities": [
                {
                    "name": name,
                    "sets": 3,
                    "reps": 10,
                    "load": {"original": "60", "value": 60},
                    "machine_phrase": machine_phrase,
                }
            ],
        }
    ).to_payload()


async def test_typed_machine_phrase_matches_saved_machine_via_trigram(
    db_session_factory: SessionFactory,
) -> None:
    """AC 1: '3x10 60 leg press on the Technogym' with that machine saved links it via pg_trgm,
    respects tenancy, makes no model call, and writes nothing before confirm."""
    owner = await _user(db_session_factory, "phrase-owner")
    other = await _user(db_session_factory, "phrase-other")
    exercise_id = await _add_alias(db_session_factory, owner, name="leg press")
    other_exercise_id = await _add_alias(db_session_factory, other, name="leg press")
    machine_id = await _add_machine(
        db_session_factory,
        owner,
        label="Technogym leg press",
        kind="leg press",
        brand="Technogym",
        model="Selection 900",
    )
    before = await _table_counts(db_session_factory, owner)
    picker = _NoCallExercisePicker()
    resolver = _resolver(db_session_factory, picker)
    draft = SessionDraft(
        occurred_on=date(2026, 10, 2),
        date_source="assumed_today",
        timezone="Europe/Warsaw",
        payload=_draft_payload("leg press", machine_phrase="Technogym").model_dump(mode="json"),
    )

    settled_owner = await resolver.settle(owner, draft)
    settled_other = await resolver.settle(other, draft)

    [entry_owner] = GymPayload.model_validate(settled_owner.payload).activities
    assert entry_owner.machine_id == machine_id
    assert entry_owner.machine_new is None
    assert entry_owner.machine_phrase is None
    assert entry_owner.exercise_id == exercise_id
    assert await resolver.next_question(owner, settled_owner) is None

    # Another athlete never sees or matches the owner's saved machine.
    [entry_other] = GymPayload.model_validate(settled_other.payload).activities
    assert entry_other.machine_id is None
    assert entry_other.machine_phrase is None
    assert entry_other.exercise_id == other_exercise_id
    assert picker.calls == []
    assert await _table_counts(db_session_factory, owner) == before


async def test_unmatched_machine_phrase_returns_no_machine_via_trigram(
    db_session_factory: SessionFactory,
) -> None:
    """AC 2: a phrase matching no saved machine leaves the draft without one and asks nothing."""
    user_id = await _user(db_session_factory, "phrase-miss")
    await _add_alias(db_session_factory, user_id, name="leg press")
    await _add_machine(
        db_session_factory,
        user_id,
        label="Technogym leg press",
        kind="leg press",
        brand="Technogym",
    )
    before = await _table_counts(db_session_factory, user_id)
    picker = _NoCallExercisePicker()
    resolver = _resolver(db_session_factory, picker)
    draft = SessionDraft(
        occurred_on=date(2026, 10, 2),
        date_source="assumed_today",
        timezone="Europe/Warsaw",
        payload=_draft_payload("leg press", machine_phrase="Cybex").model_dump(mode="json"),
    )

    settled = await resolver.settle(user_id, draft)

    [entry] = GymPayload.model_validate(settled.payload).activities
    assert entry.machine_id is None
    assert entry.machine_new is None
    assert entry.machine_phrase is None
    assert await resolver.next_question(user_id, settled) is None
    assert picker.calls == []
    assert await _table_counts(db_session_factory, user_id) == before


async def test_multiple_trigram_matches_disambiguated_by_kind_on_postgres(
    db_session_factory: SessionFactory,
) -> None:
    """Two machines sharing brand 'Technogym' disambiguate by normalized kind; adding a second
    leg press of the same brand makes it ambiguous and leaves machine_id unset."""
    user_id = await _user(db_session_factory, "phrase-multi")
    await _add_alias(db_session_factory, user_id, name="leg press")
    leg_press = await _add_machine(
        db_session_factory,
        user_id,
        label="Technogym leg press",
        kind="leg press",
        brand="Technogym",
    )
    await _add_machine(
        db_session_factory,
        user_id,
        label="Technogym chest press",
        kind="chest press",
        brand="Technogym",
    )
    resolver = _resolver(db_session_factory, _NoCallExercisePicker())
    draft = SessionDraft(
        occurred_on=date(2026, 10, 2),
        date_source="assumed_today",
        timezone="Europe/Warsaw",
        payload=_draft_payload("leg press", machine_phrase="Technogym").model_dump(mode="json"),
    )

    unique_settled = await resolver.settle(user_id, draft)
    assert GymPayload.model_validate(unique_settled.payload).activities[0].machine_id == leg_press

    await _add_machine(
        db_session_factory,
        user_id,
        label="Technogym Pure leg press",
        kind="leg press",
        brand="Technogym",
    )
    ambiguous_settled = await resolver.settle(user_id, draft)
    assert GymPayload.model_validate(ambiguous_settled.payload).activities[0].machine_id is None
    assert await resolver.next_question(user_id, ambiguous_settled) is None
