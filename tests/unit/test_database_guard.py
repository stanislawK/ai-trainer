"""Where the suite's database is and what may be dropped there (`tests/database.py`, ADR-0013,
#878). No test here connects: the guard refuses before any connection."""

import os
from pathlib import Path

import psycopg
import pytest

from tests import database

APP = "postgresql+psycopg://u:p@localhost:5432/app"
SUITE = f"{APP}_test"


@pytest.fixture
def no_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_: object, **__: object) -> None:
        pytest.fail("connected")

    monkeypatch.setattr(psycopg, "connect", refuse)
    for name in ("PGHOSTADDR", "PGSERVICE"):
        monkeypatch.delenv(name, raising=False)


@pytest.mark.parametrize("force", [False, True])
@pytest.mark.parametrize(
    ("url", "environment", "reason"),
    [
        pytest.param(SUITE.replace("localhost", "db.example.com"), {}, "loopback", id="remote"),
        pytest.param(SUITE.replace("localhost:5432", ""), {}, "loopback", id="no-host"),
        pytest.param(APP, {}, "_test", id="wrong-name"),
        pytest.param(f"{SUITE}?host=db.example.com", {}, "query", id="url-query"),
        pytest.param(f"{SUITE}?dbname=app", {}, "query", id="database-in-query"),
        pytest.param(SUITE, {"PGHOSTADDR": "192.0.2.1"}, "PGHOSTADDR", id="pghostaddr"),
        pytest.param(SUITE, {"PGSERVICE": "elsewhere"}, "PGSERVICE", id="pgservice"),
        # Postgres cuts a name at 63 bytes, so this one would name the app's own database.
        pytest.param(
            f"postgresql+psycopg://u:p@localhost/{'a' * 63}_test", {}, "63", id="cut-name"
        ),
    ],
)
@pytest.mark.usefixtures("no_connection")
def test_refuses_before_connecting(
    monkeypatch: pytest.MonkeyPatch, url: str, environment: dict[str, str], reason: str, force: bool
) -> None:
    for name, value in environment.items():
        monkeypatch.setenv(name, value)

    with pytest.raises(database.SuiteDatabaseError, match=reason) as refused:
        database.ensure(url, force=force)

    assert "u:p" not in str(refused.value)


def _point(monkeypatch: pytest.MonkeyPatch, env_file: Path, **environment: str) -> tuple[str, str]:
    for name in (database.APP_DATABASE_URL, "DATABASE_URL"):
        # Set first, so teardown restores the run's own value after the code under test sets it.
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    for name, value in environment.items():
        monkeypatch.setenv(name, value)
    database.point_at_suite_database(env_file)
    return os.environ.get(database.APP_DATABASE_URL, ""), os.environ.get("DATABASE_URL", "")


def test_points_at_the_suite_database_beside_the_environments(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / ".env").write_text("DATABASE_URL=postgresql+psycopg://u:p@localhost/other\n")
    assert _point(monkeypatch, tmp_path / ".env", DATABASE_URL=APP) == (APP, SUITE)


def test_points_beside_the_env_files_database(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / ".env").write_text(f'OTHER=1\nDATABASE_URL="{APP}"\n')
    assert _point(monkeypatch, tmp_path / ".env") == (APP, SUITE)


def test_a_worker_or_nested_run_never_adds_the_suffix_twice(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    inherited = {database.APP_DATABASE_URL: APP, "DATABASE_URL": SUITE}
    assert _point(monkeypatch, tmp_path / ".env", **inherited) == (APP, SUITE)


def test_without_a_database_url_nothing_is_set(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert _point(monkeypatch, tmp_path / ".env") == ("", "")


@pytest.mark.usefixtures("no_connection")
@pytest.mark.parametrize(
    ("url", "reason"),
    [("", "DATABASE_URL is not set"), (APP, "does not end in _test")],
    ids=["unset", "wrong-name"],
)
def test_reset_says_why_it_did_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], url: str, reason: str
) -> None:
    monkeypatch.setenv("DATABASE_URL", url)

    assert database.main() == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert reason in captured.err


def test_reset_forces_a_rebuild_and_names_the_database(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    forced: list[tuple[str, bool]] = []

    def ensure(url: str, *, force: bool) -> bool:
        forced.append((url, force))
        return True

    monkeypatch.setattr(database, "ensure", ensure)
    monkeypatch.setenv("DATABASE_URL", SUITE)

    assert database.main() == 0

    assert forced == [(SUITE, True)]
    assert capsys.readouterr().out == "test database: rebuilt app_test\n"
