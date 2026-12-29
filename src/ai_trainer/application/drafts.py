"""Answering a session draft (PRD-0004 F2, ADR-0022). Only the athlete's confirm writes a
training session or adds to one (ADR-0022 invariant 3, B16); only the athlete's undo takes a
log back (B4). The
athlete's edit changes only a pending draft (ticket #158)."""

from collections.abc import Mapping
from uuid import UUID

from pydantic import BaseModel, JsonValue, ValidationError

from ai_trainer.application.draft_card_questions import (
    CardQuestions,
    drop_stale_question,
    record_overridden_picks,
)
from ai_trainer.application.draft_machine_labels import prepare_machine_labels
from ai_trainer.application.feedback import FeedbackRecorder, changed_fields
from ai_trainer.application.ports.clarifications import ClarificationRepositoryPort
from ai_trainer.application.ports.clock import ClockPort
from ai_trainer.application.ports.drafts import SessionDraftRepositoryPort
from ai_trainer.application.ports.machines import MachineRepositoryPort
from ai_trainer.application.venues import MyGyms
from ai_trainer.domain.feedback import FeedbackKind
from ai_trainer.domain.sports.base import ExtractionSpec
from ai_trainer.domain.sports.gym.machines import (
    DuplicateMachineLabelError,
    MachineLabelError,
)
from ai_trainer.domain.sports.registry import SportRegistry, UnknownSportError
from ai_trainer.domain.training import (
    DraftConfirmedError,
    DraftDiscardedError,
    DraftEditError,
    DraftNotFoundError,
    SessionDraft,
    StoredDraft,
)
from ai_trainer.domain.venues import Venue, VenueNotFoundError, validate_venue_name

# The gym picker's option for a session at no gym.
OUTDOORS = "outdoors"
# The gym picker's option for a new gym name saved on confirm (#975).
NEW_GYM = "new"

# The envelope fields the edit form carries (F2); the sport's own fields are its plugin's.
_ENVELOPE_FIELDS = ("occurred_on", "duration_min", "rpe", "feeling")


async def confirm_draft(
    user_id: UUID,
    draft_id: UUID,
    *,
    drafts: SessionDraftRepositoryPort,
    clock: ClockPort,
    machine_labels: Mapping[int, str] | None = None,
    machines: MachineRepositoryPort | None = None,
    clarifications: ClarificationRepositoryPort | None = None,
) -> StoredDraft:
    """Saves the athlete's own draft as a training session, now, applying any edited machine
    labels on confirm (ADR-0037 invariant 6). Confirming again returns the same session; another
    user's draft is not found, and a discarded one is refused."""
    id_renames: dict[UUID, tuple[int, str]] = {}
    if machine_labels:
        id_renames = await prepare_machine_labels(
            user_id,
            draft_id,
            machine_labels,
            drafts=drafts,
            machines=machines,
            clarifications=clarifications,
        )
    confirmed = await drafts.confirm(user_id, draft_id, confirmed_at=clock.now())
    if machines is not None and id_renames:
        for machine_id, (index, clean) in id_renames.items():
            try:
                await machines.rename(user_id, machine_id, clean, updated_at=clock.now())
            except DuplicateMachineLabelError:
                raise MachineLabelError({index: "duplicate"}) from None
    return confirmed


async def discard_draft(
    user_id: UUID,
    draft_id: UUID,
    *,
    drafts: SessionDraftRepositoryPort,
    clock: ClockPort,
    feedback: FeedbackRecorder | None = None,
) -> StoredDraft:
    """Throws away the athlete's own draft, now, without saving a session. Discarding it again
    returns the same draft; another user's draft is not found, and a confirmed one is refused.
    The first discard is one `draft_discarded` feedback event (ADR-0034)."""
    before = await drafts.get(user_id, draft_id)
    discarded = await drafts.discard(user_id, draft_id, discarded_at=clock.now())
    if feedback is not None and before.status == "pending":
        await feedback.record_for_draft(user_id, FeedbackKind.DRAFT_DISCARDED, before)
    return discarded


async def undo_log(
    user_id: UUID,
    draft_id: UUID,
    *,
    drafts: SessionDraftRepositoryPort,
    clock: ClockPort,
    feedback: FeedbackRecorder | None = None,
) -> StoredDraft:
    """Takes the athlete's own confirmed draft's log back from its session, now: its source and
    the activities it brought go, and the session too when it was its last log (B4, B16). The
    draft stays confirmed, without a session. Another user's draft is not found, and one with
    no session, never saved or already undone, has nothing to undo. An undo is one
    `session_undone` feedback event (ADR-0034)."""
    undone = await drafts.undo(user_id, draft_id, undone_at=clock.now())
    if feedback is not None:
        await feedback.record_for_draft(user_id, FeedbackKind.SESSION_UNDONE, undone)
    return undone


async def find_draft(
    user_id: UUID, draft_id: UUID, *, drafts: SessionDraftRepositoryPort
) -> StoredDraft:
    """The athlete's own draft, whatever its status; another user's draft is not found."""
    return await drafts.get(user_id, draft_id)


async def draft_to_edit(
    user_id: UUID, draft_id: UUID, *, drafts: SessionDraftRepositoryPort
) -> StoredDraft:
    """The athlete's own draft, when it is still pending and so open to an edit. A confirmed
    or discarded one is refused; another user's draft is not found."""
    return _pending(await drafts.get(user_id, draft_id))


async def edit_draft(
    user_id: UUID,
    draft_id: UUID,
    changes: Mapping[str, JsonValue],
    *,
    drafts: SessionDraftRepositoryPort,
    sports: SportRegistry,
    feedback: FeedbackRecorder | None = None,
    questions: CardQuestions | None = None,
    gyms: MyGyms | None = None,
) -> StoredDraft:
    """Replaces the athlete's pending draft with their edit (F2): the date, duration, RPE and
    feeling from `changes`, validated by `SessionDraft`, and the sport's fields through its
    plugin's edit, validated by its payload model. A blank optional field clears it. A changed
    date is now one the athlete stated (ADR-0014). Raises `DraftEditError` naming every
    rejected field, and nothing changes; a confirmed or discarded draft is refused, and
    another user's draft, or one whose sport can't be edited, is not found. An edit that
    changed something is one `draft_edited` feedback event naming the changed fields, never
    their values (ADR-0034)."""
    stored = _pending(await drafts.get(user_id, draft_id))
    try:
        spec = sports.get(stored.sport_id).extraction
    except UnknownSportError:
        spec = None
    if spec is None:
        raise DraftNotFoundError(draft_id)
    invalid: set[str] = set()
    payload: BaseModel | None = None
    try:
        payload = spec.apply_edit(stored.draft.payload, changes)
    except ValidationError as error:
        invalid |= _fields(error)
    envelope = {
        name: _blank_is_none(changes.get(name)) for name in _ENVELOPE_FIELDS if name in changes
    }
    venue, edited_payload = await _reread_edit_payload(user_id, stored, payload, spec, gyms)
    draft: SessionDraft | None = None
    try:
        draft = SessionDraft.model_validate(
            {**stored.draft.model_dump(mode="json"), **envelope, "payload": edited_payload}
        )
    except ValidationError as error:
        invalid |= _fields(error)
    if invalid or draft is None:
        raise DraftEditError(frozenset(invalid))
    if draft.occurred_on != stored.draft.occurred_on:
        draft = draft.model_copy(update={"date_source": "stated"})
    saved = await drafts.update(user_id, draft_id, draft, payload_version=spec.payload_version)
    # Compared in the payload's current shape, so an upcast or stale scale isn't an edit.
    before = spec.payload_type.model_validate(stored.draft.payload).model_dump(mode="json")
    before = _reread_payload(before, venue, spec) if gyms is not None else before
    fields = changed_fields(stored.draft.model_copy(update={"payload": before}), saved.draft)
    if feedback is not None and fields:
        await feedback.record_for_draft(user_id, FeedbackKind.DRAFT_EDITED, saved, fields=fields)
    if questions is not None:
        if feedback is not None:
            await record_overridden_picks(user_id, stored, saved, questions, feedback)
        await drop_stale_question(user_id, stored, saved, questions)
    return saved


async def set_draft_gym(
    user_id: UUID,
    draft_id: UUID,
    choice: str,
    *,
    drafts: SessionDraftRepositoryPort,
    sports: SportRegistry,
    new_gym_name: str | None = None,
) -> StoredDraft:
    """Sets where the athlete's pending draft was climbed (B29, #970, #975): `choice` is the ID
    of one of their gyms, `OUTDOORS`, or `NEW_GYM` with `new_gym_name`. Anything else raises
    `VenueNotFoundError` (or `InvalidVenueNameError` for a bad new name). A confirmed or
    discarded draft is refused; another user's, or one of a sport with no venue, is not
    found."""
    stored = _pending(await drafts.get(user_id, draft_id))
    try:
        has_venue = sports.get(stored.sport_id).has_venue
    except UnknownSportError:
        has_venue = False
    if not has_venue:
        raise DraftNotFoundError(draft_id)
    if choice == NEW_GYM:
        normalized = validate_venue_name(new_gym_name or "")
        return await drafts.set_gym(
            user_id, draft_id, None, outdoors=False, new_gym_name=normalized
        )
    if choice == OUTDOORS:
        return await drafts.set_gym(user_id, draft_id, None, outdoors=True)
    try:
        venue_id = UUID(choice)
    except ValueError:
        raise VenueNotFoundError from None
    return await drafts.set_gym(user_id, draft_id, venue_id, outdoors=False)


def _pending(draft: StoredDraft) -> StoredDraft:
    if draft.status == "confirmed":
        raise DraftConfirmedError(draft.id)
    if draft.status == "discarded":
        raise DraftDiscardedError(draft.id)
    return draft


def _blank_is_none(value: JsonValue) -> JsonValue:
    if isinstance(value, str):
        return value.strip() or None
    return value


def _fields(error: ValidationError) -> set[str]:
    """Each rejected field as the edit form names it, e.g. `activities.0.count`."""
    return {".".join(str(part) for part in detail["loc"]) for detail in error.errors()}


async def _reread_edit_payload(
    user_id: UUID,
    stored: StoredDraft,
    payload: BaseModel | None,
    spec: ExtractionSpec,
    gyms: MyGyms | None,
) -> tuple[Venue | None, dict[str, JsonValue]]:
    if payload is None:
        return None, stored.draft.payload
    raw = payload.model_dump(mode="json")
    if spec.reread_for_venue is None or gyms is None:
        return None, raw
    venue = await _draft_venue(user_id, stored, spec, gyms)
    return venue, _reread_payload(raw, venue, spec)


def _reread_payload(
    payload: dict[str, JsonValue], venue: Venue | None, spec: ExtractionSpec
) -> dict[str, JsonValue]:
    if spec.reread_for_venue is None:
        return payload
    return spec.reread_for_venue(payload, venue).model_dump(mode="json")


async def _draft_venue(
    user_id: UUID,
    stored: StoredDraft,
    spec: ExtractionSpec,
    gyms: MyGyms | None,
) -> Venue | None:
    if (
        spec.reread_for_venue is None
        or gyms is None
        or stored.athlete_venue_id is None
        or stored.draft.outdoors
    ):
        return None
    saved_gyms = await gyms.list(user_id)
    return next((gym for gym in saved_gyms if gym.id == stored.athlete_venue_id), None)
