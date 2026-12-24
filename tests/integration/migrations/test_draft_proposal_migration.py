"""Migrations `b7d3f0a9c614` and `c8e4a1b0d725` (ADR-0022, ADR-0034, ADR-0024, #806): a draft's
first proposal and an event's link to its draft, expand only. A draft and an event stored before
read NULL with their other values kept, and the link ends validated and indexed. Both revisions
downgrade and upgrade again."""

from collections.abc import Iterator
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config

from ai_trainer.adapters.health import to_psycopg_dsn
from ai_trainer.settings import Settings

_BEFORE = "27cbffb1ec83"
_FK = "feedback_events_draft_id_user_id_fkey"


def _connect() -> psycopg.Connection[Any]:
    return psycopg.connect(to_psycopg_dsn(str(Settings().database_url)))


@pytest.fixture(scope="module")
def seeded_before() -> Iterator[tuple[UUID, UUID]]:
    """A draft and an event written before the revisions, by their ids."""
    cfg = Config("alembic.ini")
    user_id, conversation_id, message_id, draft_id, event_id = (uuid4() for _ in range(5))
    try:
        command.downgrade(cfg, _BEFORE)
        with _connect() as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO users (id, sub, email) VALUES (%s, %s, %s)",
                (user_id, str(user_id), f"{user_id}@example.com"),
            )
            cur.execute(
                "INSERT INTO conversations (id, user_id, created_at, last_message_at) "
                "VALUES (%s, %s, now(), now())",
                (conversation_id, user_id),
            )
            cur.execute(
                "INSERT INTO chat_messages (id, user_id, conversation_id, role, text, created_at) "
                "VALUES (%s, %s, %s, 'user', '3 6A', now())",
                (message_id, user_id, conversation_id),
            )
            cur.execute(
                "INSERT INTO session_drafts (id, user_id, conversation_id, message_id, sport_id, "
                "draft, payload_version, status, created_at) "
                "VALUES (%s, %s, %s, %s, 'climbing', '{\"rpe\": 6}', 1, 'pending', now())",
                (draft_id, user_id, conversation_id, message_id),
            )
            cur.execute(
                "INSERT INTO feedback_events (id, user_id, kind, fields) "
                "VALUES (%s, %s, 'draft_edited', '{rpe}')",
                (event_id, user_id),
            )
            conn.commit()
        command.upgrade(cfg, "head")
        yield draft_id, event_id
    finally:
        command.upgrade(cfg, "head")


def test_an_existing_draft_and_event_keep_their_values_and_read_null(
    seeded_before: tuple[UUID, UUID],
) -> None:
    draft_id, event_id = seeded_before
    with _connect() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT draft, status, proposed_draft FROM session_drafts WHERE id = %s", (draft_id,)
        )
        assert cur.fetchall() == [({"rpe": 6}, "pending", None)]
        cur.execute("SELECT kind, fields, draft_id FROM feedback_events WHERE id = %s", (event_id,))
        assert cur.fetchall() == [("draft_edited", ["rpe"], None)]


def test_the_link_is_validated_and_indexed(seeded_before: tuple[UUID, UUID]) -> None:
    with _connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT convalidated FROM pg_constraint WHERE conname = %s", (_FK,))
        assert cur.fetchall() == [(True,)]
        cur.execute(
            "SELECT i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
            "WHERE c.relname = 'ix_feedback_events_draft_id'"
        )
        assert cur.fetchall() == [(True,)]


def test_both_revisions_downgrade_and_upgrade_again(seeded_before: tuple[UUID, UUID]) -> None:
    cfg = Config("alembic.ini")
    columns = (
        "SELECT count(*) FROM information_schema.columns WHERE (table_name, column_name) IN "
        "(('session_drafts', 'proposed_draft'), ('feedback_events', 'draft_id'))"
    )
    command.downgrade(cfg, _BEFORE)
    with _connect() as conn:
        assert conn.execute(columns).fetchone() == (0,)
    command.upgrade(cfg, "head")
    with _connect() as conn:
        assert conn.execute(columns).fetchone() == (2,)
