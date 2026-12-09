"""Fill a gym draft's machine context from the athlete's history (B49, B50, ADR-0037, #685).

Reads the athlete's usual machine per exercise and their latest entry on a selected machine,
never modifying typed or blank sets and never writing to the database before draft confirm."""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from fractions import Fraction
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from ai_trainer.application.ports.machines import MachineContextPort
from ai_trainer.domain.exercises import ExerciseEntry, LoggedSet
from ai_trainer.domain.sports.gym.digest import TIMES, restates_kg
from ai_trainer.domain.sports.gym.machines import ExerciseMachineCount
from ai_trainer.domain.sports.gym.pace import clock_text
from ai_trainer.domain.sports.gym.payload import Exercise, GymPayload

_SHARE_RANGE_ERROR = "usual_machine_share must be in (0, 1]"


class LastOnMachine(BaseModel):
    """The athlete's latest entry on a machine and its draft-card reference line (B50)."""

    model_config = ConfigDict(frozen=True)

    entry: ExerciseEntry
    summary: str


class DraftMachineContext(BaseModel):
    """A gym draft with usual machines prefilled and each machine's last-time reference line."""

    model_config = ConfigDict(frozen=True)

    payload: GymPayload
    last_time_by_index: Mapping[int, LastOnMachine]


def _check_share(share: float) -> None:
    if not 0 < share <= 1:
        raise ValueError(_SHARE_RANGE_ERROR)


def _number(value: float) -> str:
    return f"{round(value, 2):g}"


def _load_text(logged: LoggedSet, implements: int | None) -> str | None:
    if logged.load_kg is None:
        return None
    if logged.load_original is not None and not restates_kg(logged.load_original, logged.load_kg):
        load = logged.load_original
    else:
        load = f"{_number(logged.load_kg)} kg"
    return f"{implements}{TIMES}{load}" if implements is not None and implements > 1 else load


def _distance_text(metres: float) -> str:
    return f"{_number(metres / 1000)} km" if metres >= 1000 else f"{_number(metres)} m"


def _duration_text(seconds: int) -> str:
    return clock_text(seconds) if seconds >= 60 else f"{seconds} s"


def _settings_list(logged: LoggedSet) -> list[str]:
    settings: list[str] = []
    if logged.incline_pct is not None:
        settings.append(f"incline {_number(logged.incline_pct)}%")
    if logged.machine_level is not None:
        settings.append(f"level {logged.machine_level}")
    if logged.watts is not None:
        settings.append(f"{logged.watts} W")
    return settings


def _quantity_text(logged: LoggedSet, *, compact_reps: bool) -> str | None:
    if logged.distance_m is not None and logged.duration_s is not None:
        return f"{_distance_text(logged.distance_m)} in {_duration_text(logged.duration_s)}"
    if logged.duration_s is not None:
        return _duration_text(logged.duration_s)
    if logged.distance_m is not None:
        return _distance_text(logged.distance_m)
    if logged.reps is not None:
        if compact_reps:
            return str(logged.reps)
        return f"{logged.reps} {'rep' if logged.reps == 1 else 'reps'}"
    return None


def _uniform_key(logged: LoggedSet) -> tuple[object, ...]:
    return (
        logged.reps,
        logged.load_kg,
        logged.load_original,
        logged.duration_s,
        logged.distance_m,
        logged.band_label,
        logged.incline_pct,
        logged.machine_level,
        logged.watts,
    )


def _format_uniform(sets: Sequence[LoggedSet], *, per_side: bool, implements: int | None) -> str:
    first = sets[0]
    count = len(sets)
    qty = _quantity_text(first, compact_reps=count > 1)
    load = _load_text(first, implements)
    band = f"{first.band_label} band" if first.band_label is not None else None
    settings = _settings_list(first)
    if qty is None and load is None and band is None and not settings:
        return f"{count} sets" if count > 1 else ""
    head = (
        f"{count}{TIMES}{qty}"
        if qty is not None and count > 1
        else (qty if qty is not None else (f"{count} sets" if count > 1 else ""))
    )
    if load is not None:
        head = f"{head} at {load}" if head else load
    if per_side and head:
        head = f"{head} each side"
    return ", ".join(part for part in (head, band, *settings) if part)


def _format_varied_set(logged: LoggedSet, *, implements: int | None) -> str:
    qty = _quantity_text(logged, compact_reps=logged.load_kg is not None)
    load = _load_text(logged, implements)
    main = f"{qty} at {load}" if qty and load else (qty or load or "")
    band = f"{logged.band_label} band" if logged.band_label is not None else None
    aside = [part for part in (band, *_settings_list(logged)) if part]
    if main and aside:
        return f"{main} ({', '.join(aside)})"
    return main or ", ".join(aside)


def _format_varied(sets: Sequence[LoggedSet], *, per_side: bool, implements: int | None) -> str:
    items = [item for s in sets if (item := _format_varied_set(s, implements=implements))]
    joined = " \N{MIDDLE DOT} ".join(items)
    return f"{joined} each side" if joined and per_side else joined


def format_last_time(entry: ExerciseEntry) -> str:
    """Format a past entry as the draft card's reference line without inventing missing values."""
    day = entry.occurred_on.isoformat()
    if not entry.sets:
        return day
    first_key = _uniform_key(entry.sets[0])
    if all(_uniform_key(s) == first_key for s in entry.sets[1:]):
        summary = _format_uniform(entry.sets, per_side=entry.per_side, implements=entry.implements)
    else:
        summary = _format_varied(entry.sets, per_side=entry.per_side, implements=entry.implements)
    return f"{summary}, {day}" if summary else day


def usual_machine_id(counts: Sequence[ExerciseMachineCount], *, share: float) -> UUID | None:
    """Return the unique machine holding at least `share` of all entries (including unlinked
    entries in the denominator), or `None` when none qualifies or two tie."""
    _check_share(share)
    total = sum(count.entries for count in counts)
    if total == 0:
        return None
    by_machine: dict[UUID, int] = defaultdict(int)
    for count in counts:
        if count.machine_id is not None:
            by_machine[count.machine_id] += count.entries
    threshold = Fraction(str(share))
    winners = [
        machine_id
        for machine_id, entries in by_machine.items()
        if Fraction(entries, total) >= threshold
    ]
    return winners[0] if len(winners) == 1 else None


def _is_eligible_for_prefill(exercise: Exercise) -> bool:
    return (
        exercise.exercise_id is not None
        and exercise.machine_id is None
        and exercise.machine_new is None
    )


class MachineContext:
    """Reads usual machines and last-time summaries for a gym draft without writing anything."""

    def __init__(self, machines: MachineContextPort, *, usual_machine_share: float) -> None:
        _check_share(usual_machine_share)
        self._machines = machines
        self._usual_machine_share = usual_machine_share

    async def last_on_machine(
        self, user_id: UUID, *, machine_id: UUID, exercise_id: UUID
    ) -> LastOnMachine | None:
        entry = await self._machines.last_entry_on_machine(
            user_id, machine_id=machine_id, exercise_id=exercise_id
        )
        if entry is None:
            return None
        return LastOnMachine(entry=entry, summary=format_last_time(entry))

    async def prefill_usual_machines(self, user_id: UUID, payload: GymPayload) -> GymPayload:
        eligible_ids = tuple(
            dict.fromkeys(
                ex.exercise_id
                for ex in payload.activities
                if _is_eligible_for_prefill(ex) and ex.exercise_id is not None
            )
        )
        if not eligible_ids:
            return payload
        counts = await self._machines.exercise_machine_counts(user_id, eligible_ids)
        by_exercise: dict[UUID, list[ExerciseMachineCount]] = defaultdict(list)
        for count in counts:
            by_exercise[count.exercise_id].append(count)

        updated: list[Exercise] = []
        for exercise in payload.activities:
            if _is_eligible_for_prefill(exercise) and exercise.exercise_id is not None:
                picked = usual_machine_id(
                    by_exercise[exercise.exercise_id], share=self._usual_machine_share
                )
                if picked is not None:
                    exercise = exercise.model_copy(update={"machine_id": picked})
            updated.append(exercise)
        return payload.model_copy(update={"activities": updated})

    async def for_draft(self, user_id: UUID, payload: GymPayload) -> DraftMachineContext:
        prefilled = await self.prefill_usual_machines(user_id, payload)
        cache: dict[tuple[UUID, UUID], LastOnMachine | None] = {}
        last_time_by_index: dict[int, LastOnMachine] = {}
        for index, exercise in enumerate(prefilled.activities):
            if exercise.exercise_id is None or exercise.machine_id is None:
                continue
            key = (exercise.machine_id, exercise.exercise_id)
            if key not in cache:
                cache[key] = await self.last_on_machine(
                    user_id, machine_id=exercise.machine_id, exercise_id=exercise.exercise_id
                )
            found = cache[key]
            if found is not None:
                last_time_by_index[index] = found
        return DraftMachineContext(payload=prefilled, last_time_by_index=last_time_by_index)
