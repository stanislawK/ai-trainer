"""Migrations `e4a7c3f1b6d2` and `f5b8d4a2c7e3` (ADR-0043, ADR-0024, #1077): the four plan tables
and the nullable link from a draft and a session to the planned session, expand only. Rows written
before keep their values and read no planned session; the link never reaches another athlete's
plan; and the partial index keeps one active plan per athlete and sport."""

from collections.abc import Iterator
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from psycopg import sql

from tests.integration.migrations.test_session_venue_migration import _connect, _Rows, _rows

_BEFORE = "d8f2b1c4e9a3"
_PLAN_TABLES = ("training_plans", "plan_phases", "plan_sessions", "plan_drafts")
_LINKED = ("training_sessions", "session_drafts")


def _existing(cur: psycopg.Cursor[Any], tables: tuple[str, ...]) -> int:
    cur.execute(
        "SELECT count(*) FROM information_schema.tables "
        "WHERE table_schema = 'public' AND table_name = ANY(%s)",
        (list(tables),),
    )
    (count,) = cur.fetchone() or (0,)
    return int(count)


def _held(cur: psycopg.Cursor[Any], table: str, row_id: UUID) -> Any:
    cur.execute(
        sql.SQL("SELECT to_jsonb(t) FROM {} t WHERE id = %s").format(sql.Identifier(table)),
        (row_id,),
    )
    (row,) = cur.fetchone() or (None,)
    return row


def _plan(cur: psycopg.Cursor[Any], user_id: UUID, *, status: str = "active") -> UUID:
    plan_id = uuid4()
    cur.execute(
        "INSERT INTO training_plans (id, user_id, sport_id, status, version, title, goal_text, "
        "weeks_count, start_date, assumptions_json, why_summary, evidence_notes, created_at, "
        "updated_at) VALUES (%s, %s, 'gym', %s, 1, 'Start', 'Get stronger', 8, '2026-12-28', "
        "'[]', 'Why', '', now(), now())",
        (plan_id, user_id, status),
    )
    return plan_id


def _planned_session(cur: psycopg.Cursor[Any], user_id: UUID) -> UUID:
    plan_id, phase_id, session_id = _plan(cur, user_id), uuid4(), uuid4()
    cur.execute(
        "INSERT INTO plan_phases (id, user_id, plan_id, position, name, start_week, end_week, "
        "focus_summary) VALUES (%s, %s, %s, 1, 'Learn', 1, 8, 'Technique')",
        (phase_id, user_id, plan_id),
    )
    cur.execute(
        "INSERT INTO plan_sessions (id, user_id, plan_id, phase_id, week_number, scheduled_date, "
        "sport_id, title, duration_min, effort_label, why_line, workout_json, citations_json, "
        "status) VALUES (%s, %s, %s, %s, 1, '2026-12-28', 'gym', 'Full body', 45, 'Easy', 'Why', "
        "'{}', '[]', 'planned')",
        (session_id, user_id, plan_id, phase_id),
    )
    return session_id


def _link(cur: psycopg.Cursor[Any], table: str, row_id: UUID, planned: UUID) -> None:
    cur.execute(
        sql.SQL("UPDATE {} SET plan_session_id = %s WHERE id = %s").format(sql.Identifier(table)),
        (planned, row_id),
    )


@pytest.fixture(scope="module")
def seeded_before() -> Iterator[tuple[_Rows, dict[str, Any]]]:
    """Rows written before the revisions, and what each held then."""
    cfg = Config("alembic.ini")
    try:
        command.downgrade(cfg, _BEFORE)
        with _connect() as conn, conn.cursor() as cur:
            assert _existing(cur, _PLAN_TABLES) == 0
            rows = _rows(cur)
            held = {table: _held(cur, table, row_id) for table, row_id in rows.ids.items()}
            conn.commit()
        command.upgrade(cfg, "head")
        yield rows, held
    finally:
        command.upgrade(cfg, "head")


def test_upgrade_adds_plan_tables_and_nullable_links(
    seeded_before: tuple[_Rows, dict[str, Any]],
) -> None:
    rows, held = seeded_before
    with _connect() as conn, conn.cursor() as cur:
        assert _existing(cur, _PLAN_TABLES) == len(_PLAN_TABLES)
        for table in _LINKED:
            assert _held(cur, table, rows.ids[table]) == held[table] | {"plan_session_id": None}
            cur.execute(
                "SELECT convalidated FROM pg_constraint WHERE conname = %s",
                (f"{table}_plan_session_id_user_id_fkey",),
            )
            assert cur.fetchall() == [(True,)]
            cur.execute(
                "SELECT indexdef FROM pg_indexes WHERE indexname = %s",
                (f"ix_{table}_user_id_plan_session_id",),
            )
            (indexdef,) = cur.fetchone() or ("",)
            assert "WHERE (plan_session_id IS NOT NULL)" in indexdef


@pytest.mark.parametrize("table", _LINKED)
def test_another_athletes_planned_session_is_refused(
    seeded_before: tuple[_Rows, dict[str, Any]], table: str
) -> None:
    rows, _ = seeded_before
    with _connect() as conn, conn.cursor() as cur:
        theirs = _planned_session(cur, _rows(cur).user_id)
        with pytest.raises(
            psycopg.errors.ForeignKeyViolation, match=f"{table}_plan_session_id_user_id_fkey"
        ):
            _link(cur, table, rows.ids[table], theirs)
        conn.rollback()


def test_a_second_active_plan_in_one_sport_is_refused(
    seeded_before: tuple[_Rows, dict[str, Any]],
) -> None:
    rows, _ = seeded_before
    with _connect() as conn, conn.cursor() as cur:
        _plan(cur, rows.user_id)
        _plan(cur, rows.user_id, status="paused")
        with pytest.raises(psycopg.errors.UniqueViolation, match="training_plans_one_active_key"):
            _plan(cur, rows.user_id)
        conn.rollback()


def test_both_revisions_downgrade_and_upgrade_again(
    seeded_before: tuple[_Rows, dict[str, Any]],
) -> None:
    cfg = Config("alembic.ini")
    command.downgrade(cfg, _BEFORE)
    with _connect() as conn, conn.cursor() as cur:
        assert _existing(cur, _PLAN_TABLES) == 0
    command.upgrade(cfg, "head")
    with _connect() as conn, conn.cursor() as cur:
        assert _existing(cur, _PLAN_TABLES) == len(_PLAN_TABLES)
