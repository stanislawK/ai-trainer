"""Migrations `28728c306976` and `4a493e72c1a4` (ADR-0037, ADR-0024, #676): the athlete's
machines and an entry's link to one, expand only. An entry seeded before reads no machine with
its other values kept; the link is keyed with `user_id`, so an entry can't point at another
athlete's machine; deleting a machine clears only the link, and the account takes its machines.
Both revisions downgrade and upgrade again on an empty database."""

from collections.abc import Iterator
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config

from ai_trainer.adapters.health import to_psycopg_dsn
from ai_trainer.settings import Settings

_BEFORE = "d076e3a63f7b"


def _connect() -> psycopg.Connection[Any]:
    return psycopg.connect(to_psycopg_dsn(str(Settings().database_url)))


def _user(cur: psycopg.Cursor[Any]) -> UUID:
    user_id = uuid4()
    cur.execute(
        "INSERT INTO users (id, sub, email) VALUES (%s, %s, %s)",
        (user_id, str(user_id), f"{user_id}@example.com"),
    )
    return user_id


def _entry(cur: psycopg.Cursor[Any], user_id: UUID) -> UUID:
    session_id, entry_id = uuid4(), uuid4()
    cur.execute(
        "INSERT INTO training_sessions (id, user_id, sport_id, occurred_on, timezone, payload, "
        "payload_version, created_at, updated_at) VALUES (%s, %s, 'gym', '2026-11-30', "
        "'Europe/Warsaw', '{}', 8, now(), now())",
        (session_id, user_id),
    )
    cur.execute(
        "INSERT INTO gym_exercise_entries (id, user_id, session_id, position, name_as_typed, "
        "measure, rir) VALUES (%s, %s, %s, 1, 'leg press', 'load_reps', 2)",
        (entry_id, user_id, session_id),
    )
    cur.execute(
        "INSERT INTO gym_sets (id, user_id, entry_id, set_no, reps, load_kg, load_original) "
        "VALUES (%s, %s, %s, 1, 10, 120, '120 kg')",
        (uuid4(), user_id, entry_id),
    )
    return entry_id


def _machine(cur: psycopg.Cursor[Any], user_id: UUID, label: str = "Leg press") -> UUID:
    machine_id = uuid4()
    cur.execute(
        "INSERT INTO athlete_machines (id, user_id, label, kind, brand) "
        "VALUES (%s, %s, %s, 'leg press', 'Technogym')",
        (machine_id, user_id, label),
    )
    return machine_id


@pytest.fixture(scope="module")
def seeded_before() -> Iterator[UUID]:
    """An entry written before the revisions, by its id."""
    cfg = Config("alembic.ini")
    try:
        command.downgrade(cfg, _BEFORE)
        with _connect() as conn, conn.cursor() as cur:
            entry_id = _entry(cur, _user(cur))
            conn.commit()
        command.upgrade(cfg, "head")
        yield entry_id
    finally:
        command.upgrade(cfg, "head")


def test_an_existing_entry_reads_no_machine_and_keeps_its_values(seeded_before: UUID) -> None:
    with _connect() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT name_as_typed, measure, rir, athlete_machine_id FROM gym_exercise_entries "
            "WHERE id = %s",
            (seeded_before,),
        )
        assert cur.fetchall() == [("leg press", "load_reps", 2, None)]
        cur.execute(
            "SELECT conname, convalidated FROM pg_constraint "
            "WHERE conname = 'gym_exercise_entries_athlete_machine_id_user_id_fkey'"
        )
        assert cur.fetchall() == [("gym_exercise_entries_athlete_machine_id_user_id_fkey", True)]
        cur.execute(
            "SELECT indexdef FROM pg_indexes "
            "WHERE indexname = 'ix_gym_exercise_entries_user_id_athlete_machine_id'"
        )
        (indexdef,) = cur.fetchone() or ("",)
        assert "(user_id, athlete_machine_id)" in indexdef
        assert "WHERE (athlete_machine_id IS NOT NULL)" in indexdef


def test_match_text_is_normalised_from_label_kind_brand_and_model(seeded_before: UUID) -> None:
    with _connect() as conn, conn.cursor() as cur:
        user_id = _user(cur)
        machine_id = _machine(cur, user_id, label="  Leg  PRESS ")
        cur.execute("SELECT match_text FROM athlete_machines WHERE id = %s", (machine_id,))
        assert cur.fetchone() == ("leg press leg press technogym",)
        conn.rollback()


def test_a_label_is_unique_per_athlete_whatever_its_case(seeded_before: UUID) -> None:
    with _connect() as conn, conn.cursor() as cur:
        user_id = _user(cur)
        _machine(cur, user_id, label="Leg press")
        _machine(cur, _user(cur), label="Leg press")
        with pytest.raises(
            psycopg.errors.UniqueViolation, match="athlete_machines_user_id_label_key"
        ):
            _machine(cur, user_id, label="LEG PRESS")
        conn.rollback()


def test_entry_cannot_reference_other_users_machine(seeded_before: UUID) -> None:
    with _connect() as conn, conn.cursor() as cur:
        theirs = _machine(cur, _user(cur))
        with pytest.raises(
            psycopg.errors.ForeignKeyViolation,
            match="gym_exercise_entries_athlete_machine_id_user_id_fkey",
        ):
            cur.execute(
                "UPDATE gym_exercise_entries SET athlete_machine_id = %s WHERE id = %s",
                (theirs, seeded_before),
            )
        conn.rollback()


def test_deleting_machine_nulls_only_the_link(seeded_before: UUID) -> None:
    with _connect() as conn, conn.cursor() as cur:
        user_id = _user(cur)
        entry_id = _entry(cur, user_id)
        machine_id = _machine(cur, user_id)
        cur.execute(
            "UPDATE gym_exercise_entries SET athlete_machine_id = %s WHERE id = %s",
            (machine_id, entry_id),
        )

        cur.execute("DELETE FROM athlete_machines WHERE id = %s", (machine_id,))

        cur.execute(
            "SELECT user_id, name_as_typed, athlete_machine_id FROM gym_exercise_entries "
            "WHERE id = %s",
            (entry_id,),
        )
        assert cur.fetchall() == [(user_id, "leg press", None)]
        cur.execute("SELECT count(*) FROM gym_sets WHERE entry_id = %s", (entry_id,))
        assert cur.fetchone() == (1,)
        conn.rollback()


def test_deleting_the_account_removes_its_machines(seeded_before: UUID) -> None:
    with _connect() as conn, conn.cursor() as cur:
        leaving, staying = _user(cur), _user(cur)
        _machine(cur, leaving)
        _machine(cur, staying)

        cur.execute("DELETE FROM users WHERE id = %s", (leaving,))

        cur.execute(
            "SELECT user_id FROM athlete_machines WHERE user_id IN (%s, %s)", (leaving, staying)
        )
        assert cur.fetchall() == [(staying,)]
        conn.rollback()


def test_upgrade_and_downgrade_on_empty_database(seeded_before: UUID) -> None:
    cfg = Config("alembic.ini")
    command.downgrade(cfg, _BEFORE)
    with _connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT to_regclass('athlete_machines')")
        assert cur.fetchone() == (None,)
        cur.execute(
            "SELECT count(*) FROM information_schema.columns "
            "WHERE table_name = 'gym_exercise_entries' AND column_name = 'athlete_machine_id'"
        )
        assert cur.fetchone() == (0,)
    command.upgrade(cfg, "head")
    with _connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT to_regclass('athlete_machines')")
        assert cur.fetchone() == ("athlete_machines",)
