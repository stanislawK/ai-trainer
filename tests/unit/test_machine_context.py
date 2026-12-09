"""Unit tests for gym draft machine context from history (PRD-0014 B49, B50, ADR-0037, #685)."""

from collections.abc import Collection, Sequence
from datetime import date
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from ai_trainer.application.machine_context import (
    DraftMachineContext,
    LastOnMachine,
    MachineContext,
    format_last_time,
    usual_machine_id,
)
from ai_trainer.domain.exercises import ExerciseEntry, ExerciseMeasure, LoggedSet
from ai_trainer.domain.sports.gym.machines import ExerciseMachineCount
from ai_trainer.domain.sports.gym.payload import Exercise, GymPayload, GymSet, Load, MachineNew
from ai_trainer.settings import Settings
from ai_trainer.settings_values import MachinePickSettings

_DAY = date(2026, 11, 20)
_USER = UUID("00000000-0000-0000-0000-000000000001")
_EX_LEG_PRESS = UUID("00000000-0000-0000-0000-000000000101")
_EX_SQUAT = UUID("00000000-0000-0000-0000-000000000102")
_EX_CURL = UUID("00000000-0000-0000-0000-000000000103")
_MACHINE_A = UUID("00000000-0000-0000-0000-000000000201")
_MACHINE_B = UUID("00000000-0000-0000-0000-000000000202")


def _entry(
    sets: tuple[LoggedSet, ...],
    *,
    measure: ExerciseMeasure = ExerciseMeasure.LOAD_REPS,
    per_side: bool = False,
    implements: int | None = None,
    name: str = "Leg press",
    occurred_on: date = _DAY,
    machine_id: UUID | None = _MACHINE_A,
) -> ExerciseEntry:
    return ExerciseEntry(
        session_id=uuid4(),
        occurred_on=occurred_on,
        name_as_typed=name,
        measure=measure,
        per_side=per_side,
        implements=implements,
        sets=sets,
        machine_id=machine_id,
        machine_label="Cybex Leg Press",
    )


def _logged(
    set_no: int = 1,
    *,
    reps: int | None = None,
    load_kg: float | None = None,
    load_original: str | None = None,
    duration_s: int | None = None,
    distance_m: float | None = None,
    band_label: str | None = None,
    incline_pct: float | None = None,
    machine_level: int | None = None,
    watts: int | None = None,
) -> LoggedSet:
    return LoggedSet(
        set_no=set_no,
        reps=reps,
        load_kg=load_kg,
        load_original=load_original,
        duration_s=duration_s,
        distance_m=distance_m,
        band_label=band_label,
        incline_pct=incline_pct,
        machine_level=machine_level,
        watts=watts,
    )


class _FakeMachineContextPort:
    def __init__(
        self,
        *,
        last_entries: dict[tuple[UUID, UUID], ExerciseEntry] | None = None,
        counts: Sequence[ExerciseMachineCount] = (),
    ) -> None:
        self._last = last_entries or {}
        self._counts = tuple(counts)
        self.last_calls: list[tuple[UUID, UUID, UUID]] = []
        self.count_calls: list[tuple[UUID, tuple[UUID, ...]]] = []

    async def last_entry_on_machine(
        self, user_id: UUID, *, machine_id: UUID, exercise_id: UUID
    ) -> ExerciseEntry | None:
        self.last_calls.append((user_id, machine_id, exercise_id))
        return self._last.get((machine_id, exercise_id))

    async def exercise_machine_counts(
        self, user_id: UUID, exercise_ids: Collection[UUID]
    ) -> Sequence[ExerciseMachineCount]:
        ids = tuple(exercise_ids)
        self.count_calls.append((user_id, ids))
        wanted = set(ids)
        return [c for c in self._counts if c.exercise_id in wanted]


def test_format_last_time_uniform_load_reps() -> None:
    """AC 1: uniform 3x10 at 60 kg formats with exact multiplication sign and ISO date."""
    entry = _entry(
        tuple(_logged(i, reps=10, load_kg=60.0, load_original="60kg") for i in range(1, 4))
    )

    assert format_last_time(entry) == "3 \N{MULTIPLICATION SIGN} 10 at 60 kg, 2026-11-20"


@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        pytest.param(
            _entry((_logged(1, reps=10, load_kg=60.0),)),
            "10 reps at 60 kg, 2026-11-20",
            id="single-load-reps",
        ),
        pytest.param(
            _entry((_logged(1, reps=1, load_kg=100.0, load_original="220 lb"),)),
            "1 rep at 220 lb, 2026-11-20",
            id="single-rep-non-kg-original",
        ),
        pytest.param(
            _entry(
                tuple(_logged(i, reps=12) for i in range(1, 4)),
                measure=ExerciseMeasure.REPS,
            ),
            "3 \N{MULTIPLICATION SIGN} 12, 2026-11-20",
            id="uniform-reps-only",
        ),
        pytest.param(
            _entry(
                tuple(_logged(i, reps=12, load_kg=6.0) for i in range(1, 4)),
                per_side=True,
                implements=2,
            ),
            "3 \N{MULTIPLICATION SIGN} 12 at 2 \N{MULTIPLICATION SIGN} 6 kg each side, 2026-11-20",
            id="per-side-and-two-implements",
        ),
        pytest.param(
            _entry(
                tuple(_logged(i, reps=12, band_label="red") for i in range(1, 4)),
                measure=ExerciseMeasure.BAND_REPS,
            ),
            "3 \N{MULTIPLICATION SIGN} 12, red band, 2026-11-20",
            id="uniform-band-reps",
        ),
        pytest.param(
            _entry(
                (_logged(1, band_label="blue"),),
                measure=ExerciseMeasure.BAND_REPS,
            ),
            "blue band, 2026-11-20",
            id="single-band-without-reps",
        ),
        pytest.param(
            _entry(
                tuple(_logged(i, duration_s=45) for i in range(1, 4)),
                measure=ExerciseMeasure.TIME,
            ),
            "3 \N{MULTIPLICATION SIGN} 45 s, 2026-11-20",
            id="uniform-time-under-60s",
        ),
        pytest.param(
            _entry(
                (_logged(1, duration_s=90),),
                measure=ExerciseMeasure.TIME,
            ),
            "1:30, 2026-11-20",
            id="single-time-60s-or-more",
        ),
        pytest.param(
            _entry(
                tuple(_logged(i, distance_m=40.0) for i in range(1, 4)),
                measure=ExerciseMeasure.DISTANCE,
            ),
            "3 \N{MULTIPLICATION SIGN} 40 m, 2026-11-20",
            id="uniform-distance-metres",
        ),
        pytest.param(
            _entry(
                (_logged(1, distance_m=2500.0),),
                measure=ExerciseMeasure.DISTANCE,
            ),
            "2.5 km, 2026-11-20",
            id="single-distance-km",
        ),
        pytest.param(
            _entry(
                (_logged(1, distance_m=5000.0, duration_s=1680),),
                measure=ExerciseMeasure.DISTANCE_TIME,
            ),
            "5 km in 28:00, 2026-11-20",
            id="single-distance-time",
        ),
        pytest.param(
            _entry(
                tuple(
                    _logged(
                        i,
                        duration_s=1200,
                        incline_pct=5.0,
                        machine_level=6,
                        watts=150,
                    )
                    for i in range(1, 3)
                ),
                measure=ExerciseMeasure.TIME,
            ),
            "2 \N{MULTIPLICATION SIGN} 20:00, incline 5%, level 6, 150 W, 2026-11-20",
            id="uniform-time-with-machine-settings",
        ),
        pytest.param(
            _entry(
                (_logged(1, load_kg=50.0), _logged(2, load_kg=50.0)),
                measure=ExerciseMeasure.LOAD_REPS,
            ),
            "2 sets at 50 kg, 2026-11-20",
            id="uniform-load-without-reps",
        ),
        pytest.param(
            _entry((_logged(1, incline_pct=3.5),)),
            "incline 3.5%, 2026-11-20",
            id="single-set-settings-only",
        ),
        pytest.param(
            _entry(tuple(_logged(i) for i in range(1, 4))),
            "3 sets, 2026-11-20",
            id="blank-multiple-sets",
        ),
        pytest.param(
            _entry((_logged(1),)),
            "2026-11-20",
            id="single-blank-set",
        ),
        pytest.param(
            _entry(()),
            "2026-11-20",
            id="empty-sets",
        ),
        pytest.param(
            _entry(
                (
                    _logged(1, reps=10, load_kg=60.0),
                    _logged(2, reps=8, load_kg=70.0),
                    _logged(3, reps=6, load_kg=80.0),
                )
            ),
            "10 at 60 kg \N{MIDDLE DOT} 8 at 70 kg \N{MIDDLE DOT} 6 at 80 kg, 2026-11-20",
            id="varied-pyramid-sets",
        ),
        pytest.param(
            _entry(
                (
                    _logged(1, reps=12, band_label="red", watts=120),
                    _logged(2, reps=10, band_label="blue"),
                    _logged(3),
                ),
                per_side=True,
                measure=ExerciseMeasure.BAND_REPS,
            ),
            "12 reps (red band, 120 W) \N{MIDDLE DOT} 10 reps (blue band) each side, 2026-11-20",
            id="varied-bands-settings-per-side-with-blank",
        ),
        pytest.param(
            _entry(
                (
                    _logged(1, load_kg=40.0),
                    _logged(2, distance_m=200.0, duration_s=45),
                )
            ),
            "40 kg \N{MIDDLE DOT} 200 m in 45 s, 2026-11-20",
            id="varied-load-only-and-short-distance-time",
        ),
    ],
)
def test_format_last_time_covers_all_gym_measures_without_inventing_numbers(
    entry: ExerciseEntry, expected: str
) -> None:
    assert format_last_time(entry) == expected


def test_usual_machine_share_boundary_and_ties() -> None:
    """AC 2: exact Fraction comparison for 4/5 >= 0.8, NULL in denominator, and ties."""
    # 4/5 = 0.8 passes exact Fraction check (whereas float Fraction(0.8) > 4/5).
    exact_eighty = [
        ExerciseMachineCount(exercise_id=_EX_LEG_PRESS, machine_id=_MACHINE_A, entries=4),
        ExerciseMachineCount(exercise_id=_EX_LEG_PRESS, machine_id=_MACHINE_B, entries=1),
    ]
    assert usual_machine_id(exact_eighty, share=0.8) == _MACHINE_A

    # Unlinked entries (machine_id=None) count in denominator: 4/(4+1) = 0.8 -> A; 4/(4+2) -> None.
    with_unlinked_pass = [
        ExerciseMachineCount(exercise_id=_EX_LEG_PRESS, machine_id=_MACHINE_A, entries=4),
        ExerciseMachineCount(exercise_id=_EX_LEG_PRESS, machine_id=None, entries=1),
    ]
    assert usual_machine_id(with_unlinked_pass, share=0.8) == _MACHINE_A

    sixty_pct = [
        ExerciseMachineCount(exercise_id=_EX_SQUAT, machine_id=_MACHINE_A, entries=3),
        ExerciseMachineCount(exercise_id=_EX_SQUAT, machine_id=None, entries=2),
    ]
    assert usual_machine_id(sixty_pct, share=0.8) is None

    # Tie: 50% / 50% when share <= 0.5 prefills nothing.
    tied = [
        ExerciseMachineCount(exercise_id=_EX_SQUAT, machine_id=_MACHINE_A, entries=2),
        ExerciseMachineCount(exercise_id=_EX_SQUAT, machine_id=_MACHINE_B, entries=2),
    ]
    assert usual_machine_id(tied, share=0.5) is None
    assert usual_machine_id((), share=0.8) is None

    with pytest.raises(ValueError, match="usual_machine_share"):
        usual_machine_id(exact_eighty, share=0.0)
    with pytest.raises(ValueError, match="usual_machine_share"):
        usual_machine_id(exact_eighty, share=1.1)


async def test_for_draft_never_modifies_typed_or_blank_sets() -> None:
    """AC 3: typed/blank sets, existing machine_id/machine_new preserved; lookups deduplicated."""
    last_a = _entry(
        tuple(_logged(i, reps=10, load_kg=60.0) for i in range(1, 4)),
        machine_id=_MACHINE_A,
    )
    last_b = _entry(
        tuple(_logged(i, reps=8, load_kg=80.0) for i in range(1, 4)),
        machine_id=_MACHINE_B,
        name="Squat",
    )
    port = _FakeMachineContextPort(
        last_entries={
            (_MACHINE_A, _EX_LEG_PRESS): last_a,
            (_MACHINE_B, _EX_SQUAT): last_b,
        },
        counts=[
            ExerciseMachineCount(exercise_id=_EX_LEG_PRESS, machine_id=_MACHINE_A, entries=4),
            ExerciseMachineCount(exercise_id=_EX_LEG_PRESS, machine_id=_MACHINE_B, entries=1),
            ExerciseMachineCount(exercise_id=_EX_SQUAT, machine_id=_MACHINE_A, entries=4),
            ExerciseMachineCount(exercise_id=_EX_SQUAT, machine_id=_MACHINE_B, entries=1),
        ],
    )
    context = MachineContext(port, usual_machine_share=0.8)

    blank_sets = [GymSet(), GymSet()]
    typed_sets = [GymSet(reps=12, load=Load(original="55 kg", value=55.0, unit="kg", kg=55.0))]
    new_machine = MachineNew(label="New Hack Squat", kind="hack squat")
    payload = GymPayload(
        activities=[
            # Index 0: eligible, prefilled to A, blank sets stay untouched.
            Exercise(
                exercise_id=_EX_LEG_PRESS,
                name_as_typed="Leg press",
                measure="load_reps",
                sets=blank_sets,
            ),
            # Index 1: already has machine_id=B -> preserved, NOT overwritten with A.
            Exercise(
                exercise_id=_EX_SQUAT,
                name_as_typed="Squat",
                measure="load_reps",
                sets=typed_sets,
                machine_id=_MACHINE_B,
            ),
            # Index 2: already has machine_new -> preserved, no machine_id set.
            Exercise(
                exercise_id=_EX_CURL,
                name_as_typed="Curl",
                measure="load_reps",
                sets=typed_sets,
                machine_new=new_machine,
            ),
            # Index 3: duplicate (A, _EX_LEG_PRESS) -> deduplicates last_entry_on_machine call.
            Exercise(
                exercise_id=_EX_LEG_PRESS,
                name_as_typed="Leg press",
                measure="load_reps",
                sets=typed_sets,
            ),
            # Index 4: unresolved exercise -> skipped.
            Exercise(
                exercise_id=None,
                name_as_typed="Mystery",
                measure="reps",
                sets=[GymSet(reps=10)],
            ),
        ]
    )

    result: DraftMachineContext = await context.for_draft(_USER, payload)

    assert result.payload.activities[0].machine_id == _MACHINE_A
    assert result.payload.activities[0].sets == blank_sets
    assert result.payload.activities[1].machine_id == _MACHINE_B
    assert result.payload.activities[1].sets == typed_sets
    assert result.payload.activities[2].machine_id is None
    assert result.payload.activities[2].machine_new == new_machine
    assert result.payload.activities[3].machine_id == _MACHINE_A
    assert result.payload.activities[4].machine_id is None

    assert result.last_time_by_index == {
        0: LastOnMachine(entry=last_a, summary="3 \N{MULTIPLICATION SIGN} 10 at 60 kg, 2026-11-20"),
        1: LastOnMachine(entry=last_b, summary="3 \N{MULTIPLICATION SIGN} 8 at 80 kg, 2026-11-20"),
        3: LastOnMachine(entry=last_a, summary="3 \N{MULTIPLICATION SIGN} 10 at 60 kg, 2026-11-20"),
    }
    # Lookup deduplicated: (A, _EX_LEG_PRESS) queried once even though at indices 0 and 3.
    assert port.last_calls == [
        (_USER, _MACHINE_A, _EX_LEG_PRESS),
        (_USER, _MACHINE_B, _EX_SQUAT),
    ]
    assert port.count_calls == [(_USER, (_EX_LEG_PRESS,))]


async def test_prefill_makes_zero_repo_calls_when_no_eligible_exercises() -> None:
    port = _FakeMachineContextPort()
    context = MachineContext(port, usual_machine_share=0.8)
    payload = GymPayload(
        activities=[
            Exercise(
                exercise_id=_EX_LEG_PRESS,
                name_as_typed="Leg press",
                measure="load_reps",
                sets=[GymSet(reps=10)],
                machine_id=_MACHINE_A,
            ),
            Exercise(
                exercise_id=None,
                name_as_typed="Typed only",
                measure="reps",
                sets=[GymSet(reps=10)],
            ),
        ]
    )

    result = await context.for_draft(_USER, payload)

    assert result.payload == payload
    assert result.last_time_by_index == {}
    assert port.count_calls == []
    assert port.last_calls == [(_USER, _MACHINE_A, _EX_LEG_PRESS)]


def test_usual_machine_share_setting_default() -> None:
    assert Settings.model_fields["usual_machine_share"].default == 0.8
    assert MachinePickSettings().usual_machine_share == 0.8
    assert MachinePickSettings(usual_machine_share=1.0).usual_machine_share == 1.0
    with pytest.raises(ValidationError):
        MachinePickSettings(usual_machine_share=0.0)
    with pytest.raises(ValidationError):
        MachinePickSettings(usual_machine_share=1.1)
    with pytest.raises(ValueError, match="usual_machine_share"):
        MachineContext(_FakeMachineContextPort(), usual_machine_share=0.0)
