"""Which databases the seed command writes to (ADR-0013, #881): this checkout's own local one."""

from dataclasses import dataclass, replace
from pathlib import Path

import pytest

from scripts.seed import guard
from scripts.worktree import CommandError

_MAIN_DB = "postgresql+psycopg://ai_trainer:ai_trainer@localhost:5432/ai_trainer"
_TICKET_DB = f"{_MAIN_DB}_wt42"
_BRANCH = "infra/42-history"


@dataclass(frozen=True)
class _Checkout:
    """`folder` is under the test's directory, which holds the main checkout `ai-trainer`; no
    `branch` is a detached HEAD, and no `env_url` is an `.env` that agrees with `url`."""

    url: str = _TICKET_DB
    folder: str = "ai-trainer-42"
    branch: str | None = _BRANCH
    env_url: str | None = None
    origin: str = "http://localhost:8000"
    environment: str = "development"


_TICKET = _Checkout()
_MAIN = _Checkout(url=_MAIN_DB, folder="ai-trainer", branch="main")
_ANTIGRAVITY = replace(_TICKET, folder=".gemini/antigravity/worktrees/ai-trainer/seed_gym")


def _settings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, checkout: _Checkout
) -> guard.SeedSettings:
    here = tmp_path / checkout.folder
    here.mkdir(parents=True)
    (here / ".env").write_text(f"DATABASE_URL={checkout.env_url or checkout.url}\n")

    def git(args: list[str]) -> str:
        if args[-1] == "HEAD":
            if checkout.branch is None:
                raise CommandError(args, "")
            return f"{checkout.branch}\n"
        return {
            "--show-toplevel": f"{here}\n",
            "--git-common-dir": f"{tmp_path / 'ai-trainer' / '.git'}\n",
        }[args[-1]]

    monkeypatch.setattr(guard, "subprocess_run", git)
    for key in ("PGHOSTADDR", "PGSERVICE", "PGPORT"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("DATABASE_URL", checkout.url)
    monkeypatch.setenv("PUBLIC_BASE_URL", checkout.origin)
    monkeypatch.setenv("DEPLOYMENT_ENVIRONMENT", checkout.environment)
    return guard.SeedSettings()


def _at(url: str) -> _Checkout:
    """A ticket worktree whose `.env` names `url` too, so only the URL itself can be refused."""
    return replace(_TICKET, url=url)


@pytest.mark.parametrize(
    "checkout",
    [
        pytest.param(_at(_TICKET_DB.replace("localhost", "db.example.com")), id="remote-host"),
        pytest.param(
            _at(_TICKET_DB.replace(":ai_trainer@", ":other@")),
            id="wrong-password",
        ),
        pytest.param(_at(_TICKET_DB.replace("//ai_trainer:", "//other:")), id="wrong-user"),
        pytest.param(replace(_TICKET, environment="production"), id="another-environment"),
        pytest.param(replace(_MAIN, environment="staging"), id="main-another-environment"),
        pytest.param(_at(f"{_MAIN_DB}_wt43"), id="another-tickets-database"),
        pytest.param(_at(_MAIN_DB), id="main-database-from-a-worktree"),
        pytest.param(replace(_MAIN, url=_TICKET_DB), id="ticket-database-from-main"),
        pytest.param(replace(_ANTIGRAVITY, branch="infra/43-x"), id="antigravity-other-branch"),
        pytest.param(replace(_ANTIGRAVITY, branch="seed_gym"), id="branch-without-a-number"),
        pytest.param(replace(_TICKET, branch=None), id="detached-worktree"),
        pytest.param(
            replace(_TICKET, url=_MAIN_DB.removesuffix("/ai_trainer"), branch=None),
            id="detached-worktree-and-no-database-name",
        ),
        pytest.param(replace(_TICKET, env_url=f"{_MAIN_DB}_wt43"), id="env-mismatch"),
        pytest.param(replace(_MAIN, env_url=_TICKET_DB), id="main-env-mismatch"),
        pytest.param(_at(_TICKET_DB.replace("5432", "5433")), id="port"),
        pytest.param(_at(_TICKET_DB.replace("+psycopg", "+asyncpg")), id="driver"),
        pytest.param(_at(f"{_TICKET_DB}?host=db.example.com"), id="url-query"),
        pytest.param(replace(_MAIN, origin="https://app.example.com"), id="remote-origin"),
    ],
)
def test_seed_guard_refuses(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, checkout: _Checkout
) -> None:
    # Bound first: pytest would print the settings, secrets from `.env` included, on a failure.
    accepted = guard.local_checkout(_settings(monkeypatch, tmp_path, checkout))
    assert not accepted


@pytest.mark.parametrize("key", ["PGHOSTADDR", "PGSERVICE", "PGPORT"])
def test_seed_guard_refuses_a_libpq_override(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, key: str
) -> None:
    _settings(monkeypatch, tmp_path, _MAIN)
    monkeypatch.setenv(key, "external")
    accepted = guard.local_checkout(guard.SeedSettings())
    assert not accepted


@pytest.mark.parametrize(
    "checkout",
    [
        pytest.param(_TICKET, id="ticket-worktree"),
        pytest.param(_ANTIGRAVITY, id="antigravity-folder"),
        pytest.param(_MAIN, id="main-on-a-branch"),
        pytest.param(replace(_MAIN, branch=None), id="main-detached-as-in-ci"),
    ],
)
def test_seed_guard_accepts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, checkout: _Checkout
) -> None:
    accepted = guard.local_checkout(_settings(monkeypatch, tmp_path, checkout))
    assert accepted


@pytest.mark.parametrize("checkout", [_ANTIGRAVITY, _MAIN], ids=["antigravity", "main"])
def test_review_guard_refuses_what_only_the_seed_command_accepts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, checkout: _Checkout
) -> None:
    settings = _settings(monkeypatch, tmp_path, checkout)
    accepted = (guard.local_checkout(settings), guard._local_ticket(settings))
    assert accepted == (True, False)


@pytest.mark.parametrize(
    ("checkout", "expected_allow_main_false"),
    [
        pytest.param(_MAIN, False, id="main-on-a-branch"),
        pytest.param(replace(_MAIN, branch=None), False, id="main-detached"),
        pytest.param(_TICKET, True, id="ticket-worktree"),
        pytest.param(_ANTIGRAVITY, True, id="antigravity-folder"),
    ],
)
def test_seed_guard_refuses_shared_in_main_checkout(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    checkout: _Checkout,
    expected_allow_main_false: bool,
) -> None:
    settings = _settings(monkeypatch, tmp_path, checkout)
    assert guard.local_checkout(settings, allow_main=False) is expected_allow_main_false
    assert guard.local_checkout(settings, allow_main=True) is True
