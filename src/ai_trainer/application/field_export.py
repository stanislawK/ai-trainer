"""Use case for exporting the token owner's own chats (ADR-0038, #805, #806)."""

import asyncio
from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence
from datetime import UTC, date, datetime, time, timedelta
from itertools import groupby
from uuid import UUID

from ai_trainer.application.chat import PHOTO_MESSAGE_LABEL, is_photo_message
from ai_trainer.application.ports.clock import ClockPort
from ai_trainer.application.ports.field_export import FieldChatRepositoryPort
from ai_trainer.application.ports.users import UsersRepositoryPort
from ai_trainer.domain.chat import ChatRole
from ai_trainer.domain.field_export import (
    FIELD_MAX_CONVERSATIONS,
    FIELD_MAX_DRAFTS,
    FIELD_MAX_TURNS,
    ChatExport,
    ExportedConversation,
    ExportedDraft,
    ExportedTurn,
    StoredFieldDraft,
    StoredTurn,
    scrub_draft,
    scrub_personal_data,
)


class FieldExport:
    """A user's own conversations, scrubbed and bounded, only when `allowed_user_ids` lists
    them. `retention_days` is the ADR-0021 window, applied whether or not the purge has run."""

    def __init__(
        self,
        *,
        chats: FieldChatRepositoryPort,
        users: UsersRepositoryPort,
        clock: ClockPort,
        retention_days: int,
        allowed_user_ids: Collection[UUID],
    ) -> None:
        self._chats = chats
        self._users = users
        self._clock = clock
        self._retention = timedelta(days=retention_days)
        self._allowed_user_ids = allowed_user_ids

    async def chats(self, user_id: UUID, *, since: date) -> ChatExport:
        """The user's conversations with a message on or after `since`, 00:00 UTC, each one
        whole, with the drafts made from its turns. A user who isn't listed gets none, and their
        chats are not read."""
        if user_id not in self._allowed_user_ids:
            return ChatExport()
        user = await self._users.get(user_id)
        if user is None:
            return ChatExport()
        # One more than each cap, so a cut shows.
        rows = await self._chats.list_turns(
            user_id,
            active_since=max(
                datetime.combine(since, time.min, UTC), self._clock.now() - self._retention
            ),
            conversation_limit=FIELD_MAX_CONVERSATIONS + 1,
            turn_limit=FIELD_MAX_TURNS + 1,
        )
        conversations, turns_cut = _within_caps(rows)
        drafts = await self._chats.list_drafts(
            user_id,
            [turn.id for turns in conversations for turn in turns],
            limit=FIELD_MAX_DRAFTS + 1,
        )
        # In a thread: a full export takes seconds to scrub, and other requests must not wait.
        exported = await asyncio.to_thread(
            _exported, conversations, drafts[:FIELD_MAX_DRAFTS], name=user.name
        )
        return ChatExport(
            conversations=exported, truncated=turns_cut or len(drafts) > FIELD_MAX_DRAFTS
        )


def _within_caps(rows: Sequence[StoredTurn]) -> tuple[list[list[StoredTurn]], bool]:
    """The newest conversations that fit whole, and whether any was cut. One that doesn't fit is
    left out, with every older one, unless it is the newest: that one keeps its latest turns."""
    kept: list[list[StoredTurn]] = []
    room = FIELD_MAX_TURNS
    for _, group in groupby(rows, key=lambda row: row.conversation_id):
        turns = list(group)
        fits = len(turns) <= room
        if len(kept) == FIELD_MAX_CONVERSATIONS or (kept and not fits):
            return kept, True
        kept.append(turns[:room])
        if not fits:
            return kept, True
        room -= len(turns)
    return kept, False


def _exported(
    conversations: Sequence[Sequence[StoredTurn]],
    drafts: Sequence[StoredFieldDraft],
    *,
    name: str | None,
) -> tuple[ExportedConversation, ...]:
    by_turn: defaultdict[UUID, list[ExportedDraft]] = defaultdict(list)
    for draft in reversed(drafts):
        by_turn[draft.message_id].append(
            ExportedDraft(
                proposed_payload=scrub_draft(draft.proposed, name=name),
                confirmed_payload=scrub_draft(draft.confirmed, name=name),
                edited=draft.edited,
                discarded=draft.discarded,
            )
        )
    return tuple(_exported_conversation(turns, by_turn, name=name) for turns in conversations)


def _exported_conversation(
    newest_first: Sequence[StoredTurn],
    drafts: Mapping[UUID, Sequence[ExportedDraft]],
    *,
    name: str | None,
) -> ExportedConversation:
    latest = newest_first[0]
    return ExportedConversation(
        id=latest.conversation_id,
        started_at=latest.started_at,
        last_message_at=latest.last_message_at,
        turns=tuple(
            ExportedTurn(
                role=turn.role,
                text=_exported_text(turn, name=name),
                sports=turn.sports,
                template_id=turn.template_id,
                template_version=turn.template_version,
                created_at=turn.created_at,
                drafts=tuple(drafts.get(turn.id, ())),
            )
            for turn in reversed(newest_first)
        ),
    )


def _exported_text(turn: StoredTurn, *, name: str | None) -> str:
    # The caption typed with a photo is dropped: the export carries the label only.
    if turn.role is ChatRole.USER and is_photo_message(turn.text):
        return PHOTO_MESSAGE_LABEL
    return scrub_personal_data(turn.text, name=name)
