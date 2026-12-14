"""Machine-first photo resolution on PostgreSQL (PRD-0014 B48, B49, ADR-0037, ticket #681):
trigram matching on `athlete_machines.match_text`, logged exercises on a machine, equipment
narrowing on the catalogue shortlist, payload v9 output, tenancy isolation, and asserting nothing
is written before confirm."""

from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.exercise_repository import SqlAlchemyExerciseRepository
from ai_trainer.adapters.machine_repository import SqlAlchemyMachineRepository
from ai_trainer.adapters.orm import (
    AthleteMachineOrm,
    GymExerciseEntryOrm,
    TrainingSessionOrm,
)
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.application.exercise_catalogue import import_catalogue
from ai_trainer.application.exercise_resolution import ResolutionLimits, ResolveExercises
from ai_trainer.application.machine_resolution import (
    MachineChoice,
    MachineDrafted,
    MachineResolutionLimits,
    ResolveMachine,
)
from ai_trainer.application.ports.conversation import FixedReply
from ai_trainer.domain.clarification import (
    KEEP_NAME_OPTION,
    MACHINE_CANDIDATE_COPY_KEY,
    MACHINE_NEW_COPY_KEY,
    MACHINE_PURPOSE,
    NEW_MACHINE_OPTION,
    NOT_A_MACHINE_PURPOSE,
    TRY_ANOTHER_PHOTO_COPY_KEY,
    TRY_ANOTHER_PHOTO_OPTION,
    TYPE_EXERCISE_COPY_KEY,
    TYPE_EXERCISE_OPTION,
)
from ai_trainer.domain.exercises import ExerciseCandidate, ExercisePick
from ai_trainer.domain.sports.gym.machines import (
    DuplicateMachineLabelError,
    MachineCandidate,
    MachineDescription,
    MachinePick,
    MachinePickOutcome,
    MachineReading,
    UnknownMachineError,
)
from ai_trainer.domain.sports.gym.payload import GYM_PAYLOAD_VERSION, GymPayload, GymSet, Load
from ai_trainer.domain.users import NewUser, UserStatus
from tests.chat_support import (
    EXERCISE_QUESTION_TEMPLATE,
    EXERCISE_QUESTION_TEXT,
    MACHINE_QUESTION_TEMPLATE,
    MACHINE_QUESTION_TEXT,
    NOT_A_MACHINE_QUESTION_TEMPLATE,
    NOT_A_MACHINE_QUESTION_TEXT,
)
from tests.exercise_support import sample_source

SessionFactory = Callable[[], AsyncSession]
_EXERCISE_LIMITS = ResolutionLimits(near_match=0.75, candidate_floor=0.25, shortlist_size=4)
_MACHINE_LIMITS = MachineResolutionLimits(match_threshold=0.25, shortlist_size=4)


class _ScriptedMachinePicker:
    """Fake `MachinePickerPort` enforcing ADR-0037 invariant 5 like `JevMachinePicker`."""

    decision_id = "machine_pick"
    decision_version = 1

    def __init__(self, *, pick_first_when_printed: bool = True, always_new: bool = False) -> None:
        self.pick_first_when_printed = pick_first_when_printed
        self.always_new = always_new
        self.calls: list[tuple[UUID, MachineDescription, tuple[MachineCandidate, ...]]] = []

    async def pick(
        self,
        user_id: UUID,
        reading: MachineDescription,
        candidates: Sequence[MachineCandidate],
    ) -> MachinePick:
        self.calls.append((user_id, reading, tuple(candidates)))
        if not reading.has_printed_identity:
            return MachinePick(outcome=MachinePickOutcome.ASK)
        if self.always_new:
            return MachinePick(outcome=MachinePickOutcome.NEW)
        if self.pick_first_when_printed and candidates:
            return MachinePick(outcome=MachinePickOutcome.MACHINE, machine=candidates[0])
        return MachinePick(outcome=MachinePickOutcome.ASK)


class _ScriptedExercisePicker:
    decision_id = "exercise_shortlist"
    decision_version = 1

    def __init__(self, *, pick_first: bool = False) -> None:
        self.pick_first = pick_first
        self.calls: list[tuple[UUID, str, tuple[ExerciseCandidate, ...]]] = []

    async def pick(
        self, user_id: UUID, name: str, candidates: Sequence[ExerciseCandidate]
    ) -> ExercisePick:
        self.calls.append((user_id, name, tuple(candidates)))
        if self.pick_first and candidates:
            return ExercisePick(chosen=candidates[0], scores={candidates[0].id: 0.95})
        return ExercisePick(
            scores={c.id: round(0.5 - i * 0.1, 2) for i, c in enumerate(candidates)}
        )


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
    last_used_at: datetime | None = None,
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
                last_used_at=last_used_at,
            )
        )
        await db.commit()
    return machine_id


async def _catalogue_id(factory: SessionFactory, source_ref: str) -> UUID:
    async with factory() as db:
        row = await db.execute(
            text("SELECT id FROM exercises WHERE source_ref = :ref"), {"ref": source_ref}
        )
        return UUID(str(row.scalar_one()))


async def _log_entry(
    factory: SessionFactory,
    user_id: UUID,
    *,
    exercise_id: UUID,
    machine_id: UUID,
    name: str,
    occurred_on: date,
    position: int = 1,
) -> None:
    now = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
    session_id = uuid4()
    async with factory() as db:
        db.add(
            TrainingSessionOrm(
                id=session_id,
                user_id=user_id,
                sport_id="gym",
                occurred_on=occurred_on,
                timezone="Europe/Warsaw",
                payload={"sport": "gym", "activities": []},
                payload_version=GYM_PAYLOAD_VERSION,
                created_at=now,
                updated_at=now,
            )
        )
        await db.flush()
        db.add(
            GymExerciseEntryOrm(
                id=uuid4(),
                user_id=user_id,
                session_id=session_id,
                position=position,
                exercise_id=exercise_id,
                name_as_typed=name,
                measure="load_reps",
                athlete_machine_id=machine_id,
            )
        )
        await db.commit()


async def _table_counts(factory: SessionFactory, user_id: UUID) -> dict[str, int]:
    async with factory() as db:
        counts: dict[str, int] = {}
        for table in (
            "athlete_machines",
            "session_drafts",
            "gym_exercise_entries",
            "exercise_aliases",
        ):
            val = await db.execute(
                text(f"SELECT count(*) FROM {table} WHERE user_id = :uid"), {"uid": user_id}
            )
            counts[table] = int(val.scalar_one())
        return counts


def _resolver(
    factory: SessionFactory,
    *,
    machine_picker: _ScriptedMachinePicker | None = None,
    exercise_picker: _ScriptedExercisePicker | None = None,
) -> ResolveMachine:
    exercises = ResolveExercises(
        SqlAlchemyExerciseRepository(factory),
        exercise_picker or _ScriptedExercisePicker(),
        question=lambda: FixedReply(
            text=EXERCISE_QUESTION_TEXT, template=EXERCISE_QUESTION_TEMPLATE
        ),
        limits=_EXERCISE_LIMITS,
    )
    return ResolveMachine(
        SqlAlchemyMachineRepository(factory),
        machine_picker or _ScriptedMachinePicker(),
        exercises,
        machine_question=lambda: FixedReply(
            text=MACHINE_QUESTION_TEXT, template=MACHINE_QUESTION_TEMPLATE
        ),
        not_a_machine_question=lambda: FixedReply(
            text=NOT_A_MACHINE_QUESTION_TEXT, template=NOT_A_MACHINE_QUESTION_TEMPLATE
        ),
        limits=_MACHINE_LIMITS,
    )


async def test_matching_saved_machine_with_one_logged_exercise_drafts_both_with_no_question(
    db_session_factory: SessionFactory,
) -> None:
    """AC 1: reading matching one saved machine with one exercise logged drafts both, no card."""
    await import_catalogue(
        source=sample_source(), exercises=SqlAlchemyExerciseRepository(db_session_factory)
    )
    user_id = await _user(db_session_factory, "mres-ac1")
    leg_press_id = await _catalogue_id(db_session_factory, "zz-test-04")
    machine_id = await _add_machine(
        db_session_factory,
        user_id,
        label="Technogym leg press",
        kind="leg press",
        brand="Technogym",
        model="Selection 900",
        last_used_at=datetime(2026, 11, 20, 17, 0, tzinfo=UTC),
    )
    await _log_entry(
        db_session_factory,
        user_id,
        exercise_id=leg_press_id,
        machine_id=machine_id,
        name="Leg press",
        occurred_on=date(2026, 11, 20),
    )
    before = await _table_counts(db_session_factory, user_id)
    ex_picker = _ScriptedExercisePicker()
    reading = MachineReading(
        is_machine=True,
        kind="leg press",
        brand="Technogym",
        model="Selection 900",
        likely_exercises=["Leg Press"],
    )

    result = await _resolver(db_session_factory, exercise_picker=ex_picker).resolve(
        user_id, reading, timezone="Europe/Warsaw"
    )

    assert isinstance(result, MachineDrafted)
    assert result.clarification is None
    assert ex_picker.calls == []
    payload = GymPayload.model_validate(result.payload.model_dump(mode="json"))
    [entry] = payload.activities
    assert entry.machine_id == machine_id
    assert entry.machine_new is None
    assert entry.exercise_id == leg_press_id
    assert entry.measure == "load_reps"
    assert await _table_counts(db_session_factory, user_id) == before


async def test_kind_only_reading_with_two_leg_presses_asks_with_both_and_new_machine(
    db_session_factory: SessionFactory,
) -> None:
    """AC 2: kind-only reading with two leg presses gives choice card with both + New machine."""
    user_id = await _user(db_session_factory, "mres-ac2")
    m1 = await _add_machine(
        db_session_factory,
        user_id,
        label="Technogym leg press",
        kind="leg press",
        brand="Technogym",
        # 23:30 UTC on 2026-11-20 is 2026-11-21 in Europe/Warsaw.
        last_used_at=datetime(2026, 11, 20, 23, 30, tzinfo=UTC),
    )
    m2 = await _add_machine(
        db_session_factory,
        user_id,
        label="Cybex leg press",
        kind="leg press",
        brand="Cybex",
        last_used_at=datetime(2026, 11, 15, 10, 0, tzinfo=UTC),
    )
    before = await _table_counts(db_session_factory, user_id)
    reading = MachineReading(
        is_machine=True,
        kind="leg press",
        likely_exercises=["Leg Press"],
    )

    result = await _resolver(db_session_factory).resolve(user_id, reading, timezone="Europe/Warsaw")

    assert isinstance(result, MachineChoice)
    assert result.purpose == MACHINE_PURPOSE
    option_ids = [opt.id for opt in result.clarification.options]
    assert set(option_ids[:2]) == {str(m1), str(m2)}
    assert option_ids[2] == NEW_MACHINE_OPTION
    by_id = {opt.id: opt for opt in result.clarification.options}
    assert by_id[str(m1)].copy_key == MACHINE_CANDIDATE_COPY_KEY
    assert by_id[str(m1)].params == {"label": "Technogym leg press", "last_used": "2026-11-21"}
    assert by_id[str(m2)].params == {"label": "Cybex leg press", "last_used": "2026-11-15"}
    assert by_id[NEW_MACHINE_OPTION].copy_key == MACHINE_NEW_COPY_KEY
    assert by_id[NEW_MACHINE_OPTION].params == {"label": "Leg press"}
    assert await _table_counts(db_session_factory, user_id) == before


async def test_not_a_machine_reading_gives_type_or_try_another_choice_card(
    db_session_factory: SessionFactory,
) -> None:
    """AC 3: is_machine false gives Type the exercise / Try another photo, writes nothing."""
    user_id = await _user(db_session_factory, "mres-ac3")
    before = await _table_counts(db_session_factory, user_id)
    m_picker = _ScriptedMachinePicker()
    ex_picker = _ScriptedExercisePicker()

    result = await _resolver(
        db_session_factory, machine_picker=m_picker, exercise_picker=ex_picker
    ).resolve(user_id, MachineReading(is_machine=False), timezone="Europe/Warsaw")

    assert isinstance(result, MachineChoice)
    assert result.purpose == NOT_A_MACHINE_PURPOSE
    assert [(opt.id, opt.copy_key) for opt in result.clarification.options] == [
        (TYPE_EXERCISE_OPTION, TYPE_EXERCISE_COPY_KEY),
        (TRY_ANOTHER_PHOTO_OPTION, TRY_ANOTHER_PHOTO_COPY_KEY),
    ]
    assert m_picker.calls == []
    assert ex_picker.calls == []
    assert await _table_counts(db_session_factory, user_id) == before


async def test_new_machine_clashing_prefilled_label_gets_suffix_two(
    db_session_factory: SessionFactory,
) -> None:
    """AC 4: clashing label gets ' 2' case-insensitively; another athlete's label does not clash."""
    await import_catalogue(
        source=sample_source(), exercises=SqlAlchemyExerciseRepository(db_session_factory)
    )
    user_a = await _user(db_session_factory, "mres-ac4-a")
    user_b = await _user(db_session_factory, "mres-ac4-b")
    await _add_machine(
        db_session_factory,
        user_a,
        label="TECHNOGYM LEG PRESS",
        kind="leg press",
        brand="Technogym",
    )
    before_a = await _table_counts(db_session_factory, user_a)
    reading = MachineReading(
        is_machine=True,
        kind="leg press",
        brand="Technogym",
        likely_exercises=["Leg Press"],
    )
    resolver = _resolver(
        db_session_factory,
        machine_picker=_ScriptedMachinePicker(always_new=True),
        exercise_picker=_ScriptedExercisePicker(pick_first=True),
    )

    drafted_a = await resolver.resolve(user_a, reading, timezone="Europe/Warsaw")
    drafted_b = await resolver.resolve(user_b, reading, timezone="Europe/Warsaw")

    assert isinstance(drafted_a, MachineDrafted)
    assert drafted_a.payload.activities[0].machine_new is not None
    assert drafted_a.payload.activities[0].machine_new.label == "Technogym leg press 2"
    assert isinstance(drafted_b, MachineDrafted)
    assert drafted_b.payload.activities[0].machine_new is not None
    assert drafted_b.payload.activities[0].machine_new.label == "Technogym leg press"
    assert await _table_counts(db_session_factory, user_a) == before_a


async def test_equipment_narrowing_prefers_machine_equipment_over_free_weights(
    db_session_factory: SessionFactory,
) -> None:
    """Requirement 2: shortlist narrowed by machine equipment, falling back when none match."""
    exercises_repo = SqlAlchemyExerciseRepository(db_session_factory)
    await import_catalogue(source=sample_source(), exercises=exercises_repo)
    user_id = await _user(db_session_factory, "mres-equip")

    narrowed = await exercises_repo.shortlist(
        user_id,
        sport_id="gym",
        name="chest press",
        measure="load_reps",
        floor=0.25,
        limit=4,
        equipment=frozenset({"leverage machine"}),
    )
    assert narrowed
    assert all(c.equipment == "leverage machine" for c in narrowed)
    assert narrowed[0].name == "Lever Chest Press"

    # Fallback when equipment tag matches no rows (e.g. a barbell-only match queried with cable).
    fallback = await exercises_repo.shortlist(
        user_id,
        sport_id="gym",
        name="barbell bench press",
        measure="load_reps",
        floor=0.25,
        limit=4,
        equipment=frozenset({"skierg machine"}),
    )
    assert fallback
    assert fallback[0].name == "Barbell Bench Press"


async def test_multiple_exercises_on_machine_asks_with_logged_exercises(
    db_session_factory: SessionFactory,
) -> None:
    exercises_repo = SqlAlchemyExerciseRepository(db_session_factory)
    await import_catalogue(source=sample_source(), exercises=exercises_repo)
    user_id = await _user(db_session_factory, "mres-multi")
    ex1 = await _catalogue_id(db_session_factory, "zz-test-04")
    ex2 = await _catalogue_id(db_session_factory, "zz-test-05")
    machine_id = await _add_machine(
        db_session_factory,
        user_id,
        label="Technogym multi press",
        kind="leg press",
        brand="Technogym",
    )
    # Log ex2 twice and ex1 once so ex2 ranks first by entry count.
    await _log_entry(
        db_session_factory,
        user_id,
        exercise_id=ex1,
        machine_id=machine_id,
        name="Leg press",
        occurred_on=date(2026, 11, 20),
    )
    await _log_entry(
        db_session_factory,
        user_id,
        exercise_id=ex2,
        machine_id=machine_id,
        name="Chest press",
        occurred_on=date(2026, 11, 18),
    )
    await _log_entry(
        db_session_factory,
        user_id,
        exercise_id=ex2,
        machine_id=machine_id,
        name="Chest press",
        occurred_on=date(2026, 11, 19),
    )
    reading = MachineReading(
        is_machine=True,
        kind="leg press",
        brand="Technogym",
        likely_exercises=["Leg Press"],
    )

    result = await _resolver(db_session_factory).resolve(user_id, reading, timezone="Europe/Warsaw")

    assert isinstance(result, MachineDrafted)
    assert result.clarification is not None
    assert [opt.id for opt in result.clarification.options] == [
        str(ex2),
        str(ex1),
        KEEP_NAME_OPTION,
    ]
    assert result.payload.activities[0].machine_id == machine_id
    assert result.payload.activities[0].exercise_id is None


async def test_machine_repository_tenancy_isolates_athletes(
    db_session_factory: SessionFactory,
) -> None:
    await import_catalogue(
        source=sample_source(), exercises=SqlAlchemyExerciseRepository(db_session_factory)
    )
    owner = await _user(db_session_factory, "mres-owner")
    other = await _user(db_session_factory, "mres-other")
    ex_id = await _catalogue_id(db_session_factory, "zz-test-04")
    machine_id = await _add_machine(
        db_session_factory,
        owner,
        label="Owner Technogym leg press",
        kind="leg press",
        brand="Technogym",
    )
    await _log_entry(
        db_session_factory,
        owner,
        exercise_id=ex_id,
        machine_id=machine_id,
        name="Leg press",
        occurred_on=date(2026, 11, 20),
    )
    repo = SqlAlchemyMachineRepository(db_session_factory)

    assert await repo.get(other, machine_id) is None
    assert await repo.shortlist(other, "Technogym leg press", threshold=0.25, limit=4) == []
    assert await repo.label_set(other) == frozenset()
    assert await repo.exercises_on_machine(other, machine_id) == []

    own = await repo.get(owner, machine_id)
    assert own is not None
    assert own.id == machine_id
    assert "owner technogym leg press" in await repo.label_set(owner)
    assert [ex.id for ex in await repo.exercises_on_machine(owner, machine_id)] == [ex_id]


async def test_resolve_with_machine_and_resolve_as_new_write_payload_v9(
    db_session_factory: SessionFactory,
) -> None:
    await import_catalogue(
        source=sample_source(), exercises=SqlAlchemyExerciseRepository(db_session_factory)
    )
    user_id = await _user(db_session_factory, "mres-resume")
    other_id = await _user(db_session_factory, "mres-resume-other")
    machine_id = await _add_machine(
        db_session_factory,
        user_id,
        label="Technogym chest press",
        kind="chest press",
        brand="Technogym",
    )
    reading = MachineReading(
        is_machine=True,
        kind="chest press",
        brand="Technogym",
        likely_exercises=["Chest Press"],
    )
    sets = [GymSet(reps=10, load=Load(original="50kg", value=50, unit="kg", kg=50))]
    resolver = _resolver(
        db_session_factory, exercise_picker=_ScriptedExercisePicker(pick_first=True)
    )

    drafted_saved = await resolver.resolve_with_machine(
        user_id, reading, machine_id=machine_id, sets=sets
    )
    assert drafted_saved.clarification is None
    entry_saved = GymPayload.model_validate(
        drafted_saved.payload.model_dump(mode="json")
    ).activities[0]
    assert entry_saved.machine_id == machine_id
    assert entry_saved.machine_new is None
    assert entry_saved.sets == sets

    drafted_new = await resolver.resolve_as_new(user_id, reading, sets=sets)
    entry_new = GymPayload.model_validate(drafted_new.payload.model_dump(mode="json")).activities[0]
    assert entry_new.machine_id is None
    assert entry_new.machine_new is not None
    assert entry_new.machine_new.label == "Technogym chest press 2"
    assert entry_new.sets == sets

    with pytest.raises(UnknownMachineError):
        await resolver.resolve_with_machine(other_id, reading, machine_id=machine_id)


async def test_machine_repository_rename_success_unknown_and_duplicate(
    db_session_factory: SessionFactory,
) -> None:
    user_id = await _user(db_session_factory, "mres-rename")
    other_id = await _user(db_session_factory, "mres-rename-other")
    first_id = await _add_machine(
        db_session_factory,
        user_id,
        label="Technogym leg press",
        kind="leg press",
        brand="Technogym",
    )
    second_id = await _add_machine(
        db_session_factory,
        user_id,
        label="Matrix leg press",
        kind="leg press",
        brand="Matrix",
    )
    repo = SqlAlchemyMachineRepository(db_session_factory)
    renamed = await repo.rename(
        user_id,
        first_id,
        "  Bay 2 Leg Press  ",
        updated_at=datetime(2026, 11, 21, 9, 0, tzinfo=UTC),
    )
    assert renamed.label == "Bay 2 Leg Press"
    assert (await repo.get(user_id, first_id)) == renamed

    with pytest.raises(UnknownMachineError):
        await repo.rename(
            other_id,
            first_id,
            "Hijacked",
            updated_at=datetime(2026, 11, 21, 9, 0, tzinfo=UTC),
        )
    with pytest.raises(UnknownMachineError):
        await repo.rename(
            user_id,
            uuid4(),
            "Missing",
            updated_at=datetime(2026, 11, 21, 9, 0, tzinfo=UTC),
        )
    with pytest.raises(DuplicateMachineLabelError):
        await repo.rename(
            user_id,
            second_id,
            "bay 2 leg press",
            updated_at=datetime(2026, 11, 21, 9, 0, tzinfo=UTC),
        )
