"""Migration `f1c7b4e9a263` (ADR-0022, ADR-0040, ADR-0024, #931): when the athlete deleted the
session a draft made, expand only. A draft stored before reads NULL with its other values kept,
and the revision downgrades and upgrades again."""

from collections.abc import Iterator
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config

from ai_trainer.adapters.health import to_psycopg_dsn
from ai_trainer.settings import Settings

_BEFORE = "e6b3a8d2f047"
_COLUMN = (
    "SELECT data_type, is_nullable, column_default FROM information_schema.columns "
    "WHERE (table_name, column_name) = ('session_drafts', 'session_deleted_at')"
)


def _connect() -> psycopg.Connection[Any]:
    return psycopg.connect(to_psycopg_dsn(str(Settings().database_url)))


@pytest.fixture(scope="module")
def seeded_before() -> Iterator[UUID]:
    """A confirmed draft with no session, as an undo or a delete left it before the revision."""
    cfg = Config("alembic.ini")
    user_id, conversation_id, message_id, draft_id = (uuid4() for _ in range(4))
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
                "VALUES (%s, %s, %s, 'user', 'Import rides from Intervals.icu', now())",
                (message_id, user_id, conversation_id),
            )
            cur.execute(
                "INSERT INTO session_drafts (id, user_id, conversation_id, message_id, sport_id, "
                "draft, payload_version, status, created_at, resolved_at) "
                "VALUES (%s, %s, %s, %s, 'cycling', '{\"rpe\": 6}', 2, 'confirmed', now(), now())",
                (draft_id, user_id, conversation_id, message_id),
            )
            conn.commit()
        command.upgrade(cfg, "head")
        yield draft_id
    finally:
        command.upgrade(cfg, "head")


def test_an_existing_draft_keeps_its_values_and_reads_null(seeded_before: UUID) -> None:
    with _connect() as conn:
        assert conn.execute(_COLUMN).fetchone() == ("timestamp with time zone", "YES", None)
        assert conn.execute(
            "SELECT draft, status, session_id, session_deleted_at FROM session_drafts "
            "WHERE id = %s",
            (seeded_before,),
        ).fetchall() == [({"rpe": 6}, "confirmed", None, None)]


def test_the_revision_downgrades_and_upgrades_again(seeded_before: UUID) -> None:
    cfg = Config("alembic.ini")
    command.downgrade(cfg, _BEFORE)
    with _connect() as conn:
        assert conn.execute(_COLUMN).fetchall() == []
    command.upgrade(cfg, "head")
    with _connect() as conn:
        assert len(conn.execute(_COLUMN).fetchall()) == 1
        assert conn.execute(
            "SELECT count(*) FROM session_drafts WHERE id = %s", (seeded_before,)
        ).fetchone() == (1,)
