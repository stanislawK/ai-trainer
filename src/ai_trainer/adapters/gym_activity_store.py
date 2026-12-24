"""The gym's `ActivityStore` (ADR-0032, ticket #376): a confirmed gym log's exercises go into
`gym_exercise_entries` and `gym_sets`, never into the session's payload, which is `{}` for a
session a gym log creates. Every statement filters by `user_id` (ADR-0022 invariant 6)."""

from collections.abc import Mapping, Sequence
from uuid import UUID, uuid4

from pydantic import JsonValue, ValidationError
from sqlalchemy import ARRAY, Text, cast, delete, func, insert, literal, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.exercise_names import settle_names
from ai_trainer.adapters.gym_band_order import ask_for_log
from ai_trainer.adapters.gym_machines import machine_ids
from ai_trainer.adapters.orm import AthleteBandOrm, GymExerciseEntryOrm, GymSetOrm
from ai_trainer.application.ports.activities import (
    EditedActivities,
    ExerciseDigest,
    LoggedActivities,
)
from ai_trainer.application.ports.clock import ClockPort
from ai_trainer.domain.clarification import Clarification
from ai_trainer.domain.exercises import LoggedSet
from ai_trainer.domain.history import SessionChangedError
from ai_trainer.domain.sports.base import withdraw_payload
from ai_trainer.domain.sports.gym.digest import MAX_DIGEST_LINES, last_set_line
from ai_trainer.domain.sports.gym.payload import GymPayload
from ai_trainer.domain.sports.gym.rows import NOT_COLUMNS, GymEntryRow, entries_of, unit_of

# What a digest line reads of an entry's last set (ticket #665).
_LAST_SET_FIELDS = (
    "set_no",
    "reps",
    "load_kg",
    "load_original",
    "duration_s",
    "distance_m",
    "band_label",
    "incline_pct",
    "machine_level",
    "watts",
)


def _renumbered(entries: Sequence[GymEntryRow], *, after: int) -> dict[int, int]:
    """Each circuit of a log by its number there, to its number in the session: after the
    session's highest, in the order logged."""
    numbers: dict[int, int] = {}
    for entry in entries:
        if entry.circuit is not None and entry.circuit not in numbers:
            numbers[entry.circuit] = after + len(numbers) + 1
    return numbers


class GymActivityStore:
    """Implements `ActivityStorePort` over the gym's tables. `max_options` is the most places a
    band question offers at once (`max_clarification_options`, ADR-0015); `clock` dates a
    machine's use (ADR-0014, ADR-0037)."""

    def __init__(self, *, max_options: int = 5, clock: ClockPort) -> None:
        self._max_options = max_options
        self._clock = clock

    async def ask(
        self, tx: AsyncSession, user_id: UUID, log: LoggedActivities
    ) -> Clarification | None:
        """Where the log's first unranked band goes among the athlete's bands (B39, ticket
        #431); the athlete's first band takes rank 1 with no question."""
        return await ask_for_log(tx, user_id, log.source_id, max_options=self._max_options)

    async def add(
        self, tx: AsyncSession, user_id: UUID, log: LoggedActivities
    ) -> dict[str, JsonValue]:
        """Appends the log's entries after the session's own; the caller holds the session's
        row lock, so two additions can't take the same position. A session confirmed before
        the tables keeps its v1 payload as it is (ADR-0022 invariant 4) until #377 backfills
        its rows. The log's circuits are numbered after the session's highest, in the order
        logged, so an added log's circuit never joins one already there (ADR-0032, #632
        amendment). An entry's machine is linked here and only here, a new one created first
        (ADR-0037 invariant 6, #676); a `machine_id` not the athlete's raises
        `UnknownMachineError` before anything is written."""
        last, last_circuit = (
            await tx.execute(
                select(
                    func.coalesce(func.max(GymExerciseEntryOrm.position), 0),
                    func.coalesce(func.max(GymExerciseEntryOrm.circuit), 0),
                ).where(
                    GymExerciseEntryOrm.user_id == user_id,
                    GymExerciseEntryOrm.session_id == log.session_id,
                )
            )
        ).one()
        payload = GymPayload.model_validate(log.addition)
        settled = await settle_names(tx, user_id, payload)
        logged = entries_of(payload)
        circuits = _renumbered(logged, after=last_circuit)
        rows = tuple(
            entry.model_copy(
                update={
                    "exercise_id": settled.get(entry.name_as_typed),
                    "circuit": circuits.get(entry.circuit) if entry.circuit else None,
                }
            )
            for entry in logged
        )
        machines = await machine_ids(tx, user_id, rows, now=self._clock.now())
        bands = await self._band_ids(tx, user_id, rows)
        entries: list[dict[str, object]] = []
        sets: list[dict[str, object]] = []
        for position, (entry, machine_id) in enumerate(zip(rows, machines, strict=True), last + 1):
            entry_id = uuid4()
            entries.append(
                {
                    "id": entry_id,
                    "user_id": user_id,
                    "session_id": log.session_id,
                    "source_id": log.source_id,
                    "position": position,
                    "athlete_machine_id": machine_id,
                    **entry.model_dump(exclude=set(NOT_COLUMNS)),
                }
            )
            sets.extend(
                {
                    "user_id": user_id,
                    "entry_id": entry_id,
                    "band_id": bands[row.band_label] if row.band_label else None,
                    **row.model_dump(),
                }
                for row in entry.sets
            )
        await tx.execute(insert(GymExerciseEntryOrm), entries)
        await tx.execute(insert(GymSetOrm), sets)
        return {} if log.session_payload is None else dict(log.session_payload)

    async def replace(
        self, tx: AsyncSession, user_id: UUID, edit: EditedActivities
    ) -> dict[str, JsonValue]:
        """The athlete's edit from History (B4, ticket #516): each entry, by position, takes the
        edit's measure, each side, implements, RIR and rounds and keeps its row, its log
        (`source_id`), its exercise, its name as typed and its circuit; its sets are replaced,
        numbered from 1, one per round in a circuit (#632). A band first
        named here joins the athlete's bands unranked, as in a log, and is asked about by the
        chat's next band question (ADR-0032, #516 amendment). An entry's machine is set only on
        confirm (ADR-0037 invariant 6), so the edit keeps each entry's link and ignores any
        machine the edit names (#676). The rows are the record, so the session keeps its stored
        payload."""
        entries = (
            await tx.scalars(
                select(GymExerciseEntryOrm)
                .where(
                    GymExerciseEntryOrm.user_id == user_id,
                    GymExerciseEntryOrm.session_id == edit.session_id,
                )
                .order_by(GymExerciseEntryOrm.position)
            )
        ).all()
        rows = entries_of(GymPayload.model_validate(edit.payload))
        if len(rows) != len(entries):
            raise SessionChangedError(edit.session_id)
        bands = await self._band_ids(tx, user_id, rows)
        sets: list[dict[str, object]] = []
        for entry, row in zip(entries, rows, strict=True):
            entry.measure = row.measure
            entry.per_side = row.per_side
            entry.implements = row.implements
            entry.rir = row.rir
            entry.rounds = row.rounds
            sets.extend(
                {
                    "user_id": user_id,
                    "entry_id": entry.id,
                    "band_id": bands[gym_set.band_label] if gym_set.band_label else None,
                    **gym_set.model_dump(),
                }
                for gym_set in row.sets
            )
        await tx.execute(
            delete(GymSetOrm).where(
                GymSetOrm.user_id == user_id,
                GymSetOrm.entry_id.in_([entry.id for entry in entries]),
            )
        )
        await tx.execute(insert(GymSetOrm), sets)
        return dict(edit.session_payload)

    async def _band_ids(
        self, tx: AsyncSession, user_id: UUID, entries: Sequence[GymEntryRow]
    ) -> dict[str, UUID]:
        """Each band of the log by its label as typed. An unseen one joins the athlete's bands
        with `rank` NULL, for the athlete to place (B39); a known one, whatever its case, keeps
        its label and rank. They go in by the column that conflicts, so two logs take the same
        locks in the same order and can't deadlock."""
        labels = sorted(
            {row.band_label for entry in entries for row in entry.sets if row.band_label}
        )
        if not labels:
            return {}
        typed = func.unnest(cast(labels, ARRAY(Text))).column_valued("typed")
        await tx.execute(
            pg_insert(AthleteBandOrm)
            .from_select(
                ["id", "user_id", "label"],
                select(func.gen_random_uuid(), literal(user_id), typed).order_by(
                    func.exercise_name_norm(typed)
                ),
            )
            .on_conflict_do_nothing(constraint="athlete_bands_user_id_label_norm_key")
        )
        rows = await tx.execute(
            select(typed, AthleteBandOrm.id).join(
                AthleteBandOrm,
                (AthleteBandOrm.user_id == user_id)
                & (AthleteBandOrm.label_norm == func.exercise_name_norm(typed)),
            )
        )
        return dict(rows.all())

    async def withdraw(
        self, tx: AsyncSession, user_id: UUID, log: LoggedActivities
    ) -> dict[str, JsonValue]:
        """Deletes the log's own entries, their sets with them. The source row's key would
        take them too; deleting them here keeps the store the one place that writes them. A
        machine the log created stays the athlete's: machines are remembered (B49, #676).

        A log with no entries was confirmed before the tables: its exercises are taken out of
        the session's v1 payload, as before #376, so #377's backfill doesn't bring them back,
        and out of the backfilled rows (those with no source) by name as typed, the latest
        first (ADR-0032)."""
        deleted = await tx.scalars(
            delete(GymExerciseEntryOrm)
            .where(
                GymExerciseEntryOrm.user_id == user_id,
                GymExerciseEntryOrm.source_id == log.source_id,
            )
            .returning(GymExerciseEntryOrm.id)
        )
        payload = {} if log.session_payload is None else dict(log.session_payload)
        if deleted.first() is not None:
            return payload
        await self._withdraw_backfilled(tx, user_id, log)
        try:
            return withdraw_payload(GymPayload, payload, log.addition).model_dump(mode="json")
        except ValidationError:
            # Nothing of the old payload is left: the session's other logs are all in rows.
            return {}

    async def _withdraw_backfilled(
        self, tx: AsyncSession, user_id: UUID, log: LoggedActivities
    ) -> None:
        """Each of the log's exercises takes out one backfilled entry of that name, the one at
        the highest position, and its sets by cascade; one the session no longer has is skipped."""
        for exercise in reversed(GymPayload.model_validate(log.addition).activities):
            latest = (
                select(GymExerciseEntryOrm.id)
                .where(
                    GymExerciseEntryOrm.user_id == user_id,
                    GymExerciseEntryOrm.session_id == log.session_id,
                    GymExerciseEntryOrm.source_id.is_(None),
                    GymExerciseEntryOrm.name_as_typed == exercise.name_as_typed,
                )
                .order_by(GymExerciseEntryOrm.position.desc())
                .limit(1)
                .scalar_subquery()
            )
            await tx.execute(
                delete(GymExerciseEntryOrm).where(
                    GymExerciseEntryOrm.user_id == user_id, GymExerciseEntryOrm.id == latest
                )
            )

    async def digests(
        self, tx: AsyncSession, user_id: UUID, session_ids: Sequence[UUID]
    ) -> Mapping[UUID, ExerciseDigest]:
        """Each session's entries in order, each as its name as typed and its last set (the
        highest `set_no`), the first `MAX_DIGEST_LINES` of them (ticket #665)."""
        entries = select(GymExerciseEntryOrm.id).where(
            GymExerciseEntryOrm.user_id == user_id,
            GymExerciseEntryOrm.session_id.in_(session_ids),
        )
        last_set = (
            select(GymSetOrm)
            .where(GymSetOrm.user_id == user_id, GymSetOrm.entry_id.in_(entries))
            .ext(distinct_on(GymSetOrm.entry_id))
            .order_by(GymSetOrm.entry_id, GymSetOrm.set_no.desc())
            .subquery()
        )
        rows = await tx.execute(
            select(
                GymExerciseEntryOrm.session_id,
                GymExerciseEntryOrm.name_as_typed,
                GymExerciseEntryOrm.per_side,
                GymExerciseEntryOrm.implements,
                *(last_set.c[field] for field in _LAST_SET_FIELDS),
            )
            .outerjoin(last_set, last_set.c.entry_id == GymExerciseEntryOrm.id)
            .where(
                GymExerciseEntryOrm.user_id == user_id,
                GymExerciseEntryOrm.session_id.in_(session_ids),
            )
            .order_by(GymExerciseEntryOrm.session_id, GymExerciseEntryOrm.position)
        )
        lines: dict[UUID, list[str]] = {}
        for session_id, name, per_side, implements, *values in rows:
            measured = dict(zip(_LAST_SET_FIELDS, values, strict=True))
            last = None if measured["set_no"] is None else LoggedSet.model_validate(measured)
            lines.setdefault(session_id, []).append(
                last_set_line(name, per_side=per_side, implements=implements, last=last)
            )
        return {
            session_id: ExerciseDigest(
                lines=tuple(listed[:MAX_DIGEST_LINES]), truncated=len(listed) > MAX_DIGEST_LINES
            )
            for session_id, listed in lines.items()
        }

    async def recent(
        self, tx: AsyncSession, user_id: UUID, session_ids: Sequence[UUID]
    ) -> list[Mapping[str, JsonValue]]:
        """Each session's entries in order, with the unit of the first set's load, as
        `recent_exercises` reads them."""
        rows = await tx.execute(
            select(
                GymExerciseEntryOrm.session_id,
                GymExerciseEntryOrm.name_as_typed,
                GymSetOrm.load_original,
                GymSetOrm.load_kg,
            )
            .outerjoin(
                GymSetOrm,
                (GymSetOrm.entry_id == GymExerciseEntryOrm.id)
                & (GymSetOrm.user_id == GymExerciseEntryOrm.user_id)
                & (GymSetOrm.set_no == 1),
            )
            .where(
                GymExerciseEntryOrm.user_id == user_id,
                GymExerciseEntryOrm.session_id.in_(session_ids),
            )
            .order_by(GymExerciseEntryOrm.position)
        )
        activities: dict[UUID, list[JsonValue]] = {session_id: [] for session_id in session_ids}
        for session_id, name, load_original, load_kg in rows:
            unit = (
                None
                if load_original is None or load_kg is None
                else unit_of(load_original, load_kg)
            )
            activities[session_id].append({"name": name, "unit": unit})
        return [{"activities": exercises} for exercises in activities.values()]
