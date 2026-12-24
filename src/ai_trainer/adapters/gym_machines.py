"""The athlete's machines a confirmed gym log names (B49, ADR-0037, ticket #676), for the gym's
`ActivityStore`: a `machine_id` must be the athlete's own, and each distinct `machine_new` becomes
one machine, its label suffixed when the athlete already has it. Every statement filters by
`user_id`; the entries' composite key to `athlete_machines` is the database's backstop."""

from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.orm import AthleteMachineOrm
from ai_trainer.domain.sports.gym.machines import UnknownMachineError, suffixed
from ai_trainer.domain.sports.gym.payload import MachineNew
from ai_trainer.domain.sports.gym.rows import GymEntryRow


async def machine_ids(
    tx: AsyncSession, user_id: UUID, entries: Sequence[GymEntryRow], *, now: datetime
) -> list[UUID | None]:
    """Each entry's machine, in order, `None` for an entry with none. Raises
    `UnknownMachineError`, before anything is written, for a `machine_id` the athlete doesn't
    have. A machine the log uses, new or known, is marked used `now`. The known ones are locked
    `FOR SHARE` until the confirm commits, so a machine deleted meanwhile can't fail the entries'
    insert on its key."""
    known = {entry.machine_id for entry in entries if entry.machine_id is not None}
    if known:
        found = set(
            await tx.scalars(
                select(AthleteMachineOrm.id)
                .where(AthleteMachineOrm.user_id == user_id, AthleteMachineOrm.id.in_(known))
                .with_for_update(read=True)
            )
        )
        if missing := known - found:
            raise UnknownMachineError(min(missing))
        await tx.execute(
            update(AthleteMachineOrm)
            .where(AthleteMachineOrm.user_id == user_id, AthleteMachineOrm.id.in_(known))
            .values(last_used_at=now, updated_at=now)
        )
    created: dict[MachineNew, UUID] = {}
    for entry in entries:
        if entry.machine_new is not None and entry.machine_new not in created:
            created[entry.machine_new] = await _create(tx, user_id, entry.machine_new, now=now)
    return [
        created[entry.machine_new] if entry.machine_new is not None else entry.machine_id
        for entry in entries
    ]


async def _create(tx: AsyncSession, user_id: UUID, machine: MachineNew, *, now: datetime) -> UUID:
    """Inserts `machine` under the first label of `label`, `label 2`, … the athlete doesn't
    have, whatever its case. Each try lets the label key `(user_id, lower(label))` decide, so a
    label a concurrent confirm took meanwhile moves on to the next too."""
    taken: set[str] = set()
    while True:
        label = suffixed(machine.label, taken)
        machine_id: UUID | None = await tx.scalar(
            pg_insert(AthleteMachineOrm)
            .values(
                user_id=user_id,
                label=label,
                kind=machine.kind,
                brand=machine.brand,
                model=machine.model,
                description=machine.description,
                created_at=now,
                updated_at=now,
                last_used_at=now,
            )
            .on_conflict_do_nothing()
            .returning(AthleteMachineOrm.id)
        )
        if machine_id is not None:
            return machine_id
        taken.add(label.lower())
