"""Migration adding `admin_api_reads` (ADR-0038, ADR-0024, #801): expand-only audit table for
admin token GET reads, with check constraints, indexes, cascade delete on user/token deletion,
and clean downgrade."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from psycopg.types.json import Jsonb

from ai_trainer.adapters.health import to_psycopg_dsn
from ai_trainer.settings import Settings

_PREVIOUS_REVISION = "c4d8b2e5a179"
_AT = datetime(2026, 12, 1, 9, 15, 30, 123456, tzinfo=UTC)


def _connect() -> psycopg.Connection[Any]:
    return psycopg.connect(to_psycopg_dsn(str(Settings().database_url)))


def _insert_user(conn: psycopg.Connection[Any]) -> UUID:
    user_id = uuid4()
    conn.execute(
        "INSERT INTO users (id, sub, email, name, locale, status, created_at)"
        " VALUES (%s, %s, %s, 'Admin', 'en', 'active', %s)",
        (user_id, f"sub-{user_id}", f"{user_id}@example.com", _AT),
    )
    return user_id


def _insert_token(conn: psycopg.Connection[Any], user_id: UUID) -> UUID:
    token_id = uuid4()
    conn.execute(
        "INSERT INTO admin_tokens (id, user_id, token_hash, display_prefix, created_at,"
        " expires_at) VALUES (%s, %s, %s, %s, %s, %s)",
        (token_id, user_id, uuid4().hex * 2, "atk_3f9c", _AT, _AT + timedelta(days=7)),
    )
    return token_id


def _insert_read(
    conn: psycopg.Connection[Any],
    *,
    user_id: UUID,
    token_id: UUID,
    route: str = "/api/admin/knowledge/sources",
    parameters: object = None,
    row_count: int | None = 2,
    outcome: str = "ok",
) -> UUID:
    read_id = uuid4()
    params = Jsonb({"limit": "20"} if parameters is None else parameters)
    conn.execute(
        "INSERT INTO admin_api_reads (id, token_id, user_id, route, parameters, row_count,"
        " outcome, created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (read_id, token_id, user_id, route, params, row_count, outcome, _AT),
    )
    return read_id


@pytest.fixture
def conn() -> Iterator[psycopg.Connection[Any]]:
    """A connection whose writes are rolled back, so a refused insert leaves nothing behind."""
    with _connect() as connection:
        yield connection
        connection.rollback()


def test_accepts_ok_and_refused_rows_with_default_parameters(
    conn: psycopg.Connection[Any],
) -> None:
    user_id = _insert_user(conn)
    token_id = _insert_token(conn, user_id)

    ok_id = _insert_read(conn, user_id=user_id, token_id=token_id, row_count=0, outcome="ok")
    refused_id = uuid4()
    conn.execute(
        "INSERT INTO admin_api_reads (id, token_id, user_id, route, row_count, outcome,"
        " created_at) VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (refused_id, token_id, user_id, "/api/admin/knowledge/sources", None, "refused", _AT),
    )

    rows = conn.execute(
        "SELECT id, parameters, row_count, outcome FROM admin_api_reads"
        " WHERE id = ANY(%s) ORDER BY outcome",
        ([ok_id, refused_id],),
    ).fetchall()
    assert rows == [
        (ok_id, {"limit": "20"}, 0, "ok"),
        (refused_id, {}, None, "refused"),
    ]


@pytest.mark.parametrize("bad_route", ["", "   "], ids=["empty", "spaces"])
def test_blank_route_is_refused(conn: psycopg.Connection[Any], bad_route: str) -> None:
    user_id = _insert_user(conn)
    token_id = _insert_token(conn, user_id)

    with pytest.raises(psycopg.errors.CheckViolation, match="admin_api_reads_route"):
        _insert_read(conn, user_id=user_id, token_id=token_id, route=bad_route)


def test_non_object_parameters_is_refused(conn: psycopg.Connection[Any]) -> None:
    user_id = _insert_user(conn)
    token_id = _insert_token(conn, user_id)

    with pytest.raises(psycopg.errors.CheckViolation, match="admin_api_reads_parameters"):
        _insert_read(conn, user_id=user_id, token_id=token_id, parameters=["not", "an", "object"])


def test_negative_row_count_is_refused(conn: psycopg.Connection[Any]) -> None:
    user_id = _insert_user(conn)
    token_id = _insert_token(conn, user_id)

    with pytest.raises(psycopg.errors.CheckViolation, match="admin_api_reads_row_count"):
        _insert_read(conn, user_id=user_id, token_id=token_id, row_count=-1)


def test_unknown_outcome_is_refused(conn: psycopg.Connection[Any]) -> None:
    user_id = _insert_user(conn)
    token_id = _insert_token(conn, user_id)

    with pytest.raises(psycopg.errors.CheckViolation, match="admin_api_reads_outcome"):
        _insert_read(conn, user_id=user_id, token_id=token_id, outcome="error")


def test_admin_api_reads_cascade_on_user_delete(conn: psycopg.Connection[Any]) -> None:
    user_id = _insert_user(conn)
    token_id = _insert_token(conn, user_id)
    read_id = _insert_read(conn, user_id=user_id, token_id=token_id)

    conn.execute("DELETE FROM users WHERE id = %s", (user_id,))

    assert (
        conn.execute("SELECT 1 FROM admin_api_reads WHERE id = %s", (read_id,)).fetchone() is None
    )


def test_admin_api_reads_cascade_on_token_delete(conn: psycopg.Connection[Any]) -> None:
    user_id = _insert_user(conn)
    token_id = _insert_token(conn, user_id)
    read_id = _insert_read(conn, user_id=user_id, token_id=token_id)

    conn.execute("DELETE FROM admin_tokens WHERE id = %s", (token_id,))

    assert (
        conn.execute("SELECT 1 FROM admin_api_reads WHERE id = %s", (read_id,)).fetchone() is None
    )


def test_admin_api_reads_has_expected_indexes() -> None:
    with _connect() as conn:
        indexes = {
            row[0]
            for row in conn.execute(
                "SELECT indexname FROM pg_indexes WHERE tablename = 'admin_api_reads'"
            )
        }
    assert {
        "ix_admin_api_reads_user_id",
        "ix_admin_api_reads_token_id",
        "ix_admin_api_reads_created_at",
    } <= indexes


def test_downgrade_reverses_the_revision_cleanly() -> None:
    cfg = Config("alembic.ini")
    try:
        command.downgrade(cfg, _PREVIOUS_REVISION)
        with _connect() as conn:
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
                )
            }
        assert "admin_api_reads" not in tables
        command.upgrade(cfg, "head")
        with _connect() as conn:
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
                )
            }
        assert "admin_api_reads" in tables
    finally:
        command.upgrade(cfg, "head")
