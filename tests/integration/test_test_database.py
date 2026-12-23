"""The suite's own database (`tests/database.py`, ADR-0013, #878): built beside the app's, rebuilt
only when it must be, and never the app's.

The rebuild tests use databases of their own, named per process. The code under test takes the
server-wide lock itself, so this module joins the `db_schema` group but not
`SERVER_WIDE_MODULES`."""

import os
import shutil
import subprocess
import sys
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import psycopg
import pytest
from psycopg import sql
from sqlalchemy.engine import make_url

from ai_trainer.adapters.health import to_psycopg_dsn
from ai_trainer.settings import Settings
from tests import database, server_lock

HERE = "tests/integration/test_test_database.py"
INTEGRATION = f"{HERE}::test_integration_tests_run_on_the_test_database"
E2E = "tests/e2e/test_app_database.py::test_specs_use_the_apps_database"


def _url(name: str) -> str:
    url = make_url(str(Settings().database_url)).set(database=name)
    return url.render_as_string(hide_password=False)


def _execute(url: str, statement: str) -> list[tuple[object, ...]]:
    with psycopg.connect(to_psycopg_dsn(url), autocommit=True) as conn:
        cursor = conn.execute(sql.SQL(statement))
        return cursor.fetchall() if cursor.description else []


def _drop(name: str) -> None:
    with psycopg.connect(server_lock.server_wide_lock_dsn(), autocommit=True) as conn:
        conn.execute(
            sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name))
        )


@pytest.fixture
def scratch() -> Iterator[str]:
    """The URL of a suite database only this process uses; it doesn't exist yet."""
    name = f"{make_url(str(Settings().database_url)).database}_{os.getpid()}_test"
    _drop(name)
    yield _url(name)
    _drop(name)


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    """A copy of the migrations a test may edit."""
    shutil.copy(database.ROOT / "alembic.ini", tmp_path)
    shutil.copytree(
        database.ROOT / "migrations",
        tmp_path / "migrations",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    return tmp_path


def _marked(url: str) -> bool:
    """Whether the database still holds `_mark`'s table, so was not rebuilt since."""
    return _execute(url, "SELECT to_regclass('public.marker') IS NOT NULL") == [(True,)]


def _mark(url: str) -> None:
    _execute(url, "CREATE TABLE marker (id int)")


def test_integration_tests_run_on_the_test_database() -> None:
    app = make_url(os.environ[database.APP_DATABASE_URL])
    url = str(Settings().database_url)

    assert _execute(url, "SELECT current_database()") == [(f"{app.database}_test",)]
    assert _execute(url, "SELECT count(*) FROM alembic_version") == [(1,)]


def _waiting_for_the_lock() -> int:
    with psycopg.connect(server_lock.server_wide_lock_dsn()) as conn:
        row = conn.execute(
            "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted"
            " AND objid = %s",
            [server_lock.SERVER_WIDE_LOCK_KEY],
        ).fetchone()
    assert row is not None
    return int(row[0])


def test_an_edited_migration_rebuilds_once_across_workers(scratch: str, checkout: Path) -> None:
    """Every worker sees the stale database before the first one gets the lock."""
    assert database.ensure(scratch, checkout=checkout)
    _mark(scratch)
    edited = next((checkout / "migrations/versions").glob("e8b1f4c7a2d9_*.py"))
    edited.write_text(
        edited.read_text().replace(
            "def upgrade() -> None:\n",
            'def upgrade() -> None:\n    op.execute("CREATE TABLE edited (id int)")\n',
        )
    )

    workers = 3
    with ThreadPoolExecutor(workers) as pool:
        with server_lock.server_wide_lock(server_lock.server_wide_lock_dsn()):
            runs = [
                pool.submit(database.ensure, scratch, checkout=checkout) for _ in range(workers)
            ]
            deadline = time.monotonic() + 30
            while _waiting_for_the_lock() < workers and time.monotonic() < deadline:
                time.sleep(0.05)
        rebuilt = [run.result() for run in runs]

    assert sorted(rebuilt) == [False, False, True]
    assert not _marked(scratch)
    assert _execute(scratch, "SELECT to_regclass('public.edited') IS NOT NULL") == [(True,)]


def test_an_unchanged_rerun_takes_no_server_lock(
    scratch: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert database.ensure(scratch)
    _mark(scratch)
    # Another checkout holds the lock, so taking it would fail at once.
    with server_lock.server_wide_lock(server_lock.server_wide_lock_dsn()):
        monkeypatch.setattr(server_lock, "LOCK_TIMEOUT", "100ms")
        assert not database.ensure(scratch)
        with pytest.raises(psycopg.errors.LockNotAvailable):
            database.ensure(scratch, force=True)

    assert _marked(scratch)


def test_a_half_built_database_is_rebuilt(scratch: str, checkout: Path) -> None:
    head = next((checkout / "migrations/versions").glob("e8b1f4c7a2d9_*.py"))
    whole = head.read_text()
    head.write_text(
        whole.replace(
            "def upgrade() -> None:\n",
            'def upgrade() -> None:\n    raise RuntimeError("cut short")\n',
        )
    )
    with pytest.raises(database.SuiteDatabaseError, match="cut short"):
        database.ensure(scratch, checkout=checkout)
    # The same files again: only the missing comment tells this database is not whole.
    with pytest.raises(database.SuiteDatabaseError, match="cut short"):
        database.ensure(scratch, checkout=checkout)

    head.write_text(whole)
    assert database.ensure(scratch, checkout=checkout)
    assert _execute(scratch, "SELECT count(*) FROM alembic_version") == [(1,)]


@pytest.mark.parametrize("order", [(INTEGRATION, E2E), (E2E, INTEGRATION)], ids=["up", "down"])
def test_mixed_run_keeps_each_suite_on_its_database(order: tuple[str, str]) -> None:
    run = subprocess.run(
        [sys.executable, "-m", "pytest", *order, "-n", "0", "-v", "-p", "no:cacheprovider"],
        cwd=database.ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )

    assert run.returncode == 0, run.stdout + run.stderr
    assert "2 passed" in run.stdout
    assert run.stdout.index(order[0]) < run.stdout.index(order[1])


def test_reset_clears_test_rows_and_leaves_the_apps_database(scratch: str) -> None:
    """`make test-db-reset`, with `scratch` standing in for the app's database."""
    app_name = make_url(scratch).database or ""
    suite = _url(f"{app_name}_test")
    try:
        assert database.ensure(scratch)
        assert database.ensure(suite)
        _mark(scratch)
        _mark(suite)

        run = subprocess.run(
            [sys.executable, "-m", "tests.database"],
            cwd=database.ROOT,
            env={**os.environ, database.APP_DATABASE_URL: scratch},
            capture_output=True,
            text=True,
            check=False,
            timeout=300,
        )

        assert run.returncode == 0, run.stdout + run.stderr
        assert f"{app_name}_test" in run.stdout
        assert not _marked(suite)
        assert _execute(suite, "SELECT count(*) FROM alembic_version") == [(1,)]
        assert _marked(scratch)
    finally:
        _drop(f"{app_name}_test")


def test_reset_on_a_remote_host_exits_non_zero_with_the_reason() -> None:
    remote = "postgresql+psycopg://u:p@db.example.com/app"
    run = subprocess.run(
        [sys.executable, "-m", "tests.database"],
        cwd=database.ROOT,
        env={**os.environ, database.APP_DATABASE_URL: remote},
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )

    assert run.returncode == 1
    assert "loopback" in run.stderr
    assert "Traceback" not in run.stderr
    assert "u:p" not in run.stderr
