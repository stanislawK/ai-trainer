"""The database integration and migration tests run on: `<db>_test`, beside the app's `<db>` on the
same server (ADR-0013, #878). E2E specs keep the app's database (`tests/e2e/conftest.py`).

`tests/conftest.py` points `DATABASE_URL` at it at import. The integration and migration
conftests call `ensure` once per process, which rebuilds the database only when it is missing or
when `migrations/` changed. `python -m tests.database` (`make test-db-reset`) always rebuilds it."""

import hashlib
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import psycopg
from psycopg import sql
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url

from scripts.worktree import suite_database_url, undroppable_reason
from tests import server_lock

ROOT = Path(__file__).resolve().parents[1]
# The app's own URL, kept for the e2e specs. Xdist workers and nested pytest runs inherit it, so
# they derive the suite's URL from it and never add `_test` twice.
APP_DATABASE_URL = "AI_TRAINER_APP_DATABASE_URL"


class SuiteDatabaseError(Exception):
    """The suite's database may not be dropped, or could not be built."""


class _AppDatabase(BaseSettings):
    """`DATABASE_URL` as the app reads it, without the settings the app also requires."""

    model_config = SettingsConfigDict(env_file_encoding="utf-8", extra="ignore")

    database_url: str | None = None


def point_at_suite_database(env_file: Path = ROOT / ".env") -> None:
    """Sets `DATABASE_URL` to `<db>_test`. With no URL configured it does nothing: unit and ops
    tests need no database."""
    app_url = os.environ.get(APP_DATABASE_URL) or _AppDatabase(_env_file=env_file).database_url
    if app_url:
        os.environ[APP_DATABASE_URL] = app_url
        os.environ["DATABASE_URL"] = suite_database_url(app_url)


def fingerprint(migrations: Path) -> str:
    """A hash of the names and contents of the Python files under `migrations`."""
    digest = hashlib.sha256()
    for path in sorted(migrations.rglob("*.py")):
        content = path.read_bytes()
        digest.update(f"{path.relative_to(migrations).as_posix()}\0{len(content)}\0".encode())
        digest.update(content)
    return digest.hexdigest()


def ensure(url: str, *, checkout: Path = ROOT, force: bool = False) -> bool:
    """Makes sure `url`'s database holds `checkout`'s migrations; True when it was rebuilt.

    An unchanged database is recognised without the server-wide lock, so a rerun never waits for
    another checkout. A rebuild ends every other connection to the database."""
    if reason := undroppable_reason(url):
        raise SuiteDatabaseError(f"refusing to rebuild the test database: {reason}")
    name = make_url(url).database or ""
    wanted = fingerprint(checkout / "migrations")
    server = server_lock.server_wide_lock_dsn(url)
    if not force:
        with psycopg.connect(server, autocommit=True) as conn:
            if _built_from(conn, name) == wanted:
                return False
    with server_lock.server_wide_lock(server) as conn:
        # Another worker may have rebuilt it while this one waited.
        if not force and _built_from(conn, name) == wanted:
            return False
        identifier = sql.Identifier(name)
        conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(identifier))
        conn.execute(sql.SQL("CREATE DATABASE {}").format(identifier))
        _migrate(url, checkout)
        # Last, so a half-built database never matches.
        conn.execute(
            sql.SQL("COMMENT ON DATABASE {} IS {}").format(identifier, sql.Literal(wanted))
        )
    return True


def _built_from(conn: psycopg.Connection[Any], name: str) -> str | None:
    """The fingerprint kept as the database's comment; None when either is missing."""
    row = conn.execute(
        "SELECT shobj_description(oid, 'pg_database') FROM pg_database WHERE datname = %s", [name]
    ).fetchone()
    return row[0] if row else None


def _migrate(url: str, checkout: Path) -> None:
    """In a process of its own: Alembic's `fileConfig` would change this one's logging."""
    done = subprocess.run(
        [sys.executable, "-m", "alembic", "-c", str(checkout / "alembic.ini"), "upgrade", "head"],
        cwd=ROOT,
        env={**os.environ, "DATABASE_URL": url},
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode != 0:
        raise SuiteDatabaseError(f"migrating the test database failed:\n{done.stderr}")


def main() -> int:
    # Sets the placeholder settings the migrations need and points at the suite's database.
    import tests.conftest  # noqa: F401 -- imported for its effect on the environment

    url = os.environ.get("DATABASE_URL")
    if not url:
        print("test database: DATABASE_URL is not set", file=sys.stderr)
        return 1
    try:
        ensure(url, force=True)
    except (SuiteDatabaseError, psycopg.Error) as error:
        print(f"test database: {error}", file=sys.stderr)
        return 1
    print(f"test database: rebuilt {make_url(url).database}")
    return 0


if __name__ == "__main__":
    sys.exit(main())  # pragma: no cover -- only runs via `python -m`, not import
