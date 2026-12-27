"""Migration adding `athlete_venues` (ADR-0027, ADR-0024, #967): an athlete's gyms with one row per
name in any case, gone with the athlete, and a clean downgrade."""

from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config

from ai_trainer.adapters.health import to_psycopg_dsn
from ai_trainer.settings import Settings

_PREVIOUS_REVISION = "f1c7b4e9a263"
_AT = datetime(2026, 12, 26, 9, 15, 30, 123456, tzinfo=UTC)


def _connect() -> psycopg.Connection[Any]:
    return psycopg.connect(to_psycopg_dsn(str(Settings().database_url)))


@pytest.fixture
def conn() -> Iterator[psycopg.Connection[Any]]:
    with _connect() as connection:
        yield connection
        connection.rollback()


def _insert_user(conn: psycopg.Connection[Any]) -> UUID:
    user_id = uuid4()
    conn.execute(
        "INSERT INTO users (id, sub, email, name, locale, status, created_at)"
        " VALUES (%s, %s, %s, 'Ada', 'en', 'active', %s)",
        (user_id, f"sub-{user_id}", f"{user_id}@example.com", _AT),
    )
    return user_id


def _insert_gym(
    conn: psycopg.Connection[Any],
    user_id: UUID,
    *,
    name: str = "Murall",
    disciplines: str = "{boulder,lead,top_rope}",
    boulder: str | None = None,
    route: str | None = None,
) -> None:
    conn.execute(
        "INSERT INTO athlete_venues (id, user_id, name, disciplines, boulder_grading,"
        " route_grading, created_at, updated_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (uuid4(), user_id, name, disciplines, boulder, route, _AT, _AT),
    )


def test_a_name_is_unique_per_athlete_in_any_case(conn: psycopg.Connection[Any]) -> None:
    user_id = _insert_user(conn)
    _insert_gym(conn, user_id)
    _insert_gym(conn, user_id, name="Avatar")
    _insert_gym(conn, _insert_user(conn))

    with pytest.raises(psycopg.errors.UniqueViolation) as refused:
        _insert_gym(conn, user_id, name="mURALL")
    assert refused.value.diag.constraint_name == "athlete_venues_user_id_lower_name_key"


@pytest.mark.parametrize(
    "wrong",
    [
        {"name": " "},
        {"name": "x" * 81},
        {"disciplines": "{boulder,surfing}"},
        {"boulder": "null"},
        {"route": '["french"]'},
    ],
    ids=["blank-name", "long-name", "discipline", "json-null-boulder", "array-route"],
)
def test_a_malformed_gym_is_refused(conn: psycopg.Connection[Any], wrong: dict[str, str]) -> None:
    user_id = _insert_user(conn)

    with pytest.raises(psycopg.errors.CheckViolation):
        _insert_gym(conn, user_id, **wrong)


def test_deleting_the_user_deletes_only_their_gyms(conn: psycopg.Connection[Any]) -> None:
    leaving, staying = _insert_user(conn), _insert_user(conn)
    _insert_gym(conn, leaving)
    _insert_gym(conn, staying)

    conn.execute("DELETE FROM users WHERE id = %s", (leaving,))

    left = conn.execute(
        "SELECT user_id FROM athlete_venues WHERE user_id IN (%s, %s)", (leaving, staying)
    ).fetchall()
    assert left == [(staying,)]


def test_downgrade_drops_the_table_and_upgrade_restores_it() -> None:
    alembic_config = Config("alembic.ini")
    command.downgrade(alembic_config, _PREVIOUS_REVISION)
    try:
        with _connect() as conn:
            gone = conn.execute("SELECT to_regclass('athlete_venues')").fetchone()
        assert gone == (None,)
    finally:
        command.upgrade(alembic_config, "head")
    with _connect() as conn:
        back = conn.execute("SELECT to_regclass('athlete_venues')::text").fetchone()
    assert back == ("athlete_venues",)
