"""Resolve a gym machine photo into a draft or choice card, machine first (B48, B49, ADR-0037).

Step 0 compares the reading's kind, brand and model with the athlete's `athlete_machines.match_text`
by trigram above `machine_match_threshold`, then asks Jev's `machine_pick` when candidates exist.
Step 1 checks exercises logged on that machine before falling back to ADR-0031 with equipment
narrowing. Nothing here writes: a machine row and its link are created only on confirm."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol, assert_never
from uuid import UUID
from zoneinfo import ZoneInfo

from ai_trainer.application.exercise_resolution import ResolveExercises, as_exercise_candidate
from ai_trainer.application.ports.conversation import FixedReply
from ai_trainer.application.ports.machine_picker import MachinePickerPort
from ai_trainer.application.ports.machines import MachineRepositoryPort
from ai_trainer.domain.clarification import (
    MACHINE_CANDIDATE_COPY_KEY,
    MACHINE_NEW_COPY_KEY,
    MACHINE_PURPOSE,
    NEW_MACHINE_OPTION,
    NOT_A_MACHINE_PURPOSE,
    TRY_ANOTHER_PHOTO_COPY_KEY,
    TRY_ANOTHER_PHOTO_OPTION,
    TYPE_EXERCISE_COPY_KEY,
    TYPE_EXERCISE_OPTION,
    ChoiceOption,
    Clarification,
)
from ai_trainer.domain.conversation import LOG_KIND
from ai_trainer.domain.exercises import ExerciseMeasure
from ai_trainer.domain.sports.gym.machines import (
    MachineCandidate,
    MachineDescription,
    MachinePickOutcome,
    MachineReading,
    UnknownMachineError,
    default_machine_label,
    default_measure_for_machine,
    equipment_for_machine,
    machine_query,
    suffixed,
)
from ai_trainer.domain.sports.gym.names import GYM_SPORT_ID
from ai_trainer.domain.sports.gym.payload import (
    Exercise,
    GymPayload,
    GymSet,
    MachineNew,
    Measure,
    first_given,
    measure_of,
)

_MEASURES: Mapping[ExerciseMeasure, Measure] = {
    ExerciseMeasure.LOAD_REPS: "load_reps",
    ExerciseMeasure.REPS: "reps",
    ExerciseMeasure.TIME: "time",
    ExerciseMeasure.DISTANCE: "distance",
    ExerciseMeasure.DISTANCE_TIME: "distance_time",
    ExerciseMeasure.BAND_REPS: "band_reps",
}


@dataclass(frozen=True, slots=True)
class MachineResolutionLimits:
    """From `Settings`: trigram match threshold and shortlist cap (ADR-0037)."""

    match_threshold: float
    shortlist_size: int


@dataclass(frozen=True, slots=True)
class MachineDrafted:
    """A resolved machine photo as a payload-v9 gym draft, with an optional exercise card."""

    payload: GymPayload
    clarification: Clarification | None = None


@dataclass(frozen=True, slots=True)
class MachineChoice:
    """A choice card asked before any draft exists (machine disambiguation or not a machine)."""

    purpose: Literal["machine", "not_a_machine"]
    clarification: Clarification


type MachineResolution = MachineDrafted | MachineChoice


class MachineResolverPort(Protocol):
    """Resolves a machine photo reading into a gym draft or choice card (ADR-0037)."""

    async def resolve(
        self,
        user_id: UUID,
        reading: MachineReading,
        *,
        timezone: str,
        sets: Sequence[GymSet] | None = None,
    ) -> MachineResolution: ...

    async def resolve_with_machine(
        self,
        user_id: UUID,
        reading: MachineReading,
        *,
        machine_id: UUID,
        sets: Sequence[GymSet] | None = None,
    ) -> MachineDrafted: ...

    async def resolve_as_new(
        self,
        user_id: UUID,
        reading: MachineReading,
        *,
        sets: Sequence[GymSet] | None = None,
    ) -> MachineDrafted: ...


def _machine_option(candidate: MachineCandidate, zone: ZoneInfo) -> ChoiceOption:
    last_used = (
        f"{candidate.last_used_at.astimezone(zone):%Y-%m-%d}"
        if candidate.last_used_at is not None
        else ""
    )
    return ChoiceOption(
        id=str(candidate.id),
        copy_key=MACHINE_CANDIDATE_COPY_KEY,
        params={"label": candidate.label, "last_used": last_used},
    )


def _require_reading(reading: MachineReading) -> MachineDescription:
    desc = reading.to_description()
    if desc is None or not reading.likely_exercises:
        raise ValueError("a machine reading with at least one likely exercise is required")
    return desc


class ResolveMachine:
    """Resolves a machine photo reading, machine first, then exercise (ADR-0037)."""

    def __init__(
        self,
        machines: MachineRepositoryPort,
        machine_picker: MachinePickerPort,
        exercises: ResolveExercises,
        *,
        machine_question: Callable[[], FixedReply],
        not_a_machine_question: Callable[[], FixedReply],
        limits: MachineResolutionLimits,
    ) -> None:
        self._machines = machines
        self._machine_picker = machine_picker
        self._exercises = exercises
        self._machine_question = machine_question
        self._not_a_machine_question = not_a_machine_question
        self._limits = limits

    async def resolve(
        self,
        user_id: UUID,
        reading: MachineReading,
        *,
        timezone: str,
        sets: Sequence[GymSet] | None = None,
    ) -> MachineResolution:
        desc = reading.to_description()
        if desc is None or not reading.likely_exercises:
            return self._not_a_machine_choice()
        candidates = await self._machines.shortlist(
            user_id,
            machine_query(desc),
            threshold=self._limits.match_threshold,
            limit=self._limits.shortlist_size,
        )
        if not candidates:
            machine_new = await self._new_machine(user_id, desc)
            return await self._draft_exercise(
                user_id,
                reading.likely_exercises,
                machine_id=None,
                machine_new=machine_new,
                machine_kind=desc.kind,
                sets=sets,
            )
        pick = await self._machine_picker.pick(user_id, desc, candidates)
        outcome = pick.outcome if desc.has_printed_identity else MachinePickOutcome.ASK
        match outcome:
            case MachinePickOutcome.MACHINE:
                assert pick.machine is not None  # validated by MachinePick
                return await self._draft_exercise(
                    user_id,
                    reading.likely_exercises,
                    machine_id=pick.machine.id,
                    machine_new=None,
                    machine_kind=pick.machine.kind,
                    sets=sets,
                )
            case MachinePickOutcome.NEW:
                machine_new = await self._new_machine(user_id, desc)
                return await self._draft_exercise(
                    user_id,
                    reading.likely_exercises,
                    machine_id=None,
                    machine_new=machine_new,
                    machine_kind=desc.kind,
                    sets=sets,
                )
            case MachinePickOutcome.ASK:
                taken = await self._machines.label_set(user_id)
                new_label = suffixed(default_machine_label(desc), taken)
                return self._machine_choice(candidates, new_label=new_label, timezone=timezone)
            case _:  # pragma: no cover -- exhaustive over MachinePickOutcome
                assert_never(outcome)

    async def resolve_with_machine(
        self,
        user_id: UUID,
        reading: MachineReading,
        *,
        machine_id: UUID,
        sets: Sequence[GymSet] | None = None,
    ) -> MachineDrafted:
        """Resume after the athlete picked one of their saved machines on the choice card."""
        _require_reading(reading)
        machine = await self._machines.get(user_id, machine_id)
        if machine is None:
            raise UnknownMachineError(machine_id)
        return await self._draft_exercise(
            user_id,
            reading.likely_exercises,
            machine_id=machine.id,
            machine_new=None,
            machine_kind=machine.kind,
            sets=sets,
        )

    async def resolve_as_new(
        self,
        user_id: UUID,
        reading: MachineReading,
        *,
        sets: Sequence[GymSet] | None = None,
    ) -> MachineDrafted:
        """Resume after the athlete tapped 'New machine' on the choice card."""
        desc = _require_reading(reading)
        machine_new = await self._new_machine(user_id, desc)
        return await self._draft_exercise(
            user_id,
            reading.likely_exercises,
            machine_id=None,
            machine_new=machine_new,
            machine_kind=desc.kind,
            sets=sets,
        )

    async def _new_machine(self, user_id: UUID, desc: MachineDescription) -> MachineNew:
        taken = await self._machines.label_set(user_id)
        return MachineNew(
            label=suffixed(default_machine_label(desc), taken),
            kind=desc.kind,
            brand=desc.brand,
            model=desc.model,
            description=desc.description,
        )

    def _not_a_machine_choice(self) -> MachineChoice:
        return MachineChoice(
            purpose=NOT_A_MACHINE_PURPOSE,
            clarification=Clarification(
                question=self._not_a_machine_question().text,
                options=(
                    ChoiceOption(id=TYPE_EXERCISE_OPTION, copy_key=TYPE_EXERCISE_COPY_KEY),
                    ChoiceOption(id=TRY_ANOTHER_PHOTO_OPTION, copy_key=TRY_ANOTHER_PHOTO_COPY_KEY),
                ),
                allow_free_text=False,
                pending=LOG_KIND,
                sport=GYM_SPORT_ID,
            ),
        )

    def _machine_choice(
        self, candidates: Sequence[MachineCandidate], *, new_label: str, timezone: str
    ) -> MachineChoice:
        zone = ZoneInfo(timezone)
        return MachineChoice(
            purpose=MACHINE_PURPOSE,
            clarification=Clarification(
                question=self._machine_question().text,
                options=(
                    *(_machine_option(candidate, zone) for candidate in candidates),
                    ChoiceOption(
                        id=NEW_MACHINE_OPTION,
                        copy_key=MACHINE_NEW_COPY_KEY,
                        params={"label": new_label},
                    ),
                ),
                allow_free_text=False,
                pending=LOG_KIND,
                sport=GYM_SPORT_ID,
            ),
        )

    async def _draft_exercise(
        self,
        user_id: UUID,
        likely_exercises: Sequence[str],
        *,
        machine_id: UUID | None,
        machine_new: MachineNew | None,
        machine_kind: str,
        sets: Sequence[GymSet] | None,
    ) -> MachineDrafted:
        draft_sets = list(sets) if sets else [GymSet()]
        given = first_given(draft_sets)
        if machine_id is not None:
            logged = await self._machines.exercises_on_machine(user_id, machine_id)
            if len(logged) == 1:
                only = logged[0]
                measure = (
                    measure_of(given) if given is not None else _MEASURES[only.default_measure]
                )
                entry = Exercise(
                    exercise_id=only.id,
                    name_as_typed=only.name,
                    measure=measure,
                    sets=draft_sets,
                    machine_id=machine_id,
                )
                return MachineDrafted(payload=GymPayload(activities=[entry]))
            if len(logged) > 1:
                measure = (
                    measure_of(given)
                    if given is not None
                    else default_measure_for_machine(machine_kind)
                )
                primary = likely_exercises[0]
                candidates = [
                    as_exercise_candidate(ex) for ex in logged[: self._limits.shortlist_size]
                ]
                entry = Exercise(
                    name_as_typed=primary,
                    measure=measure,
                    sets=draft_sets,
                    machine_id=machine_id,
                )
                return MachineDrafted(
                    payload=GymPayload(activities=[entry]),
                    clarification=self._exercises.question_for(primary, candidates),
                )
        measure = (
            measure_of(given) if given is not None else default_measure_for_machine(machine_kind)
        )
        match = await self._exercises.resolve_names(
            user_id,
            likely_exercises,
            measure=measure,
            equipment=equipment_for_machine(machine_kind) or None,
        )
        entry = Exercise(
            exercise_id=match.exercise_id,
            jev_pick=match.jev_pick,
            candidate_scores=dict(match.candidate_scores),
            name_as_typed=match.name_as_typed,
            measure=measure,
            sets=draft_sets,
            machine_id=machine_id,
            machine_new=machine_new,
        )
        return MachineDrafted(
            payload=GymPayload(activities=[entry]), clarification=match.clarification
        )
