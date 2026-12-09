"""Integration tests for gym draft machine context on PostgreSQL (ADR-0004, ADR-0037, #685)."""

from collections.abc import Callable
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.exercise_repository import SqlAlchemyExerciseRepository
from ai_trainer.adapters.machine_repository import SqlAlchemyMachineRepository
from ai_trainer.adapters.orm import (
    AthleteMachineOrm,
    GymExerciseEntryOrm,
    GymSetOrm,
    TrainingSessionOrm,
)
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.application.exercise_catalogue import import_catalogue
from ai_trainer.application.machine_context import MachineContext
from ai_trainer.domain.sports.gym.payload import (
    GYM_PAYLOAD_VERSION,
    GymPayload,
    GymSet,
    Load,
    MachineNew,
)
from ai_trainer.domain.sports.gym.payload import Exercise as DraftExercise
from ai_trainer.domain.users import NewUser, UserStatus
from tests.exercise_support import sample_source

SessionFactory = Callable[[], AsyncSession]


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


async def _add_machine(factory: SessionFactory, user_id: UUID, *, label: str) -> UUID:
    machine_id = uuid4()
    async with factory() as db:
        db.add(
            AthleteMachineOrm(
                id=machine_id,
                user_id=user_id,
                label=label,
                kind="leg press",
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
    machine_id: UUID | None,
    name: str,
    occurred_on: date,
    created_at: datetime,
    position: int = 1,
    sets: tuple[tuple[int | None, Decimal | None, str | None], ...] = (),
) -> UUID:
    session_id = uuid4()
    entry_id = uuid4()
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
                created_at=created_at,
                updated_at=created_at,
            )
        )
        await db.flush()
        db.add(
            GymExerciseEntryOrm(
                id=entry_id,
                user_id=user_id,
                session_id=session_id,
                position=position,
                exercise_id=exercise_id,
                name_as_typed=name,
                measure="load_reps",
                athlete_machine_id=machine_id,
            )
        )
        await db.flush()
        for set_no, (reps, load_kg, load_original) in enumerate(sets, start=1):
            db.add(
                GymSetOrm(
                    id=uuid4(),
                    user_id=user_id,
                    entry_id=entry_id,
                    set_no=set_no,
                    reps=reps,
                    load_kg=load_kg,
                    load_original=load_original,
                )
            )
        await db.commit()
    return entry_id


async def _table_counts(factory: SessionFactory, user_id: UUID) -> dict[str, int]:
    async with factory() as db:
        counts: dict[str, int] = {}
        for table in (
            "athlete_machines",
            "training_sessions",
            "gym_exercise_entries",
            "gym_sets",
            "session_drafts",
        ):
            val = await db.execute(
                text(f"SELECT count(*) FROM {table} WHERE user_id = :uid"), {"uid": user_id}
            )
            counts[table] = int(val.scalar_one())
        return counts


async def test_last_entry_on_machine_returns_latest_formatted_line(
    db_session_factory: SessionFactory,
) -> None:
    """AC 1: last leg-press entry on machine A returns '3 x 10 at 60 kg, 2026-11-20', ordered by
    occurred_on DESC, created_at DESC, position DESC."""
    await import_catalogue(
        source=sample_source(), exercises=SqlAlchemyExerciseRepository(db_session_factory)
    )
    user_id = await _user(db_session_factory, "mctx-ac1")
    leg_press_id = await _catalogue_id(db_session_factory, "zz-test-04")
    machine_a = await _add_machine(db_session_factory, user_id, label="Cybex Leg Press")
    machine_b = await _add_machine(db_session_factory, user_id, label="Matrix Leg Press")

    # Older day
    await _log_entry(
        db_session_factory,
        user_id,
        exercise_id=leg_press_id,
        machine_id=machine_a,
        name="Leg press",
        occurred_on=date(2026, 11, 10),
        created_at=datetime(2026, 11, 10, 12, 0, tzinfo=UTC),
        sets=((8, Decimal("50.00"), "50 kg"),),
    )
    # Same latest day, earlier created_at
    await _log_entry(
        db_session_factory,
        user_id,
        exercise_id=leg_press_id,
        machine_id=machine_a,
        name="Leg press",
        occurred_on=date(2026, 11, 20),
        created_at=datetime(2026, 11, 20, 9, 0, tzinfo=UTC),
        sets=((10, Decimal("55.00"), "55 kg"),),
    )
    # Same day & created_at, lower vs higher position in one session
    same_ts = datetime(2026, 11, 20, 18, 0, tzinfo=UTC)
    session_id = uuid4()
    older_entry_id = uuid4()
    latest_entry_id = uuid4()
    async with db_session_factory() as db:
        db.add(
            TrainingSessionOrm(
                id=session_id,
                user_id=user_id,
                sport_id="gym",
                occurred_on=date(2026, 11, 20),
                timezone="Europe/Warsaw",
                payload={"sport": "gym", "activities": []},
                payload_version=GYM_PAYLOAD_VERSION,
                created_at=same_ts,
                updated_at=same_ts,
            )
        )
        await db.flush()
        db.add_all(
            [
                GymExerciseEntryOrm(
                    id=older_entry_id,
                    user_id=user_id,
                    session_id=session_id,
                    position=1,
                    exercise_id=leg_press_id,
                    name_as_typed="Leg press",
                    measure="load_reps",
                    athlete_machine_id=machine_a,
                ),
                GymExerciseEntryOrm(
                    id=latest_entry_id,
                    user_id=user_id,
                    session_id=session_id,
                    position=2,
                    exercise_id=leg_press_id,
                    name_as_typed="Leg press",
                    measure="load_reps",
                    athlete_machine_id=machine_a,
                ),
            ]
        )
        await db.flush()
        db.add(
            GymSetOrm(
                id=uuid4(),
                user_id=user_id,
                entry_id=older_entry_id,
                set_no=1,
                reps=12,
                load_kg=Decimal("40.00"),
                load_original="40 kg",
            )
        )
        for set_no in range(1, 4):
            db.add(
                GymSetOrm(
                    id=uuid4(),
                    user_id=user_id,
                    entry_id=latest_entry_id,
                    set_no=set_no,
                    reps=10,
                    load_kg=Decimal("60.00"),
                    load_original="60kg",
                )
            )
        await db.commit()

    # Different machine should not leak into machine_a's result.
    await _log_entry(
        db_session_factory,
        user_id,
        exercise_id=leg_press_id,
        machine_id=machine_b,
        name="Leg press",
        occurred_on=date(2026, 11, 22),
        created_at=datetime(2026, 11, 22, 12, 0, tzinfo=UTC),
        sets=((10, Decimal("90.00"), "90 kg"),),
    )

    context = MachineContext(
        SqlAlchemyMachineRepository(db_session_factory), usual_machine_share=0.8
    )
    last = await context.last_on_machine(user_id, machine_id=machine_a, exercise_id=leg_press_id)

    assert last is not None
    assert last.summary == "3 \N{MULTIPLICATION SIGN} 10 at 60 kg, 2026-11-20"
    assert last.entry.machine_id == machine_a
    assert last.entry.machine_label == "Cybex Leg Press"

    unused_machine = await _add_machine(db_session_factory, user_id, label="Empty Machine")
    assert (
        await context.last_on_machine(user_id, machine_id=unused_machine, exercise_id=leg_press_id)
        is None
    )


async def test_prefill_usual_machine_at_eighty_percent_and_skip_at_sixty_percent(
    db_session_factory: SessionFactory,
) -> None:
    """AC 2: 80% (4/5) on A prefills A; 60% (3/5 with NULL entries in denominator) prefills None."""
    await import_catalogue(
        source=sample_source(), exercises=SqlAlchemyExerciseRepository(db_session_factory)
    )
    user_id = await _user(db_session_factory, "mctx-ac2")
    leg_press_id = await _catalogue_id(db_session_factory, "zz-test-04")
    squat_id = await _catalogue_id(db_session_factory, "zz-test-01")
    machine_a = await _add_machine(db_session_factory, user_id, label="Machine A")
    machine_b = await _add_machine(db_session_factory, user_id, label="Machine B")
    ts = datetime(2026, 11, 18, 12, 0, tzinfo=UTC)

    # Exercise 1: 4 on A, 1 on B -> 4/5 = 80% -> prefill A
    for i in range(4):
        await _log_entry(
            db_session_factory,
            user_id,
            exercise_id=leg_press_id,
            machine_id=machine_a,
            name="Leg press",
            occurred_on=date(2026, 11, 10 + i),
            created_at=ts,
        )
    await _log_entry(
        db_session_factory,
        user_id,
        exercise_id=leg_press_id,
        machine_id=machine_b,
        name="Leg press",
        occurred_on=date(2026, 11, 15),
        created_at=ts,
    )

    # Exercise 2: 3 on A, 2 with athlete_machine_id IS NULL -> 3/5 = 60% -> prefill nothing
    for i in range(3):
        await _log_entry(
            db_session_factory,
            user_id,
            exercise_id=squat_id,
            machine_id=machine_a,
            name="Squat",
            occurred_on=date(2026, 11, 10 + i),
            created_at=ts,
        )
    for i in range(2):
        await _log_entry(
            db_session_factory,
            user_id,
            exercise_id=squat_id,
            machine_id=None,
            name="Squat",
            occurred_on=date(2026, 11, 15 + i),
            created_at=ts,
        )

    repo = SqlAlchemyMachineRepository(db_session_factory)
    assert await repo.exercise_machine_counts(user_id, ()) == ()

    context = MachineContext(repo, usual_machine_share=0.8)
    payload = GymPayload(
        activities=[
            DraftExercise(
                exercise_id=leg_press_id,
                name_as_typed="Leg press",
                measure="load_reps",
                sets=[GymSet(reps=10, load=Load(original="60 kg", value=60.0, unit="kg", kg=60.0))],
            ),
            DraftExercise(
                exercise_id=squat_id,
                name_as_typed="Squat",
                measure="load_reps",
                sets=[
                    GymSet(
                        reps=5,
                        load=Load(original="100 kg", value=100.0, unit="kg", kg=100.0),
                    )
                ],
            ),
        ]
    )

    prefilled = await context.prefill_usual_machines(user_id, payload)
    assert prefilled.activities[0].machine_id == machine_a
    assert prefilled.activities[1].machine_id is None


async def test_prefill_and_context_keep_typed_sets_untouched_and_write_nothing(
    db_session_factory: SessionFactory,
) -> None:
    """AC 3: typed/blank sets and existing machine_id/machine_new stay untouched; zero DB writes."""
    await import_catalogue(
        source=sample_source(), exercises=SqlAlchemyExerciseRepository(db_session_factory)
    )
    user_id = await _user(db_session_factory, "mctx-ac3")
    leg_press_id = await _catalogue_id(db_session_factory, "zz-test-04")
    squat_id = await _catalogue_id(db_session_factory, "zz-test-01")
    machine_a = await _add_machine(db_session_factory, user_id, label="Cybex Leg Press")
    machine_b = await _add_machine(db_session_factory, user_id, label="Other Squat Rack")

    await _log_entry(
        db_session_factory,
        user_id,
        exercise_id=leg_press_id,
        machine_id=machine_a,
        name="Leg press",
        occurred_on=date(2026, 11, 20),
        created_at=datetime(2026, 11, 20, 12, 0, tzinfo=UTC),
        sets=tuple((10, Decimal("60.00"), "60 kg") for _ in range(3)),
    )
    await _log_entry(
        db_session_factory,
        user_id,
        exercise_id=squat_id,
        machine_id=machine_b,
        name="Squat",
        occurred_on=date(2026, 11, 19),
        created_at=datetime(2026, 11, 19, 12, 0, tzinfo=UTC),
        sets=((5, Decimal("100.00"), "100 kg"),),
    )

    counts_before = await _table_counts(db_session_factory, user_id)

    typed_sets = [
        GymSet(reps=12, load=Load(original="65 kg", value=65.0, unit="kg", kg=65.0)),
        GymSet(),
    ]
    new_machine = MachineNew(label="Brand New Rack", kind="squat rack")
    payload = GymPayload(
        activities=[
            DraftExercise(
                exercise_id=leg_press_id,
                name_as_typed="Leg press",
                measure="load_reps",
                sets=typed_sets,
            ),
            DraftExercise(
                exercise_id=squat_id,
                name_as_typed="Squat",
                measure="load_reps",
                sets=[
                    GymSet(
                        reps=3,
                        load=Load(original="110 kg", value=110.0, unit="kg", kg=110.0),
                    )
                ],
                machine_id=machine_b,
            ),
            DraftExercise(
                exercise_id=squat_id,
                name_as_typed="Squat",
                measure="load_reps",
                sets=[GymSet()],
                machine_new=new_machine,
            ),
        ]
    )

    context = MachineContext(
        SqlAlchemyMachineRepository(db_session_factory), usual_machine_share=0.8
    )
    result = await context.for_draft(user_id, payload)

    assert result.payload.activities[0].machine_id == machine_a
    assert result.payload.activities[0].sets == typed_sets
    assert result.payload.activities[1].machine_id == machine_b
    assert result.payload.activities[2].machine_id is None
    assert result.payload.activities[2].machine_new == new_machine
    assert result.payload.activities[2].sets == [GymSet()]
    assert (
        result.last_time_by_index[0].summary == "3 \N{MULTIPLICATION SIGN} 10 at 60 kg, 2026-11-20"
    )
    assert result.last_time_by_index[1].summary == "5 reps at 100 kg, 2026-11-19"
    assert 2 not in result.last_time_by_index

    assert await _table_counts(db_session_factory, user_id) == counts_before


async def test_machine_context_tenancy_isolates_athletes(
    db_session_factory: SessionFactory,
) -> None:
    """Tenancy: athlete A never reads or prefills from athlete B's machines or entries."""
    await import_catalogue(
        source=sample_source(), exercises=SqlAlchemyExerciseRepository(db_session_factory)
    )
    user_a = await _user(db_session_factory, "mctx-ten-a")
    user_b = await _user(db_session_factory, "mctx-ten-b")
    leg_press_id = await _catalogue_id(db_session_factory, "zz-test-04")
    machine_b = await _add_machine(db_session_factory, user_b, label="B Leg Press")

    await _log_entry(
        db_session_factory,
        user_b,
        exercise_id=leg_press_id,
        machine_id=machine_b,
        name="Leg press",
        occurred_on=date(2026, 11, 20),
        created_at=datetime(2026, 11, 20, 12, 0, tzinfo=UTC),
        sets=tuple((10, Decimal("60.00"), "60 kg") for _ in range(3)),
    )

    repo = SqlAlchemyMachineRepository(db_session_factory)
    context = MachineContext(repo, usual_machine_share=0.8)

    assert (
        await repo.last_entry_on_machine(user_a, machine_id=machine_b, exercise_id=leg_press_id)
        is None
    )
    assert await repo.exercise_machine_counts(user_a, (leg_press_id,)) == []

    payload = GymPayload(
        activities=[
            DraftExercise(
                exercise_id=leg_press_id,
                name_as_typed="Leg press",
                measure="load_reps",
                sets=[GymSet(reps=10)],
            )
        ]
    )
    result = await context.for_draft(user_a, payload)
    assert result.payload.activities[0].machine_id is None
    assert result.last_time_by_index == {}
