"""Unit tests for machine-first photo resolution (PRD-0014 B48, B49, ADR-0037, ticket #681)."""

from collections.abc import Collection, Mapping, Sequence
from datetime import UTC, date, datetime
from uuid import UUID, uuid4

import pytest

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
from ai_trainer.domain.exercises import (
    ExerciseCandidate,
    ExerciseLabel,
    ExerciseMeasure,
    ExercisePick,
)
from ai_trainer.domain.sports.gym.machines import (
    MachineCandidate,
    MachineDescription,
    MachineExercise,
    MachinePick,
    MachinePickOutcome,
    MachineReading,
    UnknownMachineError,
    default_machine_label,
    default_measure_for_machine,
    equipment_for_machine,
    machine_query,
)
from ai_trainer.domain.sports.gym.payload import GymSet, Load
from ai_trainer.domain.training import SessionDraft
from tests.chat_support import (
    EXERCISE_QUESTION_TEMPLATE,
    EXERCISE_QUESTION_TEXT,
    MACHINE_QUESTION_TEMPLATE,
    MACHINE_QUESTION_TEXT,
    NOT_A_MACHINE_QUESTION_TEMPLATE,
    NOT_A_MACHINE_QUESTION_TEXT,
)

_USER = uuid4()
_OTHER_USER = uuid4()
_EXERCISE_LIMITS = ResolutionLimits(near_match=0.75, candidate_floor=0.25, shortlist_size=4)
_MACHINE_LIMITS = MachineResolutionLimits(match_threshold=0.25, shortlist_size=4)

_LEG_PRESS_EX = ExerciseCandidate(
    id=uuid4(),
    name="Sled 45° Leg Press",
    equipment="sled machine",
    target="quads",
    how="Press the sled up.",
)
_CALF_PRESS_EX = ExerciseCandidate(
    id=uuid4(),
    name="Sled Calf Press",
    equipment="sled machine",
    target="calves",
    how="Push with your toes.",
)


class _FakeMachineRepo:
    def __init__(
        self,
        machines: Sequence[MachineCandidate] = (),
        *,
        logged: Mapping[UUID, Sequence[MachineExercise]] | None = None,
        labels: Collection[str] | None = None,
    ) -> None:
        self.machines = list(machines)
        self.logged = dict(logged or {})
        self._labels = (
            frozenset(label.lower() for label in labels)
            if labels is not None
            else frozenset(m.label.lower() for m in machines)
        )
        self.shortlisted: list[tuple[UUID, str, float, int]] = []
        self.gets: list[tuple[UUID, UUID]] = []

    async def shortlist(
        self, user_id: UUID, query: str, *, threshold: float, limit: int
    ) -> Sequence[MachineCandidate]:
        self.shortlisted.append((user_id, query, threshold, limit))
        return self.machines[:limit]

    async def get(self, user_id: UUID, machine_id: UUID) -> MachineCandidate | None:
        self.gets.append((user_id, machine_id))
        return next((m for m in self.machines if m.id == machine_id), None)

    async def label_set(self, user_id: UUID) -> frozenset[str]:
        return self._labels

    async def exercises_on_machine(
        self, user_id: UUID, machine_id: UUID
    ) -> Sequence[MachineExercise]:
        return list(self.logged.get(machine_id, ()))

    async def rename(
        self, user_id: UUID, machine_id: UUID, label: str, *, updated_at: datetime
    ) -> MachineCandidate:
        raise NotImplementedError


class _FakeMachinePicker:
    decision_id = "machine_pick"
    decision_version = 1

    def __init__(self, result: MachinePick | None = None) -> None:
        self.result = result or MachinePick(outcome=MachinePickOutcome.ASK)
        self.calls: list[tuple[UUID, MachineDescription, tuple[MachineCandidate, ...]]] = []

    async def pick(
        self,
        user_id: UUID,
        reading: MachineDescription,
        candidates: Sequence[MachineCandidate],
    ) -> MachinePick:
        self.calls.append((user_id, reading, tuple(candidates)))
        return self.result


class _FakeExerciseNames:
    def __init__(
        self,
        *,
        aliases: Mapping[str, UUID] | None = None,
        by_name: Mapping[str, Sequence[ExerciseCandidate]] | None = None,
        candidates: Sequence[ExerciseCandidate] = (),
    ) -> None:
        self.aliases = dict(aliases or {})
        self.by_name = dict(by_name or {})
        self.candidates = list(candidates)
        self.shortlisted: list[tuple[str, str, frozenset[str] | None]] = []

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
        eq = frozenset(equipment) if equipment is not None else None
        self.shortlisted.append((name, measure, eq))
        pool = list(self.by_name.get(name, self.candidates))
        if eq:
            narrowed = [c for c in pool if c.equipment in eq]
            if narrowed:
                pool = narrowed
        return pool[:limit]

    async def labels(
        self, user_id: UUID, *, named: Mapping[str, UUID], near: float
    ) -> Mapping[str, ExerciseLabel]:
        return {}


class _FakeExercisePicker:
    decision_id = "exercise_shortlist"
    decision_version = 1

    def __init__(self, pick_result: ExercisePick | None = None) -> None:
        self.pick_result = pick_result or ExercisePick()
        self.calls: list[tuple[UUID, str, tuple[ExerciseCandidate, ...]]] = []

    async def pick(
        self, user_id: UUID, name: str, candidates: Sequence[ExerciseCandidate]
    ) -> ExercisePick:
        self.calls.append((user_id, name, tuple(candidates)))
        return self.pick_result


def _resolver(
    machines: _FakeMachineRepo | None = None,
    machine_picker: _FakeMachinePicker | None = None,
    exercise_names: _FakeExerciseNames | None = None,
    exercise_picker: _FakeExercisePicker | None = None,
) -> ResolveMachine:
    exercises = ResolveExercises(
        exercise_names or _FakeExerciseNames(),
        exercise_picker or _FakeExercisePicker(),
        question=lambda: FixedReply(
            text=EXERCISE_QUESTION_TEXT, template=EXERCISE_QUESTION_TEMPLATE
        ),
        limits=_EXERCISE_LIMITS,
    )
    return ResolveMachine(
        machines or _FakeMachineRepo(),
        machine_picker or _FakeMachinePicker(),
        exercises,
        machine_question=lambda: FixedReply(
            text=MACHINE_QUESTION_TEXT, template=MACHINE_QUESTION_TEMPLATE
        ),
        not_a_machine_question=lambda: FixedReply(
            text=NOT_A_MACHINE_QUESTION_TEXT, template=NOT_A_MACHINE_QUESTION_TEMPLATE
        ),
        limits=_MACHINE_LIMITS,
    )


async def test_reading_matching_saved_machine_with_one_logged_exercise_drafts_both() -> None:
    """AC 1: reading matching one saved machine with one logged exercise drafts both, no card."""
    saved = MachineCandidate(
        id=uuid4(),
        label="Technogym leg press",
        kind="leg press",
        brand="Technogym",
        model="Selection 900",
        last_used_at=datetime(2026, 11, 20, 18, 0, tzinfo=UTC),
    )
    logged = MachineExercise(
        id=_LEG_PRESS_EX.id,
        name=_LEG_PRESS_EX.name,
        default_measure=ExerciseMeasure.LOAD_REPS,
        equipment="sled machine",
        target="quads",
        how=_LEG_PRESS_EX.how,
    )
    repo = _FakeMachineRepo([saved], logged={saved.id: [logged]})
    picker = _FakeMachinePicker(MachinePick(outcome=MachinePickOutcome.MACHINE, machine=saved))
    ex_names = _FakeExerciseNames()
    ex_picker = _FakeExercisePicker()
    reading = MachineReading(
        is_machine=True,
        kind="leg press",
        brand="Technogym",
        model="Selection 900",
        likely_exercises=["Leg Press"],
    )

    result = await _resolver(repo, picker, ex_names, ex_picker).resolve(
        _USER, reading, timezone="Europe/Warsaw"
    )

    assert isinstance(result, MachineDrafted)
    assert result.clarification is None
    [entry] = result.payload.activities
    assert entry.machine_id == saved.id
    assert entry.machine_new is None
    assert entry.exercise_id == _LEG_PRESS_EX.id
    assert entry.name_as_typed == _LEG_PRESS_EX.name
    assert entry.measure == "load_reps"
    assert entry.sets == [GymSet()]
    assert ex_names.shortlisted == []
    assert ex_picker.calls == []


async def test_kind_only_reading_with_two_machines_returns_choice_card_with_new_machine() -> None:
    """AC 2: kind-only reading with two leg presses asks with both (name + local last use) + New."""
    first = MachineCandidate(
        id=uuid4(),
        label="Technogym leg press",
        kind="leg press",
        brand="Technogym",
        model=None,
        # 23:30 UTC on 2026-11-20 is 2026-11-21 00:30 in Europe/Warsaw (ADR-0014).
        last_used_at=datetime(2026, 11, 20, 23, 30, tzinfo=UTC),
    )
    second = MachineCandidate(
        id=uuid4(),
        label="Hammer Strength leg press",
        kind="leg press",
        brand="Hammer Strength",
        model=None,
        last_used_at=None,
    )
    repo = _FakeMachineRepo([first, second])
    # Even if a picker returned MACHINE, kind-only is never confident (ADR-0037 invariant 5).
    picker = _FakeMachinePicker(MachinePick(outcome=MachinePickOutcome.MACHINE, machine=first))
    reading = MachineReading(
        is_machine=True,
        kind="leg press",
        likely_exercises=["Leg Press"],
    )

    result = await _resolver(repo, picker).resolve(_USER, reading, timezone="Europe/Warsaw")

    assert isinstance(result, MachineChoice)
    assert result.purpose == MACHINE_PURPOSE
    assert result.clarification.question == MACHINE_QUESTION_TEXT
    assert result.clarification.allow_free_text is False
    assert [opt.id for opt in result.clarification.options] == [
        str(first.id),
        str(second.id),
        NEW_MACHINE_OPTION,
    ]
    assert [opt.copy_key for opt in result.clarification.options] == [
        MACHINE_CANDIDATE_COPY_KEY,
        MACHINE_CANDIDATE_COPY_KEY,
        MACHINE_NEW_COPY_KEY,
    ]
    assert result.clarification.options[0].params == {
        "label": "Technogym leg press",
        "last_used": "2026-11-21",
    }
    assert result.clarification.options[1].params == {
        "label": "Hammer Strength leg press",
        "last_used": "",
    }
    assert result.clarification.options[2].params == {"label": "Leg press"}


@pytest.mark.parametrize(
    "reading",
    [
        MachineReading(is_machine=False),
        MachineReading(is_machine=True, kind="leg press", likely_exercises=[]),
    ],
    ids=["not_a_machine", "no_likely_exercises"],
)
async def test_not_a_machine_or_empty_exercises_returns_not_a_machine_choice_card(
    reading: MachineReading,
) -> None:
    """AC 3: is_machine false or empty likely_exercises asks Type / Try another with no DB/Jev."""
    repo = _FakeMachineRepo()
    picker = _FakeMachinePicker()
    ex_names = _FakeExerciseNames()
    ex_picker = _FakeExercisePicker()

    result = await _resolver(repo, picker, ex_names, ex_picker).resolve(
        _USER, reading, timezone="Europe/Warsaw"
    )

    assert isinstance(result, MachineChoice)
    assert result.purpose == NOT_A_MACHINE_PURPOSE
    assert result.clarification.question == NOT_A_MACHINE_QUESTION_TEXT
    assert result.clarification.allow_free_text is False
    assert [(opt.id, opt.copy_key) for opt in result.clarification.options] == [
        (TYPE_EXERCISE_OPTION, TYPE_EXERCISE_COPY_KEY),
        (TRY_ANOTHER_PHOTO_OPTION, TRY_ANOTHER_PHOTO_COPY_KEY),
    ]
    assert repo.shortlisted == []
    assert picker.calls == []
    assert ex_names.shortlisted == []
    assert ex_picker.calls == []


async def test_new_machine_clashing_label_gets_suffix() -> None:
    """AC 4: a new machine whose prefilled label clashes case-insensitively gets ' 2'."""
    repo = _FakeMachineRepo([], labels=["TECHNOGYM LEG PRESS"])
    picker = _FakeMachinePicker()
    ex_names = _FakeExerciseNames(candidates=[_LEG_PRESS_EX])
    ex_picker = _FakeExercisePicker(ExercisePick(chosen=_LEG_PRESS_EX))
    reading = MachineReading(
        is_machine=True,
        kind="leg press",
        brand="Technogym",
        description="45-degree plate-loaded leg press.",
        likely_exercises=["Leg Press"],
    )

    result = await _resolver(repo, picker, ex_names, ex_picker).resolve(
        _USER, reading, timezone="Europe/Warsaw"
    )

    assert isinstance(result, MachineDrafted)
    assert result.clarification is None
    assert picker.calls == []  # No saved candidates -> Jev machine_pick not called
    [entry] = result.payload.activities
    assert entry.machine_id is None
    assert entry.machine_new is not None
    assert entry.machine_new.label == "Technogym leg press 2"
    assert entry.machine_new.kind == "leg press"
    assert entry.machine_new.brand == "Technogym"
    assert entry.machine_new.description == "45-degree plate-loaded leg press."
    assert entry.exercise_id == _LEG_PRESS_EX.id
    assert entry.jev_pick is True


async def test_confident_new_machine_pick_drafts_new_machine_and_uses_alias_first() -> None:
    saved = MachineCandidate(
        id=uuid4(),
        label="Life Fitness leg press",
        kind="leg press",
        brand="Life Fitness",
        model=None,
    )
    repo = _FakeMachineRepo([saved])
    picker = _FakeMachinePicker(MachinePick(outcome=MachinePickOutcome.NEW))
    ex_names = _FakeExerciseNames(aliases={"Leg Press": _LEG_PRESS_EX.id})
    ex_picker = _FakeExercisePicker()
    reading = MachineReading(
        is_machine=True,
        kind="leg press",
        brand="Technogym",
        likely_exercises=["Leg Press"],
    )
    sets = [GymSet(reps=10, load=Load(original="60kg", value=60, unit="kg", kg=60))]

    result = await _resolver(repo, picker, ex_names, ex_picker).resolve(
        _USER, reading, timezone="Europe/Warsaw", sets=sets
    )

    assert isinstance(result, MachineDrafted)
    assert result.clarification is None
    [entry] = result.payload.activities
    assert entry.machine_new is not None
    assert entry.machine_new.label == "Technogym leg press"
    assert entry.exercise_id == _LEG_PRESS_EX.id
    assert entry.jev_pick is False
    assert entry.sets == sets
    assert ex_names.shortlisted == []
    assert ex_picker.calls == []


async def test_multiple_logged_exercises_on_machine_asks_with_logged_exercises() -> None:
    saved = MachineCandidate(
        id=uuid4(),
        label="Technogym leg press",
        kind="leg press",
        brand="Technogym",
        model=None,
    )
    logged = [
        MachineExercise(
            id=_LEG_PRESS_EX.id,
            name=_LEG_PRESS_EX.name,
            default_measure=ExerciseMeasure.LOAD_REPS,
            how=_LEG_PRESS_EX.how,
        ),
        MachineExercise(
            id=_CALF_PRESS_EX.id,
            name=_CALF_PRESS_EX.name,
            default_measure=ExerciseMeasure.LOAD_REPS,
            how=_CALF_PRESS_EX.how,
        ),
    ]
    repo = _FakeMachineRepo([saved], logged={saved.id: logged})
    picker = _FakeMachinePicker(MachinePick(outcome=MachinePickOutcome.MACHINE, machine=saved))
    reading = MachineReading(
        is_machine=True,
        kind="leg press",
        brand="Technogym",
        likely_exercises=["Leg Press", "Calf Press"],
    )

    result = await _resolver(repo, picker).resolve(_USER, reading, timezone="Europe/Warsaw")

    assert isinstance(result, MachineDrafted)
    assert result.clarification is not None
    assert result.clarification.subject == "Leg Press"
    assert [opt.id for opt in result.clarification.options] == [
        str(_LEG_PRESS_EX.id),
        str(_CALF_PRESS_EX.id),
        KEEP_NAME_OPTION,
    ]
    [entry] = result.payload.activities
    assert entry.machine_id == saved.id
    assert entry.exercise_id is None
    assert entry.name_as_typed == "Leg Press"


async def test_resolve_with_machine_and_resolve_as_new_resume_after_choice() -> None:
    saved = MachineCandidate(
        id=uuid4(),
        label="Technogym leg press",
        kind="leg press",
        brand="Technogym",
        model=None,
    )
    repo = _FakeMachineRepo([saved])
    ex_names = _FakeExerciseNames(
        by_name={"Unknown Move": (), "Leg Press": (_LEG_PRESS_EX,)},
    )
    ex_picker = _FakeExercisePicker(ExercisePick(scores={_LEG_PRESS_EX.id: 0.4}))
    reading = MachineReading(
        is_machine=True,
        kind="leg press",
        likely_exercises=["Unknown Move", "Leg Press"],
    )
    resolver = _resolver(repo, exercise_names=ex_names, exercise_picker=ex_picker)

    with_saved = await resolver.resolve_with_machine(_USER, reading, machine_id=saved.id)
    assert with_saved.clarification is not None
    assert with_saved.clarification.subject == "Leg Press"
    assert with_saved.payload.activities[0].machine_id == saved.id
    assert with_saved.payload.activities[0].candidate_scores == {_LEG_PRESS_EX.id: 0.4}
    assert ex_names.shortlisted[-1][2] == frozenset({"sled machine", "leverage machine"})

    as_new = await resolver.resolve_as_new(_USER, reading)
    assert as_new.payload.activities[0].machine_new is not None
    assert as_new.payload.activities[0].machine_new.label == "Leg press"

    with pytest.raises(UnknownMachineError):
        await resolver.resolve_with_machine(_USER, reading, machine_id=uuid4())


async def test_resolve_as_new_and_with_machine_reject_invalid_reading() -> None:
    saved = MachineCandidate(
        id=uuid4(), label="Leg press", kind="leg press", brand=None, model=None
    )
    resolver = _resolver(_FakeMachineRepo([saved]))

    with pytest.raises(ValueError, match="machine reading"):
        await resolver.resolve_as_new(_USER, MachineReading(is_machine=False))

    with pytest.raises(ValueError, match="machine reading"):
        await resolver.resolve_with_machine(
            _USER,
            MachineReading(is_machine=True, kind="leg press", likely_exercises=[]),
            machine_id=saved.id,
        )


async def test_empty_catalogue_shortlist_skips_exercise_jev_and_offers_keep() -> None:
    ex_names = _FakeExerciseNames(candidates=())
    ex_picker = _FakeExercisePicker()
    reading = MachineReading(
        is_machine=True,
        kind="stair climber",
        likely_exercises=["Stair Climbing"],
    )

    result = await _resolver(exercise_names=ex_names, exercise_picker=ex_picker).resolve(
        _USER, reading, timezone="Europe/Warsaw"
    )

    assert isinstance(result, MachineDrafted)
    assert ex_picker.calls == []
    assert result.clarification is not None
    assert [opt.id for opt in result.clarification.options] == [KEEP_NAME_OPTION]
    assert result.payload.activities[0].measure == "time"


def test_domain_helpers_cover_query_labels_equipment_and_measures() -> None:
    branded = MachineDescription(
        kind="leg press", brand="Technogym", model="Selection 900", description=None
    )
    kind_only = MachineDescription(kind="leg press", brand=None, model=None, description=None)

    assert machine_query(branded) == "leg press Technogym Selection 900"
    assert machine_query(kind_only) == "leg press"
    assert default_machine_label(branded) == "Technogym Selection 900 leg press"
    assert default_machine_label(kind_only) == "Leg press"
    assert equipment_for_machine("smith machine") == frozenset({"smith machine"})
    assert equipment_for_machine("functional trainer") == frozenset({"cable"})
    assert equipment_for_machine("leg press") == frozenset({"sled machine", "leverage machine"})
    assert equipment_for_machine("arm bike") == frozenset({"upper body ergometer"})
    assert equipment_for_machine("stationary bike") == frozenset({"stationary bike"})
    assert equipment_for_machine("treadmill") == frozenset()
    assert "leverage machine" in equipment_for_machine("chest press")
    assert default_measure_for_machine("treadmill") == "time"
    assert default_measure_for_machine("chest press") == "load_reps"


async def test_resolve_exercises_narrows_shortlist_by_machine_new_kind() -> None:
    """`ResolveExercises._shortlist` uses `equipment_for_machine` when `machine_new` is present."""
    from ai_trainer.domain.sports.gym.payload import Exercise, GymPayload, MachineNew

    names = _FakeExerciseNames(candidates=[_LEG_PRESS_EX])
    picker = _FakeExercisePicker()
    exercises = ResolveExercises(
        names,
        picker,
        question=lambda: FixedReply(
            text=EXERCISE_QUESTION_TEXT, template=EXERCISE_QUESTION_TEMPLATE
        ),
        limits=_EXERCISE_LIMITS,
    )
    draft = SessionDraft(
        occurred_on=date(2026, 10, 2),
        date_source="assumed_today",
        timezone="Europe/Warsaw",
        payload=GymPayload(
            activities=[
                Exercise(
                    name_as_typed="Leg Press",
                    measure="load_reps",
                    sets=[GymSet()],
                    machine_new=MachineNew(label="Leg press", kind="leg press"),
                )
            ]
        ).model_dump(mode="json"),
    )

    await exercises.next_question(_USER, draft)

    assert names.shortlisted == [
        ("Leg Press", "load_reps", frozenset({"sled machine", "leverage machine"}))
    ]
