"""Migrations `b3e7d915c2a8` and `c6f1a08e4d27` (ADR-0027, ADR-0024, #970): a session's and a
draft's link to the athlete's gym, expand only. Rows written before read no gym with their other
values kept; the link is keyed with `user_id`, so neither can point at another athlete's gym; and
removing a gym clears only the link. Both revisions downgrade and upgrade again."""

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from psycopg import sql

from ai_trainer.adapters.health import to_psycopg_dsn
from ai_trainer.settings import Settings

_BEFORE = "a8d4c2f6e197"
# Not head: a later revision may add a column to these rows (#1077 did).
_AFTER = "c6f1a08e4d27"
_TABLES = ("training_sessions", "session_drafts")


@dataclass(frozen=True)
class _Rows:
    user_id: UUID
    # The row's ID in each table.
    ids: dict[str, UUID]


def _connect() -> psycopg.Connection[Any]:
    return psycopg.connect(to_psycopg_dsn(str(Settings().database_url)))


def _rows(cur: psycopg.Cursor[Any]) -> _Rows:
    """A new athlete with one saved session and one pending draft."""
    user_id, conversation_id, message_id = uuid4(), uuid4(), uuid4()
    session_id, draft_id = uuid4(), uuid4()
    cur.execute(
        "INSERT INTO users (id, sub, email) VALUES (%s, %s, %s)",
        (user_id, str(user_id), f"{user_id}@example.com"),
    )
    cur.execute(
        "INSERT INTO conversations (id, user_id, title, created_at, last_message_at) "
        "VALUES (%s, %s, 'Climbed', now(), now())",
        (conversation_id, user_id),
    )
    cur.execute(
        "INSERT INTO chat_messages (id, user_id, conversation_id, role, text, created_at) "
        "VALUES (%s, %s, %s, 'user', '3 6A', now())",
        (message_id, user_id, conversation_id),
    )
    cur.execute(
        "INSERT INTO training_sessions (id, user_id, sport_id, occurred_on, timezone, payload, "
        "payload_version, created_at, updated_at) VALUES (%s, %s, 'climbing', '2026-12-26', "
        "'Europe/Warsaw', '{\"activities\": []}', 1, now(), now())",
        (session_id, user_id),
    )
    cur.execute(
        "INSERT INTO session_drafts (id, user_id, conversation_id, message_id, sport_id, draft, "
        "payload_version, status, created_at) "
        "VALUES (%s, %s, %s, %s, 'climbing', '{\"rpe\": 7}', 1, 'pending', now())",
        (draft_id, user_id, conversation_id, message_id),
    )
    return _Rows(user_id, {"training_sessions": session_id, "session_drafts": draft_id})


def _gym(cur: psycopg.Cursor[Any], user_id: UUID) -> UUID:
    gym_id = uuid4()
    cur.execute(
        "INSERT INTO athlete_venues (id, user_id, name, disciplines, created_at, updated_at) "
        "VALUES (%s, %s, 'Murall', '{boulder}', now(), now())",
        (gym_id, user_id),
    )
    return gym_id


def _set_gym(cur: psycopg.Cursor[Any], table: str, row_id: UUID, gym_id: UUID) -> None:
    cur.execute(
        sql.SQL("UPDATE {} SET athlete_venue_id = %s WHERE id = %s").format(sql.Identifier(table)),
        (gym_id, row_id),
    )


def _without_gym(cur: psycopg.Cursor[Any], table: str, row_id: UUID) -> tuple[Any, ...] | None:
    cur.execute(
        sql.SQL(
            "SELECT to_jsonb(t) - 'athlete_venue_id', t.athlete_venue_id FROM {} t WHERE id = %s"
        ).format(sql.Identifier(table)),
        (row_id,),
    )
    return cur.fetchone()


@pytest.fixture(scope="module")
def seeded_before() -> Iterator[tuple[_Rows, dict[str, Any]]]:
    """Rows written before the revisions, and what each held then."""
    cfg = Config("alembic.ini")
    try:
        command.downgrade(cfg, _BEFORE)
        with _connect() as conn, conn.cursor() as cur:
            rows = _rows(cur)
            held: dict[str, Any] = {}
            for table, row_id in rows.ids.items():
                cur.execute(
                    sql.SQL("SELECT to_jsonb(t) FROM {} t WHERE id = %s").format(
                        sql.Identifier(table)
                    ),
                    (row_id,),
                )
                (held[table],) = cur.fetchone() or (None,)
            conn.commit()
        command.upgrade(cfg, _AFTER)
        yield rows, held
    finally:
        command.upgrade(cfg, "head")


@pytest.mark.parametrize("table", _TABLES)
def test_an_existing_row_survives_with_no_gym(
    seeded_before: tuple[_Rows, dict[str, Any]], table: str
) -> None:
    rows, held = seeded_before
    with _connect() as conn, conn.cursor() as cur:
        assert _without_gym(cur, table, rows.ids[table]) == (held[table], None)
        cur.execute(
            "SELECT convalidated FROM pg_constraint WHERE conname = %s",
            (f"{table}_athlete_venue_id_user_id_fkey",),
        )
        assert cur.fetchall() == [(True,)]
        cur.execute(
            "SELECT indexdef FROM pg_indexes WHERE indexname = %s",
            (f"ix_{table}_user_id_athlete_venue_id",),
        )
        (indexdef,) = cur.fetchone() or ("",)
        assert "(user_id, athlete_venue_id)" in indexdef
        assert "WHERE (athlete_venue_id IS NOT NULL)" in indexdef


@pytest.mark.parametrize("table", _TABLES)
def test_another_athletes_gym_is_refused(
    seeded_before: tuple[_Rows, dict[str, Any]], table: str
) -> None:
    rows, _ = seeded_before
    with _connect() as conn, conn.cursor() as cur:
        theirs = _gym(cur, _rows(cur).user_id)
        with pytest.raises(
            psycopg.errors.ForeignKeyViolation, match=f"{table}_athlete_venue_id_user_id_fkey"
        ):
            _set_gym(cur, table, rows.ids[table], theirs)
        conn.rollback()


@pytest.mark.parametrize("table", _TABLES)
def test_removing_a_gym_clears_only_the_link(
    seeded_before: tuple[_Rows, dict[str, Any]], table: str
) -> None:
    rows, held = seeded_before
    with _connect() as conn, conn.cursor() as cur:
        gym_id = _gym(cur, rows.user_id)
        _set_gym(cur, table, rows.ids[table], gym_id)

        cur.execute("DELETE FROM athlete_venues WHERE id = %s", (gym_id,))

        assert _without_gym(cur, table, rows.ids[table]) == (held[table], None)
        conn.rollback()


def test_both_revisions_downgrade_and_upgrade_again(
    seeded_before: tuple[_Rows, dict[str, Any]],
) -> None:
    cfg = Config("alembic.ini")
    columns = (
        "SELECT count(*) FROM information_schema.columns "
        "WHERE table_name = ANY(%s) AND column_name = 'athlete_venue_id'"
    )
    command.downgrade(cfg, _BEFORE)
    with _connect() as conn, conn.cursor() as cur:
        cur.execute(columns, (list(_TABLES),))
        assert cur.fetchone() == (0,)
    command.upgrade(cfg, "head")
    with _connect() as conn, conn.cursor() as cur:
        cur.execute(columns, (list(_TABLES),))
        assert cur.fetchone() == (2,)
