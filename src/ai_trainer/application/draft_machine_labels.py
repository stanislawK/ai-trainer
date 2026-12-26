"""The machine labels the athlete edits on a draft card, checked and applied on its confirm
(ADR-0037 invariant 6)."""

from collections.abc import Mapping
from contextlib import suppress
from uuid import UUID

from pydantic import ValidationError

from ai_trainer.application.ports.clarifications import ClarificationRepositoryPort
from ai_trainer.application.ports.drafts import SessionDraftRepositoryPort
from ai_trainer.application.ports.machines import MachineRepositoryPort
from ai_trainer.domain.sports.gym.machines import (
    MAX_MACHINE_LABEL,
    MachineLabelError,
    MachineLabelIssue,
)
from ai_trainer.domain.sports.gym.payload import Exercise, GymPayload


async def _check_machine_label(
    user_id: UUID,
    exercise: Exercise,
    clean: str,
    *,
    taken: set[str],
    seen_targets: set[str],
    machines: MachineRepositoryPort | None,
) -> tuple[MachineLabelIssue | None, str | None, str | None]:
    if not clean or "\x00" in clean:
        return "blank", None, None
    if len(clean) > MAX_MACHINE_LABEL:
        return "too_long", None, None
    lower = clean.lower()
    if exercise.machine_new is not None:
        if (clean != exercise.machine_new.label and lower in taken) or lower in seen_targets:
            return "duplicate", None, None
        seen_targets.add(lower)
        new_label = clean if clean != exercise.machine_new.label else None
        return None, new_label, None
    if exercise.machine_id is not None and machines is not None:
        current = await machines.get(user_id, exercise.machine_id)
        if current is None or clean == current.label:
            return None, None, None
        if (lower != current.label.lower() and lower in taken) or lower in seen_targets:
            return "duplicate", None, None
        seen_targets.add(lower)
        return None, None, clean
    return None, None, None


async def _validate_machine_labels(
    user_id: UUID,
    payload: GymPayload,
    machine_labels: Mapping[int, str],
    *,
    machines: MachineRepositoryPort | None,
) -> tuple[dict[int, str], dict[UUID, tuple[int, str]]]:
    errors: dict[int, MachineLabelIssue] = {}
    new_updates: dict[int, str] = {}
    id_renames: dict[UUID, tuple[int, str]] = {}
    taken = set(await machines.label_set(user_id)) if machines is not None else set()
    seen_targets: set[str] = set()
    for index, raw in machine_labels.items():
        if not 0 <= index < len(payload.activities):
            continue
        exercise = payload.activities[index]
        err, new_label, rename_label = await _check_machine_label(
            user_id,
            exercise,
            raw.strip(),
            taken=taken,
            seen_targets=seen_targets,
            machines=machines,
        )
        if err is not None:
            errors[index] = err
        elif new_label is not None:
            new_updates[index] = new_label
        elif rename_label is not None and exercise.machine_id is not None:
            id_renames[exercise.machine_id] = (index, rename_label)
    if errors:
        raise MachineLabelError(errors)
    return new_updates, id_renames


async def prepare_machine_labels(
    user_id: UUID,
    draft_id: UUID,
    machine_labels: Mapping[int, str],
    *,
    drafts: SessionDraftRepositoryPort,
    machines: MachineRepositoryPort | None,
    clarifications: ClarificationRepositoryPort | None,
) -> dict[UUID, tuple[int, str]]:
    stored = await drafts.get(user_id, draft_id)
    if stored.status != "pending":
        return {}
    if clarifications is not None:
        asked = await clarifications.list_shown(user_id, stored.conversation_id)
        if any(q.draft_id == draft_id and q.status == "open" for q in asked):
            return {}
    payload: GymPayload | None = None
    with suppress(ValidationError):
        payload = GymPayload.model_validate(stored.draft.payload)
    if payload is None:
        return {}
    new_updates, id_renames = await _validate_machine_labels(
        user_id, payload, machine_labels, machines=machines
    )
    if new_updates:
        activities: list[Exercise] = [
            ex.model_copy(
                update={"machine_new": ex.machine_new.model_copy(update={"label": new_updates[i]})}
            )
            if i in new_updates and ex.machine_new is not None
            else ex
            for i, ex in enumerate(payload.activities)
        ]
        updated = payload.model_copy(update={"activities": activities})
        await drafts.update(
            user_id,
            draft_id,
            stored.draft.model_copy(update={"payload": updated.model_dump(mode="json")}),
            payload_version=stored.payload_version,
        )
    return id_renames
