"""Confirming a copied session draft with optional inline edits and exclusions (ticket #955)."""

from collections.abc import Mapping
from uuid import UUID

from ai_trainer.application.drafts import confirm_draft
from ai_trainer.application.ports.clarifications import ClarificationRepositoryPort
from ai_trainer.application.ports.clock import ClockPort
from ai_trainer.application.ports.drafts import SessionDraftRepositoryPort
from ai_trainer.application.ports.machines import MachineRepositoryPort
from ai_trainer.domain.sports.registry import SportRegistry
from ai_trainer.domain.training import StoredDraft


async def confirm_copied_draft(
    user_id: UUID,
    draft_id: UUID,
    *,
    values: Mapping[str, str],
    excluded: frozenset[int],
    drafts: SessionDraftRepositoryPort,
    sports: SportRegistry,
    clock: ClockPort,
    machine_labels: Mapping[int, str] | None = None,
    machines: MachineRepositoryPort | None = None,
    clarifications: ClarificationRepositoryPort | None = None,
) -> StoredDraft:
    """Validate and apply inline copied-draft edits/exclusions before confirming.

    If `apply_copied_edit` raises `CopiedDraftEditError`, it propagates before any DB write.
    Unchanged payloads skip `drafts.update`.
    """
    stored = await drafts.get(user_id, draft_id)
    spec = sports.get(stored.sport_id).extraction
    if (
        stored.status == "pending"
        and stored.draft.copied_from is not None
        and spec is not None
        and spec.apply_copied_edit is not None
    ):
        updated_payload = spec.apply_copied_edit(stored.draft.payload, values, excluded).model_dump(
            mode="json"
        )
        if updated_payload != stored.draft.payload:
            await drafts.update(
                user_id,
                draft_id,
                stored.draft.model_copy(update={"payload": updated_payload}),
                payload_version=spec.payload_version,
            )
    return await confirm_draft(
        user_id,
        draft_id,
        drafts=drafts,
        clock=clock,
        machine_labels=machine_labels,
        machines=machines,
        clarifications=clarifications,
    )
