"""Use case for exporting the token owner's own chats (ADR-0038, #805, #806, #813)."""

import asyncio
from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence
from datetime import UTC, date, datetime, time, timedelta
from itertools import groupby, takewhile
from typing import NamedTuple
from uuid import UUID

from ai_trainer.application.chat import PHOTO_MESSAGE_LABEL, is_photo_message
from ai_trainer.application.ports.clock import ClockPort
from ai_trainer.application.ports.field_export import FieldChatRepositoryPort
from ai_trainer.application.ports.routing_decisions import RoutingDecisionRepositoryPort
from ai_trainer.application.ports.users import UsersRepositoryPort
from ai_trainer.domain.chat import ChatRole
from ai_trainer.domain.field_export import (
    FIELD_MAX_CONVERSATIONS,
    FIELD_MAX_DECISIONS,
    FIELD_MAX_DRAFTS,
    FIELD_MAX_TURNS,
    ChatExport,
    ExportedConversation,
    ExportedDraft,
    ExportedIntent,
    ExportedTurn,
    StoredDecision,
    StoredFieldDraft,
    StoredTurn,
    scrub_draft,
    scrub_personal_data,
)
from ai_trainer.domain.routing_decisions import SafetyResult, ToolName


class _Decided(NamedTuple):
    """The decision fields of a reply; all `None` when nothing is stored."""

    intents: tuple[ExportedIntent, ...] | None = None
    safety_result: SafetyResult | None = None
    tool_names: tuple[ToolName, ...] | None = None


_NOT_STORED = _Decided()


class FieldExport:
    """A user's own conversations, scrubbed and bounded, only when `allowed_user_ids` lists
    them. Their routing decisions come along only when `decision_user_ids` lists them too
    (ADR-0039 invariant 2). `retention_days` is the ADR-0021 window, applied whether or not the
    purge has run."""

    def __init__(
        self,
        *,
        chats: FieldChatRepositoryPort,
        decisions: RoutingDecisionRepositoryPort,
        users: UsersRepositoryPort,
        clock: ClockPort,
        retention_days: int,
        allowed_user_ids: Collection[UUID],
        decision_user_ids: Collection[UUID],
    ) -> None:
        self._chats = chats
        self._decisions = decisions
        self._users = users
        self._clock = clock
        self._retention = timedelta(days=retention_days)
        self._allowed_user_ids = allowed_user_ids
        self._decision_user_ids = decision_user_ids

    async def chats(self, user_id: UUID, *, since: date) -> ChatExport:
        """The user's conversations with a message on or after `since`, 00:00 UTC, each one
        whole, with the drafts made from its turns. A user who isn't listed gets none, and their
        chats are not read."""
        if user_id not in self._allowed_user_ids:
            return ChatExport()
        user = await self._users.get(user_id)
        if user is None:
            return ChatExport()
        active_since = max(
            datetime.combine(since, time.min, UTC), self._clock.now() - self._retention
        )
        # One more than each cap, so a cut shows.
        rows = await self._chats.list_turns(
            user_id,
            active_since=active_since,
            conversation_limit=FIELD_MAX_CONVERSATIONS + 1,
            turn_limit=FIELD_MAX_TURNS + 1,
        )
        conversations, turns_cut = _within_caps(rows)
        message_ids = [turn.id for turns in conversations for turn in turns]
        drafts = await self._chats.list_drafts(user_id, message_ids, limit=FIELD_MAX_DRAFTS + 1)
        steps: Sequence[StoredDecision] = ()
        if user_id in self._decision_user_ids:
            steps = await self._decisions.list_for_messages(
                user_id, message_ids, active_since=active_since, limit=FIELD_MAX_DECISIONS + 1
            )
        # In a thread: a full export takes seconds to scrub, and other requests must not wait.
        exported = await asyncio.to_thread(
            _exported,
            conversations,
            drafts[:FIELD_MAX_DRAFTS],
            _last_attempts(steps),
            name=user.name,
        )
        return ChatExport(
            conversations=exported,
            truncated=turns_cut
            or len(drafts) > FIELD_MAX_DRAFTS
            or len(steps) > FIELD_MAX_DECISIONS,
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


def _last_attempts(rows: Sequence[StoredDecision]) -> dict[UUID, _Decided]:
    """What each message's last attempt decided, from rows in the port's order. Over the cap, the
    message the cut falls in is left out."""
    cut = rows[FIELD_MAX_DECISIONS].message_id if len(rows) > FIELD_MAX_DECISIONS else None
    return {
        message_id: _last_attempt(list(steps))
        for message_id, steps in groupby(rows, key=lambda row: row.message_id)
        if message_id != cut
    }


def _last_attempt(latest_first: Sequence[StoredDecision]) -> _Decided:
    """An attempt is its router steps and what follows them, so the last one starts at the last
    router step that is first or follows another stage's."""
    steps = [row.decision for row in latest_first]
    after = list(takewhile(lambda step: step.stage != "router", steps))
    router = list(takewhile(lambda step: step.stage == "router", steps[len(after) :]))
    return _Decided(
        intents=tuple(
            ExportedIntent(kind=step.intent_kind, sport=step.sport)
            for step in reversed(router)
            if step.intent_kind is not None
        ),
        safety_result=next((step.safety_result for step in after if step.stage == "safety"), None),
        tool_names=tuple(step.tool_name for step in reversed(after) if step.tool_name is not None),
    )


def _exported(
    conversations: Sequence[Sequence[StoredTurn]],
    drafts: Sequence[StoredFieldDraft],
    decided: Mapping[UUID, _Decided],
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
    return tuple(
        _exported_conversation(turns, by_turn, decided, name=name) for turns in conversations
    )


def _exported_conversation(
    newest_first: Sequence[StoredTurn],
    drafts: Mapping[UUID, Sequence[ExportedDraft]],
    decided: Mapping[UUID, _Decided],
    *,
    name: str | None,
) -> ExportedConversation:
    latest = newest_first[0]
    turns: list[ExportedTurn] = []
    # Of the nearest athlete turn so far: every part of its reply carries it.
    answered = _NOT_STORED
    for turn in reversed(newest_first):
        if turn.role is ChatRole.USER:
            answered = decided.get(turn.id, _NOT_STORED)
        shown = answered if turn.role is ChatRole.ASSISTANT else _NOT_STORED
        turns.append(
            ExportedTurn(
                role=turn.role,
                text=_exported_text(turn, name=name),
                sports=turn.sports,
                template_id=turn.template_id,
                template_version=turn.template_version,
                created_at=turn.created_at,
                drafts=tuple(drafts.get(turn.id, ())),
                intents=shown.intents,
                safety_result=shown.safety_result,
                tool_names=shown.tool_names,
            )
        )
    return ExportedConversation(
        id=latest.conversation_id,
        started_at=latest.started_at,
        last_message_at=latest.last_message_at,
        turns=tuple(turns),
    )


def _exported_text(turn: StoredTurn, *, name: str | None) -> str:
    # The caption typed with a photo is dropped: the export carries the label only.
    if turn.role is ChatRole.USER and is_photo_message(turn.text):
        return PHOTO_MESSAGE_LABEL
    return scrub_personal_data(turn.text, name=name)
