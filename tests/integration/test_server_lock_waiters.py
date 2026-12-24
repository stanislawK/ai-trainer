"""A module that creates databases waits for the server-wide lock (`tests/server_lock.py`, #924).

This test holds the lock itself and starts the module's own run, so it stays outside
`SERVER_WIDE_MODULES`."""

import os
import subprocess
import sys
import time

import psycopg

from tests import database, server_lock

MODULE = "tests/integration/test_admin_token_scopes.py"


def _is_waiting(conn: psycopg.Connection[tuple[object, ...]], application: str) -> bool:
    row = conn.execute(
        "SELECT count(*) FROM pg_locks l JOIN pg_stat_activity a ON a.pid = l.pid"
        " WHERE l.locktype = 'advisory' AND NOT l.granted AND l.objid = %s"
        " AND a.application_name = %s",
        [server_lock.SERVER_WIDE_LOCK_KEY, application],
    ).fetchone()
    return row != (0,)


def test_the_admin_token_scopes_module_waits_for_the_server_lock() -> None:
    application = f"lock-waiter-{os.getpid()}"
    run: subprocess.Popen[str] | None = None
    try:
        with server_lock.server_wide_lock(server_lock.server_wide_lock_dsn()) as conn:
            run = subprocess.Popen(
                [sys.executable, "-m", "pytest", MODULE, "-n", "0", "-p", "no:cacheprovider"],
                cwd=database.ROOT,
                env={**os.environ, "PGAPPNAME": application},
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            deadline = time.monotonic() + 120
            waited = False
            while not waited and run.poll() is None and time.monotonic() < deadline:
                waited = _is_waiting(conn, application)
                time.sleep(0.05)
        output, _ = run.communicate(timeout=600)
    finally:
        # Only the run this test started.
        if run is not None and run.poll() is None:
            run.kill()
            run.wait()

    assert waited, f"{MODULE} ran without waiting for the lock:\n{output}"
    assert run.returncode == 0, output
