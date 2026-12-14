"""Draft card machine chip views and history lookups (F25, B49, B50, #687)."""

from collections.abc import Iterable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from uuid import UUID

from pydantic import ValidationError

from ai_trainer.application.machine_context import format_last_time
from ai_trainer.application.ports.machines import MachineContextPort, MachineRepositoryPort
from ai_trainer.domain.sports.gym.machines import MachineCandidate
from ai_trainer.domain.sports.gym.payload import GymPayload
from ai_trainer.domain.training import StoredDraft


@dataclass(frozen=True, slots=True)
class DraftMachineView:
    """What a pending gym draft card displays for an exercise's machine (F25, B49, B50, #687)."""

    label: str
    last_time: str | None = None


async def draft_machines(
    user_id: UUID,
    drafts: Iterable[StoredDraft],
    *,
    machines: MachineRepositoryPort | None,
    machine_context: MachineContextPort | None,
) -> Mapping[UUID, Mapping[int, DraftMachineView]]:
    """Machine chip views (`label` and optional `last_time`) for pending gym drafts (#687)."""
    by_draft: dict[UUID, dict[int, DraftMachineView]] = {}
    machine_cache: dict[UUID, MachineCandidate | None] = {}
    last_cache: dict[tuple[UUID, UUID], str | None] = {}
    for draft in drafts:
        if draft.status != "pending":
            continue
        payload: GymPayload | None = None
        with suppress(ValidationError):
            payload = GymPayload.model_validate(draft.draft.payload)
        if payload is None:
            continue
        views = await _payload_machines(
            user_id,
            payload,
            machine_cache,
            last_cache,
            machines=machines,
            machine_context=machine_context,
        )
        if views:
            by_draft[draft.id] = views
    return by_draft


async def _payload_machines(
    user_id: UUID,
    payload: GymPayload,
    machine_cache: dict[UUID, MachineCandidate | None],
    last_cache: dict[tuple[UUID, UUID], str | None],
    *,
    machines: MachineRepositoryPort | None,
    machine_context: MachineContextPort | None,
) -> dict[int, DraftMachineView]:
    views: dict[int, DraftMachineView] = {}
    for index, exercise in enumerate(payload.activities):
        if exercise.machine_new is not None:
            views[index] = DraftMachineView(label=exercise.machine_new.label)
            continue
        if exercise.machine_id is None or machines is None:
            continue
        if exercise.machine_id not in machine_cache:
            machine_cache[exercise.machine_id] = await machines.get(user_id, exercise.machine_id)
        machine = machine_cache[exercise.machine_id]
        if machine is None:
            continue
        last_time: str | None = None
        if exercise.exercise_id is not None and machine_context is not None:
            key = (exercise.machine_id, exercise.exercise_id)
            if key not in last_cache:
                entry = await machine_context.last_entry_on_machine(
                    user_id, machine_id=exercise.machine_id, exercise_id=exercise.exercise_id
                )
                last_cache[key] = None if entry is None else format_last_time(entry)
            last_time = last_cache[key]
        views[index] = DraftMachineView(label=machine.label, last_time=last_time)
    return views
