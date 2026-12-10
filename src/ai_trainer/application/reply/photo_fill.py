"""Empty-sets machine photo draft fill on follow-up gym text logs (PRD-0014 B47, B16,
ADR-0037, #686)."""

import re
from collections.abc import Mapping
from uuid import UUID

from pydantic import JsonValue, ValidationError

from ai_trainer.application.reply.shared import ReplyServices
from ai_trainer.domain.chat import ChatMessage
from ai_trainer.domain.sports.gym.names import GYM_SPORT_ID
from ai_trainer.domain.sports.gym.payload import Exercise, GymPayload, first_given
from ai_trainer.domain.training import (
    DraftConfirmedError,
    DraftDiscardedError,
    SessionDraft,
    StoredDraft,
    joins_day,
)

_WORD_RE = re.compile(r"[^\W\d_]+")
_OMITTED_EXERCISE_NAMES = frozenset(
    {
        "",
        "exercise",
        "gym exercise",
        "machine",
        "machine exercise",
        "photo",
        "photo of a machine",
        "set",
        "sets",
        "this",
        "this machine",
        "unknown",
        "unnamed",
        "unnamed exercise",
        "unspecified",
        "workout",
    }
)
_MEASURE_WORDS = frozenset(
    {
        "x",
        "at",
        "in",
        "of",
        "on",
        "to",
        "for",
        "with",
        "and",
        "then",
        "kg",
        "kgs",
        "lb",
        "lbs",
        "g",
        "funtów",
        "s",
        "sec",
        "secs",
        "sek",
        "sekund",
        "min",
        "mins",
        "minut",
        "minuty",
        "h",
        "hr",
        "hrs",
        "m",
        "km",
        "set",
        "sets",
        "seria",
        "serie",
        "serii",
        "rep",
        "reps",
        "powtórzeń",
        "powtorzen",
        "razy",
        "rir",
        "reserve",
        "failure",
        "incline",
        "level",
        "w",
        "watt",
        "watts",
        "each",
        "per",
        "side",
        "na",
        "stronę",
        "strone",
        "każda",
        "każdy",
        "band",
        "guma",
        "po",
        "i",
        "did",
        "done",
        "logged",
        "log",
        "it",
        "this",
        "machine",
        "load",
        "weight",
    }
)


def _norm_words(text: str) -> list[str]:
    return _WORD_RE.findall(text.casefold())


def _norm_name(text: str) -> str:
    return " ".join(_norm_words(text))


def _text_omits_exercise_name(message_text: str, incoming: Exercise) -> bool:
    band_words = {
        word
        for gym_set in incoming.sets
        if gym_set.band_label
        for word in _norm_words(gym_set.band_label)
    }
    return not any(
        word not in _MEASURE_WORDS and word not in band_words for word in _norm_words(message_text)
    )


def _photo_follow_up_matches(
    incoming: Exercise, target: Exercise, *, message_text: str | None
) -> bool:
    incoming_norm = _norm_name(incoming.name_as_typed)
    if incoming_norm in _OMITTED_EXERCISE_NAMES:
        return True
    target_norm = _norm_name(target.name_as_typed)
    kind_norm = _norm_name(target.machine_new.kind) if target.machine_new is not None else ""
    if incoming_norm == target_norm or (kind_norm and incoming_norm == kind_norm):
        return True
    incoming_tokens = set(incoming_norm.split())
    target_tokens = set(target_norm.split())
    if len(incoming_tokens) >= 2 and incoming_tokens <= target_tokens:
        return True
    return message_text is not None and _text_omits_exercise_name(message_text, incoming)


def fill_empty_photo_draft(
    candidate_payload_raw: Mapping[str, JsonValue],
    incoming_payload_raw: Mapping[str, JsonValue],
    *,
    message_text: str | None = None,
) -> GymPayload | None:
    """If `candidate_payload_raw` holds a single empty-sets machine photo entry and
    `incoming_payload_raw` holds one matching or unnamed exercise with given sets, returns the
    updated `GymPayload` with sets/measure/rir/implements/per_side filled in place."""
    try:
        candidate_payload = GymPayload.model_validate(candidate_payload_raw)
        incoming_payload = GymPayload.model_validate(incoming_payload_raw)
    except ValidationError:
        return None
    if len(incoming_payload.activities) != 1:
        return None
    incoming = incoming_payload.activities[0]
    if incoming.circuit is not None or first_given(incoming.sets) is None:
        return None
    photo_indices = [
        index
        for index, ex in enumerate(candidate_payload.activities)
        if (ex.machine_id is not None or ex.machine_new is not None)
        and first_given(ex.sets) is None
        and ex.circuit is None
    ]
    if len(photo_indices) != 1:
        return None
    idx = photo_indices[0]
    target = candidate_payload.activities[idx]
    if not _photo_follow_up_matches(incoming, target, message_text=message_text):
        return None
    filled = target.model_copy(
        update={
            "sets": incoming.sets,
            "measure": incoming.measure,
            "per_side": incoming.per_side,
            "implements": incoming.implements,
            "rir": incoming.rir,
        }
    )
    activities = list(candidate_payload.activities)
    activities[idx] = filled
    return candidate_payload.model_copy(update={"activities": activities})


async def _has_open_question(user_id: UUID, draft: StoredDraft, services: ReplyServices) -> bool:
    asked = await services.clarifications.list_shown(user_id, draft.conversation_id)
    return any(question.draft_id == draft.id and question.status == "open" for question in asked)


async def try_fill_photo_draft(
    user_id: UUID,
    message: ChatMessage,
    draft: SessionDraft,
    *,
    payload_version: int,
    services: ReplyServices,
) -> StoredDraft | None:
    """Updates the conversation's latest pending empty-sets photo draft in place when a
    follow-up gym text log matches within `merge_window` on the same local day."""
    shown = await services.drafts.list_shown(user_id, message.conversation_id)
    pending_gym = [d for d in shown if d.sport_id == GYM_SPORT_ID and d.status == "pending"]
    if not pending_gym:
        return None
    candidate = pending_gym[-1]
    if await _has_open_question(user_id, candidate, services):
        return None
    prev_msg = await services.chat.get(user_id, candidate.message_id)
    prev_time = prev_msg.created_at if prev_msg is not None else candidate.created_at
    if abs(message.created_at - prev_time) > services.merge_window:
        return None
    if not joins_day(draft, candidate.draft.occurred_on):
        return None
    updated_payload = fill_empty_photo_draft(
        candidate.draft.payload, draft.payload, message_text=message.text
    )
    if updated_payload is None:
        return None
    updated_draft = candidate.draft.model_copy(
        update={
            "duration_min": (
                candidate.draft.duration_min
                if candidate.draft.duration_min is not None
                else draft.duration_min
            ),
            "rpe": candidate.draft.rpe if candidate.draft.rpe is not None else draft.rpe,
            "payload": updated_payload.model_dump(mode="json"),
        }
    )
    try:
        return await services.drafts.update(
            user_id, candidate.id, updated_draft, payload_version=payload_version
        )
    except DraftConfirmedError, DraftDiscardedError:
        return None
