"""`make worktree issue=<n>` / `make worktree-rm issue=<n>` (ADR-0035 parallel lanes, ticket #351):
one ticket gets its own checkout at `../ai-trainer-<n>` and its own database `ai_trainer_wt<n>`.

The script runs against a recording stand-in for git, gh, uv and code, and an in-memory set of
databases, so no checkout, network or Postgres is touched."""

import contextlib
import json
import os
import socket
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import psycopg
import pytest
import yaml

from scripts import worktree as wt

ROOT = Path(__file__).resolve().parents[2]
BASE_URL = "postgresql+psycopg://ai_trainer:ai_trainer@localhost:5432/ai_trainer"
WT_URL = "postgresql+psycopg://ai_trainer:ai_trainer@localhost:5432/ai_trainer_wt351"
TITLE = "infra: start a ticket in its own worktree and database"
BRANCH = "infra/351-start-ticket-in-its-own"
ENV_TEXT = f"OPENROUTER_API_KEY=sk-test\nDATABASE_URL={BASE_URL}\nLOG_LEVEL=INFO\n"


class FakeRun:
    """Records every command; `fail` maps a command prefix to the error output it fails with."""

    def __init__(
        self, *, labels: Sequence[str] = ("area:infra", "status:todo"), remote_branch: bool = False
    ) -> None:
        self.calls: list[tuple[list[str], Path | None, dict[str, str]]] = []
        self.issue = {"title": TITLE, "labels": [{"name": name} for name in labels]}
        self.remote_branch = remote_branch
        self.local_branches: set[str] = set()
        self.fail: dict[tuple[str, ...], str] = {}
        self.worktrees = ""
        self.make_dir = True
        self.prs: list[dict[str, Any]] = []
        self.app_container: str | None = None
        self.toplevel = ""
        self.tips: dict[str, str] = {}
        self.dirty: set[Path] = set()
        self.status: dict[Path | None, str] = {}
        self.current_branch: str | None = "worktree-auto"
        self.head_sha = "deadbeef"

    def __call__(
        self, args: Sequence[str], *, cwd: Path | None = None, env: Mapping[str, str] | None = None
    ) -> str:
        command = list(args)
        self.calls.append((command, cwd, dict(env or {})))
        if command[:3] == ["git", "worktree", "add"]:
            # Real git makes the branch first, so it is there even when the add then fails.
            self.local_branches.add(command[4])
        for prefix, error in self.fail.items():
            if tuple(command[: len(prefix)]) == prefix:
                raise wt.CommandError(command, error)
        if command[:3] == ["git", "switch", "-c"]:
            self.local_branches.add(command[3])
        if command[:3] == ["gh", "issue", "view"]:
            return json.dumps(self.issue)
        if command[:3] == ["gh", "pr", "list"]:
            return json.dumps(self.prs)
        if command[:3] == ["git", "status", "--porcelain"]:
            return " M src/app.py\n" if cwd in self.dirty else self.status.get(cwd, "")
        if command[:2] == ["git", "symbolic-ref"]:
            if self.current_branch is None:
                raise wt.CommandError(command, "")
            return self.current_branch + "\n"
        if command == ["git", "rev-parse", "HEAD"]:
            return self.head_sha + "\n"
        if command[:2] == ["git", "rev-parse"] and command[2].startswith("refs/heads/"):
            return self.tips.get(command[2].removeprefix("refs/heads/"), "") + "\n"
        if command[:2] == ["docker", "inspect"]:
            if self.app_container is None:
                raise wt.CommandError(command, "Error: No such object: ai-trainer-app-1")
            return self.app_container
        if command[:3] == ["git", "rev-parse", "--show-toplevel"]:
            return self.toplevel
        if command[:2] == ["git", "ls-remote"]:
            return f"abc123\trefs/heads/{command[-1]}\n" if self.remote_branch else ""
        local = command[-1].removeprefix("refs/heads/") in self.local_branches
        if command[:3] == ["git", "rev-parse", "--verify"] and not local:
            raise wt.CommandError(command, "")
        if command[:3] == ["git", "worktree", "list"]:
            return self.worktrees
        if command[:3] == ["git", "worktree", "add"] and self.make_dir:
            Path(command[-2]).mkdir(parents=True)
        return ""

    def commands(self) -> list[list[str]]:
        return [command for command, _, _ in self.calls]


class FakeDatabases:
    def __init__(self, existing: Sequence[str] = (), *, up: bool = True) -> None:
        self.names = set(existing)
        self.up = up
        self.log: list[str] = []

    def _check(self) -> None:
        if not self.up:
            raise wt.DatabaseUnavailableError("connection refused on localhost:5432")

    def exists(self, name: str) -> bool:
        self._check()
        return name in self.names

    def create(self, name: str) -> None:
        self._check()
        self.names.add(name)
        self.log.append(f"create {name}")

    def drop(self, name: str) -> None:
        self._check()
        self.names.discard(name)
        self.log.append(f"drop {name}")


@pytest.fixture(autouse=True)
def _no_libpq_redirect(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("PGHOSTADDR", "PGSERVICE"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    checkout = tmp_path / "ai-trainer"
    checkout.mkdir()
    (checkout / ".env").write_text(ENV_TEXT)
    return checkout


def _create(root: Path, run: FakeRun, databases: FakeDatabases) -> int:
    return wt.create(351, root=root, run=run, databases=databases, base_url=BASE_URL)


def _mutating(run: FakeRun) -> list[list[str]]:
    reads = (
        ["git", "rev-parse"],
        ["git", "symbolic-ref"],
        ["git", "status", "--porcelain"],
        ["git", "ls-remote"],
        ["git", "worktree", "list"],
        ["gh", "issue"],
    )
    return [c for c in run.commands() if not any(c[: len(r)] == r for r in reads)]


# --- AC1: the branch follows apply-ticket's naming rule and the database is at head ---------


@pytest.mark.parametrize(
    ("number", "title", "branch"),
    [
        (351, TITLE, BRANCH),
        (3, "infra: start the stack with Docker Compose",
         "infra/3-start-stack-with-docker-compose"),
        (350, "infra: block agent commits and pushes to main locally",
         "infra/350-block-agent-commits-and-pushes"),
        (310, "infra: pin one uv version across Docker, CI and uv_build",
         "infra/310-pin-one-uv-version-across"),
        (333, "backend: split draft_cards into smaller steps",
         "backend/333-split-draft-cards-into-smaller-steps"),
        (309, "backend: test Google sign-in through the real Authlib client",
         "backend/309-test-google-sign-in-through-real"),
        (293, "infra: set the app's production telemetry settings at deploy",
         "infra/293-set-apps-production-telemetry-settings"),
    ],
)  # fmt: skip
def test_branch_name_follows_apply_ticket_rule(number: int, title: str, branch: str) -> None:
    area = branch.split("/")[0]
    assert wt.branch_name(number, title, [f"area:{area}", "status:todo"]) == branch


def test_branch_name_needs_an_area_label() -> None:
    with pytest.raises(wt.WorktreeError, match="no area: label"):
        wt.branch_name(351, TITLE, ["status:todo"])


def test_create_runs_steps_in_order(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run, databases = FakeRun(), FakeDatabases(["ai_trainer"])
    path = root.parent / "ai-trainer-351"

    assert _create(root, run, databases) == 0

    assert _mutating(run) == [
        ["git", "fetch", "origin", "main"],
        ["git", "worktree", "add", "-b", BRANCH, str(path), "origin/main"],
        ["uv", "sync"],
        ["uv", "run", "alembic", "upgrade", "head"],
    ]
    assert databases.log == ["create ai_trainer_wt351"]
    migrate = next(call for call in run.calls if call[0][:3] == ["uv", "run", "alembic"])
    assert migrate[1] == path
    assert migrate[2] == {"DATABASE_URL": WT_URL}
    assert next(call for call in run.calls if call[0] == ["uv", "sync"])[1] == path
    out = capsys.readouterr().out
    assert BRANCH in out
    assert "ai_trainer_wt351" in out


def test_issue_is_read_with_gh(root: Path) -> None:
    run = FakeRun()
    _create(root, run, FakeDatabases())
    assert ["gh", "issue", "view", "351", "--json", "title,labels"] in run.commands()


# --- AC2: tests in the worktree use only its own database -----------------------------------


def test_worktree_env_changes_only_the_database(root: Path) -> None:
    _create(root, FakeRun(), FakeDatabases())

    written = (root.parent / "ai-trainer-351" / ".env").read_text()
    assert written == ENV_TEXT.replace(BASE_URL, WT_URL)


def test_worktree_env_adds_database_url_when_missing() -> None:
    assert wt.worktree_env("LOG_LEVEL=INFO", WT_URL) == f"LOG_LEVEL=INFO\nDATABASE_URL={WT_URL}\n"


def test_worktree_database_url_keeps_credentials_and_host() -> None:
    assert wt.worktree_database_url(BASE_URL, 351) == WT_URL


# --- AC3 + AC4: compose and the Makefile serve the checkout's own database -------------------


@pytest.fixture(scope="module")
def compose() -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load((ROOT / "compose.yaml").read_text())
    return loaded


def test_compose_pins_project_name(compose: dict[str, Any]) -> None:
    """`ai-trainer` is the name Compose derived from the main checkout's folder, so the pinned
    name keeps the existing `ai-trainer_postgres_data` volume; without it a worktree folder
    (`ai-trainer-351`) would start a second stack fighting for :8000 and :5432."""
    assert compose["name"] == "ai-trainer"
    assert "postgres_data" in compose["volumes"]
    assert compose["services"]["db"]["volumes"] == ["postgres_data:/var/lib/postgresql"]


@pytest.mark.parametrize(
    ("file", "service"), [("compose.yaml", "app"), ("compose.dev.yaml", "migrate")]
)
def test_app_and_migrate_take_db_from_app_db_name(file: str, service: str) -> None:
    services = yaml.safe_load((ROOT / file).read_text())["services"]
    assert services[service]["environment"]["DATABASE_URL"] == (
        "postgresql+psycopg://ai_trainer:ai_trainer@db:5432/${APP_DB_NAME:-ai_trainer}"
    )


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        (f"DATABASE_URL={WT_URL}\n", "ai_trainer_wt351"),
        (f"LOG_LEVEL=INFO\nDATABASE_URL={BASE_URL}\n", "ai_trainer"),
        ("LOG_LEVEL=INFO\n", ""),
        (None, ""),
        (f'DATABASE_URL="{WT_URL}"\n', "ai_trainer_wt351"),
        (f"DATABASE_URL={WT_URL}\nDATABASE_URL={BASE_URL}\n", "ai_trainer"),
    ],
)
def test_makefile_exports_app_db_name_from_env(
    tmp_path: Path, env: str | None, expected: str
) -> None:
    if env is not None:
        (tmp_path / ".env").write_text(env)
    probe = f'include {ROOT}/Makefile\nprobe:\n\t@echo "[$$APP_DB_NAME]"\n'
    (tmp_path / "probe.mk").write_text(probe)

    out = subprocess.run(
        ["make", "-s", "-f", "probe.mk", "probe"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    ).stdout

    assert out.strip() == f"[{expected}]"


# --- AC6 (edge): refuse before creating anything ---------------------------------------------


def test_create_refuses_when_postgres_down(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run, databases = FakeRun(), FakeDatabases(up=False)

    assert _create(root, run, databases) == 1

    assert _mutating(run) == []
    assert not (root.parent / "ai-trainer-351").exists()
    assert "connection refused" in capsys.readouterr().err


def test_create_refuses_when_worktree_exists(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (root.parent / "ai-trainer-351").mkdir()
    run, databases = FakeRun(), FakeDatabases()

    assert _create(root, run, databases) == 1

    assert _mutating(run) == []
    assert databases.log == []
    assert "already exists" in capsys.readouterr().err


def test_create_refuses_when_git_still_lists_the_worktree(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A folder deleted by hand stays registered; `git worktree add` would fail after making
    the branch."""
    run, databases = FakeRun(), FakeDatabases()
    run.worktrees = f"worktree {root}\nHEAD abc\n\nworktree {root.parent / 'ai-trainer-351'}\n"

    assert _create(root, run, databases) == 1

    assert _mutating(run) == []
    assert "git worktree prune" in capsys.readouterr().err


def test_create_refuses_when_path_is_a_dangling_symlink(root: Path) -> None:
    (root.parent / "ai-trainer-351").symlink_to(root.parent / "gone")
    run = FakeRun()

    assert _create(root, run, FakeDatabases()) == 1

    assert _mutating(run) == []


def test_create_refuses_when_branch_exists_locally(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run, databases = FakeRun(), FakeDatabases()
    run.local_branches.add(BRANCH)

    assert _create(root, run, databases) == 1

    assert _mutating(run) == []
    assert databases.log == []
    assert f"branch {BRANCH} already exists" in capsys.readouterr().err


def test_create_refuses_when_branch_exists_on_origin(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run, databases = FakeRun(remote_branch=True), FakeDatabases()

    assert _create(root, run, databases) == 1

    assert _mutating(run) == []
    assert "on origin" in capsys.readouterr().err


def test_create_refuses_when_database_exists(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run, databases = FakeRun(), FakeDatabases(["ai_trainer_wt351"])

    assert _create(root, run, databases) == 1

    assert _mutating(run) == []
    assert databases.log == []
    assert "database ai_trainer_wt351 already exists" in capsys.readouterr().err


def test_create_refuses_without_area_label(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run = FakeRun(labels=["status:todo"])

    assert _create(root, run, FakeDatabases()) == 1

    assert _mutating(run) == []
    assert "no area: label" in capsys.readouterr().err


def test_create_refuses_when_issue_cannot_be_read(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run = FakeRun()
    run.fail[("gh", "issue", "view")] = "Could not resolve to an issue"

    assert _create(root, run, FakeDatabases()) == 1

    assert _mutating(run) == []
    assert "Could not resolve to an issue" in capsys.readouterr().err


def test_create_refuses_without_env(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (root / ".env").unlink()
    run = FakeRun()

    assert _create(root, run, FakeDatabases()) == 1

    assert run.calls == []
    assert ".env" in capsys.readouterr().err


def test_create_rolls_back_on_late_failure(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run, databases = FakeRun(), FakeDatabases()
    run.fail[("uv", "run", "alembic")] = "alembic: revision not found"
    path = root.parent / "ai-trainer-351"

    assert _create(root, run, databases) == 1

    assert databases.log == ["create ai_trainer_wt351", "drop ai_trainer_wt351"]
    commands = run.commands()
    removed = commands.index(["git", "worktree", "remove", "--force", str(path)])
    assert commands.index(["git", "branch", "-D", BRANCH]) > removed
    assert "revision not found" in capsys.readouterr().err


def test_create_deletes_the_branch_a_failed_worktree_add_made(root: Path) -> None:
    run, databases = FakeRun(), FakeDatabases()
    run.fail[("git", "worktree", "add")] = "fatal: invalid reference"

    assert _create(root, run, databases) == 1

    assert databases.log == []
    assert ["git", "branch", "-D", BRANCH] in run.commands()
    assert not any(c[:3] == ["git", "worktree", "remove"] for c in run.commands())


def test_create_rolls_back_when_branch_was_never_made(root: Path) -> None:
    run = FakeRun()
    run.fail[("git", "fetch")] = "fatal: unable to access origin"

    assert _create(root, run, FakeDatabases()) == 1

    assert ["git", "branch", "-D", BRANCH] not in run.commands()


def test_create_rolls_back_on_a_file_error(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run, databases = FakeRun(), FakeDatabases()
    run.make_dir = False

    assert _create(root, run, databases) == 1

    assert databases.log == []
    assert ["git", "branch", "-D", BRANCH] in run.commands()
    assert "No such file" in capsys.readouterr().err


def test_create_reports_an_undo_step_that_fails(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run, databases = FakeRun(), FakeDatabases()
    run.fail[("uv", "sync")] = "network down"
    run.fail[("git", "worktree", "remove")] = "fatal: locked"

    assert _create(root, run, databases) == 1

    assert databases.log == ["create ai_trainer_wt351", "drop ai_trainer_wt351"]
    assert "could not undo" in capsys.readouterr().err


def test_create_prints_the_worktree_path(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """#366: the Claude tab enters the printed path with EnterWorktree; no VS Code window opens."""
    run = FakeRun()

    assert _create(root, run, FakeDatabases()) == 0

    assert not any(command[0] == "code" for command in run.commands())
    assert str(root.parent / "ai-trainer-351") in capsys.readouterr().out


# --- make worktree-prune (#366) ---------------------------------------------------------------


def _worktree_block(path: Path, branch: str) -> str:
    return f"worktree {path}\nHEAD abc123\nbranch refs/heads/{branch}\n\n"


def _prune(root: Path, run: FakeRun, databases: FakeDatabases) -> int:
    return wt.prune(root=root, run=run, databases=databases, base_url=BASE_URL)


TIP = "f00dcafe"


def _merged_pr(number: int = 355, *, head: str = TIP) -> dict[str, Any]:
    return {"number": number, "state": "MERGED", "headRefName": BRANCH, "headRefOid": head}


def _merged_worktree(root: Path, run: FakeRun) -> Path:
    path = root.parent / "ai-trainer-351"
    run.worktrees = _worktree_block(root, "main") + _worktree_block(path, BRANCH)
    run.prs = [_merged_pr()]
    run.tips[BRANCH] = TIP
    return path


def test_prune_removes_a_merged_worktree_its_databases_and_branch(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run = FakeRun()
    databases = FakeDatabases(
        ["ai_trainer", "ai_trainer_test", "ai_trainer_wt351", "ai_trainer_wt351_test"]
    )
    path = _merged_worktree(root, run)

    assert _prune(root, run, databases) == 0

    commands = run.commands()
    list_prs = ["gh", "pr", "list", "--state", "all", "--limit", "5000", "--json"]
    assert [c[:8] for c in commands if c[:3] == ["gh", "pr", "list"]] == [list_prs]
    removed = commands.index(["git", "worktree", "remove", str(path)])
    assert commands.index(["git", "branch", "-D", BRANCH]) > removed
    assert databases.names == {"ai_trainer", "ai_trainer_test"}
    out = capsys.readouterr().out
    assert "#351" in out
    assert "ai_trainer_wt351_test" in out


def test_prune_still_deletes_the_branch_when_the_test_database_cannot_be_dropped(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    class RefusesTestDatabase(FakeDatabases):
        def drop(self, name: str) -> None:
            if name.endswith("_test"):
                raise wt.DatabaseUnavailableError("the server closed the connection")
            super().drop(name)

    run, databases = FakeRun(), RefusesTestDatabase(["ai_trainer_wt351", "ai_trainer_wt351_test"])
    _merged_worktree(root, run)

    assert _prune(root, run, databases) == 0

    assert ["git", "branch", "-D", BRANCH] in run.commands()
    assert databases.names == {"ai_trainer_wt351_test"}
    captured = capsys.readouterr()
    assert "kept ai_trainer_wt351_test: the server closed the connection" in captured.err
    assert "ai_trainer_wt351_test" not in captured.out


def test_prune_keeps_an_open_pr(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run, databases = FakeRun(), FakeDatabases(["ai_trainer_wt351"])
    run.worktrees = _worktree_block(root.parent / "ai-trainer-351", BRANCH)
    run.prs = [{"number": 355, "state": "OPEN", "headRefName": BRANCH, "headRefOid": TIP}]

    assert _prune(root, run, databases) == 0

    assert not any(c[:3] == ["git", "worktree", "remove"] for c in run.commands())
    assert databases.names == {"ai_trainer_wt351"}
    assert "PR #355 is OPEN, kept" in capsys.readouterr().out


def test_prune_keeps_a_worktree_without_a_pr(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run, databases = FakeRun(), FakeDatabases(["ai_trainer_wt351"])
    run.worktrees = _worktree_block(root.parent / "ai-trainer-351", BRANCH)

    assert _prune(root, run, databases) == 0

    assert databases.names == {"ai_trainer_wt351"}
    assert "no PR, kept" in capsys.readouterr().out


def test_prune_skips_a_dirty_merged_worktree(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run, databases = FakeRun(), FakeDatabases(["ai_trainer_wt351"])
    run.dirty.add(_merged_worktree(root, run))

    assert _prune(root, run, databases) == 0

    assert databases.names == {"ai_trainer_wt351"}
    assert not any(c[:3] == ["git", "worktree", "remove"] for c in run.commands())
    assert "uncommitted changes, kept" in capsys.readouterr().out


def test_prune_keeps_commits_made_after_the_merge(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run, databases = FakeRun(), FakeDatabases(["ai_trainer_wt351"])
    _merged_worktree(root, run)
    run.tips[BRANCH] = "beefbeef"

    assert _prune(root, run, databases) == 0

    assert ["git", "branch", "-D", BRANCH] not in run.commands()
    assert databases.names == {"ai_trainer_wt351"}
    assert "has commits after it, kept" in capsys.readouterr().out


def test_prune_keeps_the_worktree_make_start_serves(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run, databases = FakeRun(), FakeDatabases(["ai_trainer_wt351"])
    path = _merged_worktree(root, run)
    run.app_container = f"true {path}\n"

    assert _prune(root, run, databases) == 0

    assert databases.names == {"ai_trainer_wt351"}
    assert "`make stop` first" in capsys.readouterr().out


def test_prune_ignores_worktrees_not_named_like_tickets(root: Path) -> None:
    run = FakeRun()
    run.worktrees = (
        _worktree_block(root, "main")
        + _worktree_block(root / ".claude" / "worktrees" / "spike", "worktree-spike")
        + _worktree_block(root.parent / "ai-trainer-obs", "docs/grafana")
        + f"worktree {root.parent / 'ai-trainer-352'}\nHEAD abc123\ndetached\n\n"
    )
    run.prs = [{"number": 1, "state": "MERGED", "headRefName": "docs/grafana", "headRefOid": "x"}]

    assert _prune(root, run, FakeDatabases()) == 0

    assert _mutating(run) == [
        ["gh", "pr", "list", "--state", "all", "--limit", "5000", "--json", wt._PR_FIELDS],
        ["docker", "inspect", "ai-trainer-app-1", "--format",
         f"{{{{.State.Running}}}} {wt._WORKING_DIR}"],
    ]  # fmt: skip


def test_prune_reports_postgres_down_before_touching_git(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run = FakeRun()
    _merged_worktree(root, run)

    assert _prune(root, run, FakeDatabases(up=False)) == 1

    assert not any(c[:3] == ["git", "worktree", "remove"] for c in run.commands())
    assert ["git", "branch", "-D", BRANCH] not in run.commands()
    assert "connection refused" in capsys.readouterr().err


def test_prune_reports_a_gh_failure_and_removes_nothing(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run, databases = FakeRun(), FakeDatabases(["ai_trainer_wt351"])
    _merged_worktree(root, run)
    run.fail[("gh", "pr", "list")] = "HTTP 404: Not Found"

    assert _prune(root, run, databases) == 1

    assert databases.names == {"ai_trainer_wt351"}
    assert not any(c[:3] == ["git", "worktree", "remove"] for c in run.commands())
    assert "can't list PRs" in capsys.readouterr().err


# --- checkouts found by their ticket branch, e.g. Antigravity's (#880) ------------------------


def _antigravity(root: Path, name: str = "quiet-river") -> Path:
    return root.parent / ".gemini" / "antigravity" / "worktrees" / name


def _merged_antigravity(root: Path, run: FakeRun) -> Path:
    path = _antigravity(root)
    run.worktrees = _worktree_block(root, "main") + _worktree_block(path, BRANCH)
    run.prs = [_merged_pr()]
    run.tips[BRANCH] = TIP
    return path


def _removals(run: FakeRun) -> list[list[str]]:
    return [
        c for c in run.commands()
        if c[:3] == ["git", "worktree", "remove"] or c[:3] == ["git", "branch", "-D"]
    ]  # fmt: skip


def test_prune_removes_a_merged_antigravity_worktree_its_branch_and_databases(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run = FakeRun()
    databases = FakeDatabases(["ai_trainer", "ai_trainer_wt351", "ai_trainer_wt351_test"])
    path = _merged_antigravity(root, run)

    assert _prune(root, run, databases) == 0

    assert _removals(run) == [
        ["git", "worktree", "remove", str(path)],
        ["git", "branch", "-D", BRANCH],
    ]
    assert databases.names == {"ai_trainer"}
    assert f"removed {path}" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("case", "reason"),
    [
        ("dirty", "uncommitted changes"),
        ("open-pr", "PR #355 is OPEN"),
        ("later-commits", "has commits after it"),
        ("served", "`make stop` first"),
    ],
)
def test_prune_keeps_an_antigravity_worktree_and_says_why(
    root: Path, capsys: pytest.CaptureFixture[str], case: str, reason: str
) -> None:
    run, databases = FakeRun(), FakeDatabases(["ai_trainer_wt351"])
    path = _merged_antigravity(root, run)
    if case == "dirty":
        run.dirty.add(path)
    elif case == "open-pr":
        run.prs = [_merged_pr() | {"state": "OPEN"}]
    elif case == "later-commits":
        run.tips[BRANCH] = "beefbeef"
    else:
        run.app_container = f"true {path}\n"

    assert _prune(root, run, databases) == 0

    assert _removals(run) == []
    assert databases.names == {"ai_trainer_wt351"}
    out = capsys.readouterr().out
    assert "#351" in out
    assert reason in out


@pytest.mark.parametrize("folder", ["antigravity", "sibling", "nested"])
def test_prune_never_touches_a_branch_without_a_ticket_number(
    root: Path, capsys: pytest.CaptureFixture[str], folder: str
) -> None:
    path = {
        "antigravity": _antigravity(root),
        "sibling": root.parent / "ai-trainer-351",
        "nested": root / ".worktrees" / "ai-trainer-351",
    }[folder]
    run, databases = FakeRun(), FakeDatabases(["ai_trainer_wt351"])
    run.worktrees = _worktree_block(root, "main") + _worktree_block(path, "docs/grafana")
    run.prs = [_merged_pr() | {"headRefName": "docs/grafana"}]
    run.tips["docs/grafana"] = TIP

    assert _prune(root, run, databases) == 0

    assert _removals(run) == []
    assert databases.names == {"ai_trainer_wt351"}
    # A folder `make worktree` made is explained; any other such worktree gets no line.
    why = "worktree: #351: its branch docs/grafana has no ticket number, kept\n"
    assert capsys.readouterr().out == ("" if folder == "antigravity" else why)


def test_prune_never_takes_the_main_checkout_on_a_ticket_branch(root: Path) -> None:
    run, databases = FakeRun(), FakeDatabases(["ai_trainer_wt351"])
    run.worktrees = _worktree_block(root, BRANCH)
    run.prs = [_merged_pr()]
    run.tips[BRANCH] = TIP

    assert _prune(root, run, databases) == 0

    assert _removals(run) == []
    assert databases.names == {"ai_trainer_wt351"}


@pytest.mark.parametrize("other_branch", [BRANCH.replace("own", "second"), "docs/grafana"])
def test_prune_keeps_databases_another_worktree_of_the_ticket_holds(
    root: Path, capsys: pytest.CaptureFixture[str], other_branch: str
) -> None:
    run = FakeRun()
    databases = FakeDatabases(["ai_trainer_wt351", "ai_trainer_wt351_test"])
    path = _merged_antigravity(root, run)
    holder = (
        _antigravity(root, "other")
        if other_branch != "docs/grafana"
        else root.parent / "ai-trainer-351"
    )
    run.worktrees += _worktree_block(holder, other_branch)

    assert _prune(root, run, databases) == 0

    assert _removals(run) == [
        ["git", "worktree", "remove", str(path)],
        ["git", "branch", "-D", BRANCH],
    ]
    assert databases.log == []
    out = capsys.readouterr().out
    assert f"kept ai_trainer_wt351 and its test database: {holder} holds them" in out


def test_prune_drops_the_databases_with_the_last_worktree_of_the_ticket(root: Path) -> None:
    second = BRANCH.replace("own", "second")
    run = FakeRun()
    databases = FakeDatabases(["ai_trainer_wt351", "ai_trainer_wt351_test"])
    _merged_antigravity(root, run)
    run.worktrees += _worktree_block(_antigravity(root, "other"), second)
    run.prs.append(_merged_pr(356) | {"headRefName": second})
    run.tips[second] = TIP

    assert _prune(root, run, databases) == 0

    assert len(_removals(run)) == 4
    assert databases.log == ["drop ai_trainer_wt351", "drop ai_trainer_wt351_test"]


@pytest.mark.parametrize(
    ("case", "status", "message"),
    [("prunable", 0, "its folder is gone"), ("git-fails", 1, "bad object")],
)
def test_prune_keeps_a_stale_entry_and_carries_on(
    root: Path, capsys: pytest.CaptureFixture[str], case: str, status: int, message: str
) -> None:
    stale = "infra/352-gone"
    run = FakeRun()
    databases = FakeDatabases(["ai_trainer_wt351", "ai_trainer_wt352"])
    _merged_antigravity(root, run)
    block = _worktree_block(_antigravity(root, "gone"), stale)
    if case == "prunable":
        block = block.rstrip("\n") + "\nprunable gitdir file points to non-existent location\n\n"
    else:
        run.fail[("git", "rev-parse", f"refs/heads/{stale}")] = "fatal: bad object"
    run.worktrees = block + run.worktrees
    run.prs.append(_merged_pr(356) | {"headRefName": stale})

    assert _prune(root, run, databases) == status

    assert ["git", "branch", "-D", BRANCH] in run.commands()
    assert ["git", "branch", "-D", stale] not in run.commands()
    assert databases.names == {"ai_trainer_wt352"}
    captured = capsys.readouterr()
    assert "#352" in captured.out + captured.err
    assert message in captured.out + captured.err


# --- make stack-owner (#366) ------------------------------------------------------------------


def test_stack_owner_reports_another_checkout(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run = FakeRun()
    run.toplevel = f"{root}\n"
    run.app_container = f"true {root.parent / 'ai-trainer-351'}\n"

    assert wt.stack_owner(run=run) == 3

    assert capsys.readouterr().out.strip() == f"other {root.parent / 'ai-trainer-351'}"


def test_stack_owner_reports_self(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run = FakeRun()
    run.toplevel = f"{root}\n"
    run.app_container = f"true {root}\n"

    assert wt.stack_owner(run=run) == 0

    assert capsys.readouterr().out.strip() == "self"


@pytest.mark.parametrize("label", ["", "<no value>"], ids=["empty", "no-value"])
def test_stack_owner_reports_unknown_without_a_compose_label(
    root: Path, capsys: pytest.CaptureFixture[str], label: str
) -> None:
    run = FakeRun()
    run.toplevel = f"{root}\n"
    run.app_container = f"true {label}\n"

    assert wt.stack_owner(run=run) == 3

    assert capsys.readouterr().out.strip() == "other unknown"


@pytest.mark.parametrize("container", [None, "false /somewhere/else\n"], ids=["absent", "stopped"])
def test_stack_owner_reports_none_when_no_container(
    root: Path, capsys: pytest.CaptureFixture[str], container: str | None
) -> None:
    run = FakeRun()
    run.toplevel = f"{root}\n"
    run.app_container = container

    assert wt.stack_owner(run=run) == 0

    assert capsys.readouterr().out.strip() == "none"


# --- make worktree-rm ------------------------------------------------------------------------


def test_remove_drops_both_databases_after_removing_worktree(root: Path) -> None:
    path = root.parent / "ai-trainer-351"
    run = FakeRun()
    databases = FakeDatabases(["ai_trainer", "ai_trainer_wt351", "ai_trainer_wt351_test"])

    assert wt.remove(351, root=root, run=run, databases=databases, base_url=BASE_URL) == 0

    assert run.commands()[-1] == ["git", "worktree", "remove", str(path)]
    assert databases.names == {"ai_trainer"}
    assert databases.log == ["drop ai_trainer_wt351", "drop ai_trainer_wt351_test"]


@pytest.mark.parametrize(
    ("url", "hostaddr"),
    [
        (BASE_URL.replace("localhost", "db.example.com"), None),
        (f"{BASE_URL}?host=db.example.com", None),
        (BASE_URL, "192.0.2.1"),
    ],
    ids=["host", "url-query", "pghostaddr"],
)
def test_remove_never_drops_a_test_database_on_a_remote_host(
    root: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    url: str,
    hostaddr: str | None,
) -> None:
    if hostaddr:
        monkeypatch.setenv("PGHOSTADDR", hostaddr)
    run, databases = FakeRun(), FakeDatabases(["ai_trainer_wt351", "ai_trainer_wt351_test"])

    assert wt.remove(351, root=root, run=run, databases=databases, base_url=url) == 0

    assert databases.names == {"ai_trainer_wt351_test"}
    captured = capsys.readouterr()
    assert "kept ai_trainer_wt351_test" in captured.err
    assert "ai_trainer_wt351_test" not in captured.out


def test_remove_keeps_database_when_worktree_is_dirty(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run, databases = FakeRun(), FakeDatabases(["ai_trainer_wt351"])
    run.fail[("git", "worktree", "remove")] = "fatal: contains modified or untracked files"

    assert wt.remove(351, root=root, run=run, databases=databases, base_url=BASE_URL) == 1

    assert databases.names == {"ai_trainer_wt351"}
    assert "modified or untracked" in capsys.readouterr().err


def test_remove_reports_postgres_down(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run = FakeRun()

    assert (
        wt.remove(351, root=root, run=run, databases=FakeDatabases(up=False), base_url=BASE_URL)
        == 1
    )

    assert "connection refused" in capsys.readouterr().err


def test_prune_drops_databases_when_only_a_stale_entry_shares_the_ticket(root: Path) -> None:
    run, databases = FakeRun(), FakeDatabases(["ai_trainer_wt351", "ai_trainer_wt351_test"])
    _merged_antigravity(root, run)
    stale = _worktree_block(_antigravity(root, "gone"), "docs/351-follow-up").rstrip("\n")
    run.worktrees += stale + "\nprunable gitdir file points to non-existent location\n\n"

    assert _prune(root, run, databases) == 0

    assert databases.names == set()


def test_remove_ignores_a_stale_entry_beside_the_live_worktree(root: Path) -> None:
    run, databases = FakeRun(), FakeDatabases(["ai_trainer_wt351"])
    sibling = _merged_worktree(root, run)
    stale = _worktree_block(_antigravity(root, "gone"), "docs/351-follow-up").rstrip("\n")
    run.worktrees += stale + "\nprunable gitdir file points to non-existent location\n\n"

    assert wt.remove(351, root=root, run=run, databases=databases, base_url=BASE_URL) == 0

    assert _removals(run) == [["git", "worktree", "remove", str(sibling)]]


def test_prune_never_reads_a_dated_docs_branch_as_a_ticket(root: Path) -> None:
    run, dated = FakeRun(), "docs/2026-12-23-seed-plan"
    path = _antigravity(root)
    run.worktrees = _worktree_block(root, "main") + _worktree_block(path, dated)
    run.prs = [_merged_pr() | {"headRefName": dated}]
    run.tips[dated] = TIP

    assert _prune(root, run, FakeDatabases()) == 0

    assert _removals(run) == []


def test_prune_says_it_keeps_a_folder_on_a_branch_without_a_number(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run = FakeRun()
    run.worktrees = _worktree_block(root.parent / "ai-trainer-351", "docs/follow-up")

    assert _prune(root, run, FakeDatabases()) == 0

    assert "#351: its branch docs/follow-up has no ticket number, kept" in capsys.readouterr().out


def test_prune_keeps_a_locked_worktree_whose_folder_is_gone(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run = FakeRun()
    path = _merged_antigravity(root, run)
    run.worktrees = _worktree_block(path, BRANCH).rstrip("\n") + "\nlocked\n\n"

    assert _prune(root, run, FakeDatabases()) == 0

    assert "its folder is gone" in capsys.readouterr().out
    assert not any(c[:3] == ["git", "status", "--porcelain"] for c in run.commands())


def test_remove_finds_an_antigravity_worktree_by_its_branch(root: Path) -> None:
    run = FakeRun()
    databases = FakeDatabases(["ai_trainer", "ai_trainer_wt351", "ai_trainer_wt351_test"])
    path = _merged_antigravity(root, run)

    assert wt.remove(351, root=root, run=run, databases=databases, base_url=BASE_URL) == 0

    assert _removals(run) == [["git", "worktree", "remove", str(path)]]
    assert databases.names == {"ai_trainer"}


def test_remove_is_not_stopped_by_another_tickets_conflict(root: Path) -> None:
    run, databases = FakeRun(), FakeDatabases(["ai_trainer_wt351"])
    sibling = _merged_worktree(root, run)
    for parent in (root.parent, root / ".worktrees"):
        run.worktrees += _worktree_block(parent / "ai-trainer-352", "infra/352-twice")

    assert wt.remove(351, root=root, run=run, databases=databases, base_url=BASE_URL) == 0

    assert _removals(run) == [["git", "worktree", "remove", str(sibling)]]


def test_remove_refuses_two_worktrees_of_one_ticket(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run, databases = FakeRun(), FakeDatabases(["ai_trainer_wt351"])
    _merged_antigravity(root, run)
    run.worktrees += _worktree_block(root.parent / "ai-trainer-351", BRANCH)

    assert wt.remove(351, root=root, run=run, databases=databases, base_url=BASE_URL) == 1

    assert _removals(run) == []
    assert databases.log == []
    assert "conflicting worktrees for #351" in capsys.readouterr().err


# --- the real command runner, the main checkout and the CLI ----------------------------------


def test_subprocess_run_returns_stdout_and_raises_with_stderr(tmp_path: Path) -> None:
    assert wt.subprocess_run(["sh", "-c", "echo $DATABASE_URL"], env={"DATABASE_URL": "x"}) == "x\n"
    assert wt.subprocess_run(["pwd"], cwd=tmp_path).strip() == str(tmp_path.resolve())
    with pytest.raises(wt.CommandError, match="boom"):
        wt.subprocess_run(["sh", "-c", "echo boom >&2; exit 3"])
    with pytest.raises(wt.CommandError, match="not found"):
        wt.subprocess_run(["no-such-command-351"])


def test_subprocess_run_drops_the_callers_virtualenv(monkeypatch: pytest.MonkeyPatch) -> None:
    """`uv sync` in the worktree must build its own `.venv`, not the main checkout's."""
    monkeypatch.setenv("VIRTUAL_ENV", "/main/.venv")
    assert wt.subprocess_run(["sh", "-c", "echo [${VIRTUAL_ENV:-}]"]).strip() == "[]"


def test_main_checkout_is_found_from_a_worktree(tmp_path: Path) -> None:
    def run(args: Sequence[str], **_: Any) -> str:
        assert list(args) == ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"]
        return f"{tmp_path}/ai-trainer/.git\n"

    assert wt.main_checkout(run) == tmp_path / "ai-trainer"


@pytest.mark.parametrize("command", ["create", "codex", "remove"])
def test_main_dispatches(monkeypatch: pytest.MonkeyPatch, command: str) -> None:
    seen: dict[str, Any] = {}

    def fake(number: int, **kwargs: Any) -> int:
        seen.update(kwargs, number=number)
        return 7

    monkeypatch.setattr(wt, command, fake)
    monkeypatch.setattr(wt, "main_checkout", lambda run: Path("/repo"))
    monkeypatch.setattr(wt, "shared_database_url", lambda root: BASE_URL)

    assert wt.main([command, "351"]) == 7
    assert seen["number"] == 351
    assert seen["root"] == Path("/repo")
    assert seen["base_url"] == BASE_URL
    assert isinstance(seen["databases"], wt.PostgresDatabases)


def test_main_dispatches_prune(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def fake(**kwargs: Any) -> int:
        seen.update(kwargs)
        return 5

    monkeypatch.setattr(wt, "prune", fake)
    monkeypatch.setattr(wt, "main_checkout", lambda run: Path("/repo"))
    monkeypatch.setattr(wt, "shared_database_url", lambda root: BASE_URL)

    assert wt.main(["prune"]) == 5
    assert seen["root"] == Path("/repo")
    assert isinstance(seen["databases"], wt.PostgresDatabases)


def test_main_dispatches_stack_owner(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(wt, "stack_owner", lambda run: 3)
    assert wt.main(["stack-owner"]) == 3


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["create"], "needs an issue number"),
        (["init"], "needs an issue number"),
        (["remove"], "needs an issue number"),
        (["prune", "351"], "takes no issue number"),
        (["stack-owner", "351"], "takes no issue number"),
    ],
)
def test_main_checks_the_issue_argument_first(
    argv: list[str],
    message: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A usage error, never a git or Settings error from a checkout without a valid `.env`."""

    def unreachable(*_: Any) -> Path:
        raise AssertionError("argument checks come first")

    monkeypatch.setattr(wt, "main_checkout", unreachable)
    with pytest.raises(SystemExit) as exit_info:
        wt.main(argv)
    assert exit_info.value.code == 2
    assert message in capsys.readouterr().err


def test_main_rejects_a_non_numeric_issue(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        wt.main(["create", "351; rm -rf /"])
    assert exit_info.value.code == 2


def test_shared_database_url_reads_the_main_checkouts_env(
    root: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Called from a worktree, whose `.env` names `ai_trainer_wt<n>`, it still reads the main
    checkout's, so the next worktree's database isn't `ai_trainer_wt351_wt<m>`."""
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("EVAL_JUDGE_MODEL", "test/judge-model")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / ".env").write_text(f"DATABASE_URL={WT_URL}\n")
    monkeypatch.chdir(elsewhere)

    assert wt.shared_database_url(root) == BASE_URL


# --- make antigravity-worktree (init inside an existing linked worktree) ----------------------


def _init(root: Path, here: Path, run: FakeRun, databases: FakeDatabases) -> int:
    return wt.init(351, root=root, here=here, run=run, databases=databases, base_url=BASE_URL)


def test_init_sets_up_branch_env_and_database_in_existing_worktree(
    root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    here = tmp_path / "antigravity-wt"
    here.mkdir()
    run, databases = FakeRun(), FakeDatabases(["ai_trainer"])

    assert _init(root, here, run, databases) == 0

    assert _mutating(run) == [
        ["git", "fetch", "origin", "main"],
        ["git", "switch", "-c", BRANCH, "origin/main"],
        ["uv", "sync"],
        ["uv", "run", "alembic", "upgrade", "head"],
    ]
    assert (here / ".env").read_text() == ENV_TEXT.replace(BASE_URL, WT_URL)
    assert databases.log == ["create ai_trainer_wt351"]
    migrate = next(call for call in run.calls if call[0][:3] == ["uv", "run", "alembic"])
    assert migrate[1] == here
    assert migrate[2] == {"DATABASE_URL": WT_URL}
    assert next(call for call in run.calls if call[0] == ["uv", "sync"])[1] == here
    out = capsys.readouterr().out
    assert str(here) in out
    assert BRANCH in out
    assert "ai_trainer_wt351" in out


def test_init_refuses_in_main_checkout(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run, databases = FakeRun(), FakeDatabases()

    assert _init(root, root, run, databases) == 1

    assert _mutating(run) == []
    assert databases.log == []
    assert "not the main checkout" in capsys.readouterr().err


def test_init_refuses_when_worktree_is_dirty(
    root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    here = tmp_path / "antigravity-wt"
    here.mkdir()
    run, databases = FakeRun(), FakeDatabases()
    run.dirty.add(here)

    assert _init(root, here, run, databases) == 1

    assert _mutating(run) == []
    assert databases.log == []
    assert "uncommitted changes" in capsys.readouterr().err


def test_init_refuses_when_database_already_exists(
    root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    here = tmp_path / "antigravity-wt"
    here.mkdir()
    run, databases = FakeRun(), FakeDatabases(["ai_trainer_wt351"])

    assert _init(root, here, run, databases) == 1

    assert _mutating(run) == []
    assert databases.log == []
    assert "database ai_trainer_wt351 already exists" in capsys.readouterr().err


def test_init_rolls_back_branch_env_and_database_on_late_failure(
    root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    here = tmp_path / "antigravity-wt"
    here.mkdir()
    run, databases = FakeRun(), FakeDatabases()
    run.fail[("uv", "run", "alembic")] = "alembic: revision not found"

    assert _init(root, here, run, databases) == 1

    assert databases.log == ["create ai_trainer_wt351", "drop ai_trainer_wt351"]
    assert not (here / ".env").exists()
    commands = run.commands()
    switched_back = commands.index(["git", "switch", "worktree-auto"])
    assert commands.index(["git", "branch", "-D", BRANCH]) > switched_back
    assert "revision not found" in capsys.readouterr().err


def test_init_rolls_back_detached_head_and_existing_env_on_failure(
    root: Path, tmp_path: Path
) -> None:
    here = tmp_path / "antigravity-wt"
    here.mkdir()
    (here / ".env").write_text("OLD=1\n")
    run, databases = FakeRun(), FakeDatabases()
    run.current_branch = None
    run.head_sha = "cafebabe"
    run.fail[("uv", "sync")] = "network down"

    assert _init(root, here, run, databases) == 1

    assert databases.log == ["create ai_trainer_wt351", "drop ai_trainer_wt351"]
    assert (here / ".env").read_text() == "OLD=1\n"
    commands = run.commands()
    switched_back = commands.index(["git", "switch", "--detach", "cafebabe"])
    assert commands.index(["git", "branch", "-D", BRANCH]) > switched_back


def test_main_dispatches_init(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def fake(number: int, **kwargs: Any) -> int:
        seen.update(kwargs, number=number)
        return 9

    monkeypatch.setattr(wt, "init", fake)
    monkeypatch.setattr(wt, "main_checkout", lambda run: Path("/repo"))
    monkeypatch.setattr(wt, "current_checkout", lambda run: Path("/antigravity-wt"))
    monkeypatch.setattr(wt, "shared_database_url", lambda root: BASE_URL)

    assert wt.main(["init", "351"]) == 9
    assert seen["number"] == 351
    assert seen["root"] == Path("/repo")
    assert seen["here"] == Path("/antigravity-wt")
    assert seen["base_url"] == BASE_URL
    assert isinstance(seen["databases"], wt.PostgresDatabases)


def test_current_checkout_reads_show_toplevel(tmp_path: Path) -> None:
    def run(args: Sequence[str], **_: Any) -> str:
        assert list(args) == ["git", "rev-parse", "--show-toplevel"]
        return f"{tmp_path}/wt\n"

    assert wt.current_checkout(run) == tmp_path / "wt"


# --- .designs symlink into worktrees (ADR-0019) -----------------------------------------------


def test_create_symlinks_designs_when_present(root: Path) -> None:
    (root / ".designs").mkdir()
    run, databases = FakeRun(), FakeDatabases(["ai_trainer"])

    assert _create(root, run, databases) == 0

    link = root.parent / "ai-trainer-351" / ".designs"
    assert link.is_symlink()
    assert link.resolve() == (root / ".designs").resolve()


def test_create_skips_designs_symlink_when_absent(root: Path) -> None:
    run, databases = FakeRun(), FakeDatabases(["ai_trainer"])

    assert _create(root, run, databases) == 0

    link = root.parent / "ai-trainer-351" / ".designs"
    assert not link.exists()
    assert not link.is_symlink()


def test_init_symlinks_designs_when_present(root: Path, tmp_path: Path) -> None:
    (root / ".designs").mkdir()
    here = tmp_path / "antigravity-wt"
    here.mkdir()
    run, databases = FakeRun(), FakeDatabases(["ai_trainer"])

    assert _init(root, here, run, databases) == 0

    link = here / ".designs"
    assert link.is_symlink()
    assert link.resolve() == (root / ".designs").resolve()


def test_init_keeps_existing_designs_directory_or_symlink(root: Path, tmp_path: Path) -> None:
    (root / ".designs").mkdir()
    here = tmp_path / "antigravity-wt"
    here.mkdir()
    existing = here / ".designs"
    existing.mkdir()
    (existing / "note.txt").write_text("keep")
    run, databases = FakeRun(), FakeDatabases(["ai_trainer"])

    assert _init(root, here, run, databases) == 0

    assert existing.is_dir()
    assert not existing.is_symlink()
    assert (existing / "note.txt").read_text() == "keep"


def test_init_keeps_existing_dangling_designs_symlink(root: Path, tmp_path: Path) -> None:
    (root / ".designs").mkdir()
    here = tmp_path / "antigravity-wt"
    here.mkdir()
    dangling = here / ".designs"
    dangling.symlink_to(tmp_path / "missing-target")
    run, databases = FakeRun(), FakeDatabases(["ai_trainer"])

    assert _init(root, here, run, databases) == 0

    assert dangling.is_symlink()
    assert dangling.readlink() == tmp_path / "missing-target"


def test_create_and_init_unlink_designs_symlink_on_rollback(root: Path, tmp_path: Path) -> None:
    (root / ".designs").mkdir()

    run_create, db_create = FakeRun(), FakeDatabases()
    run_create.fail[("uv", "run", "alembic")] = "migration failed"
    assert _create(root, run_create, db_create) == 1
    assert not (root.parent / "ai-trainer-351" / ".designs").is_symlink()

    here = tmp_path / "antigravity-wt"
    here.mkdir()
    run_init, db_init = FakeRun(), FakeDatabases()
    run_init.fail[("uv", "sync")] = "sync failed"
    assert _init(root, here, run_init, db_init) == 1
    assert not (here / ".designs").is_symlink()
    assert not (here / ".designs").exists()


@pytest.fixture
def linked_designs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """A real repo with the real `.gitignore`, and a worktree holding only the archive link."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "no-config"))
    main = tmp_path / "main"
    target = tmp_path / "linked"
    main.mkdir()
    (main / ".gitignore").write_text((ROOT / ".gitignore").read_text())
    _git(main, "init", "-q")
    _git(main, "add", ".gitignore")
    identity = ("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid")
    _git(main, *identity, "-c", "commit.gpgsign=false", "commit", "-qm", "base")
    _git(main, "worktree", "add", "-q", "--detach", str(target))
    (main / ".designs").mkdir()
    (main / ".designs" / "mock.html").write_text("mock")
    wt._link_designs(main, target, [])
    assert (target / ".designs").is_symlink()
    return main, target


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout


def test_designs_link_leaves_a_worktree_clean(linked_designs: tuple[Path, Path]) -> None:
    _, target = linked_designs

    assert _git(target, "status", "--porcelain") == ""


def test_designs_link_does_not_block_worktree_removal(
    linked_designs: tuple[Path, Path],
) -> None:
    main, target = linked_designs

    _git(main, "worktree", "remove", str(target))

    assert not target.exists()
    assert (main / ".designs" / "mock.html").read_text() == "mock"


@pytest.mark.parametrize("stray", ["stray.txt", "nested/.designs"])
def test_other_untracked_files_still_show_beside_the_designs_link(
    linked_designs: tuple[Path, Path], stray: str
) -> None:
    _, target = linked_designs
    (target / stray).parent.mkdir(exist_ok=True)
    (target / stray).write_text("unsaved")

    assert _git(target, "status", "--porcelain", "-uall") == f"?? {stray}\n"


def test_prune_removes_a_worktree_whose_branch_predates_the_designs_ignore_rule(
    linked_designs: tuple[Path, Path],
) -> None:
    main, detached = linked_designs
    _git(main, "worktree", "remove", str(detached))
    # What Antigravity's older branches carry: a trailing slash misses the link.
    (main / ".gitignore").write_text(".designs/\n")
    identity = ("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid")
    _git(main, *identity, "-c", "commit.gpgsign=false", "commit", "-qam", "old ignore rule")
    target = main.parent / "quiet-river"
    _git(main, "worktree", "add", "-q", "-b", BRANCH, str(target))
    wt._link_designs(main, target, [])
    assert _git(target, "status", "--porcelain") == "?? .designs\n"
    tip = _git(target, "rev-parse", "HEAD").strip()

    def run(
        args: Sequence[str], *, cwd: Path | None = None, env: Mapping[str, str] | None = None
    ) -> str:
        if args[0] == "git":
            return wt.subprocess_run(args, cwd=cwd or main, env=env)
        return json.dumps([_merged_pr(head=tip)]) if args[0] == "gh" else ""

    assert wt.prune(root=main, run=run, databases=FakeDatabases(), base_url=BASE_URL) == 0

    assert not target.exists()
    assert (main / ".designs" / "mock.html").read_text() == "mock"


@pytest.mark.parametrize("kind", ["directory", "link-elsewhere"])
def test_prune_keeps_a_designs_entry_that_is_not_our_link(
    root: Path, capsys: pytest.CaptureFixture[str], kind: str
) -> None:
    run, databases = FakeRun(), FakeDatabases(["ai_trainer_wt351"])
    path = _merged_antigravity(root, run)
    path.mkdir(parents=True)
    if kind == "directory":
        (path / ".designs").mkdir()
    else:
        (path / ".designs").symlink_to(root.parent)
    run.status[path] = "?? .designs\n"

    assert _prune(root, run, databases) == 0

    assert (path / ".designs").exists()
    assert databases.names == {"ai_trainer_wt351"}
    assert "uncommitted changes, kept" in capsys.readouterr().out


def test_remove_puts_the_designs_link_back_when_git_refuses(root: Path) -> None:
    run, databases = FakeRun(), FakeDatabases(["ai_trainer_wt351"])
    path = _merged_antigravity(root, run)
    path.mkdir(parents=True)
    (root / ".designs").mkdir()
    (path / ".designs").symlink_to(root / ".designs")
    run.fail[("git", "worktree", "remove")] = "fatal: contains modified or untracked files"

    assert wt.remove(351, root=root, run=run, databases=databases, base_url=BASE_URL) == 1

    assert (path / ".designs").readlink() == root / ".designs"
    assert databases.names == {"ai_trainer_wt351"}


def _race_review_queue(directory: Path, session: str, results: Any) -> None:
    queue = wt.ReviewQueue(directory, lambda _: True)
    results.put(queue.request(wt.ReviewRequest("/checkout", session, None)))


def test_review_queue_racing_requests_fifo(tmp_path: Path) -> None:
    import multiprocessing

    context = multiprocessing.get_context("spawn")
    results = context.Queue()
    processes = [
        context.Process(target=_race_review_queue, args=(tmp_path, session, results))
        for session in ("one", "two")
    ]
    for process in processes:
        process.start()
    for process in processes:
        process.join(15)
        assert process.exitcode == 0
    assert sorted(results.get(timeout=1) for _ in processes) == [0, 1]
    queue = wt.ReviewQueue(tmp_path, lambda _: True)
    assert queue.request(wt.ReviewRequest("/checkout", "three", None)) == 2


def test_review_queue_external_owner_and_position_changes(tmp_path: Path) -> None:
    free = False
    queue = wt.ReviewQueue(tmp_path, lambda _: free)
    first = wt.ReviewRequest("/manual", "one", None)
    second = wt.ReviewRequest("/codex", "two", None)
    assert queue.request(first) == 1
    assert queue.request(second) == 2
    assert queue.request(second) == 2
    free = True
    assert queue.request(first) == 0
    assert queue.request(first) == 0
    assert queue.request(second) == 1
    free = False
    with pytest.raises(wt.WorktreeError, match="occupied"):
        queue.check(first)


def test_review_queue_independent_ports_and_tests(tmp_path: Path) -> None:
    occupied = {8010}
    queue = wt.ReviewQueue(tmp_path, lambda request: request.studio_port not in occupied)
    first = wt.ReviewRequest("/checkout", "one", 8010)
    assert queue.request(first) == 1
    queue.cancel(first)
    assert queue.request(wt.ReviewRequest("/checkout", "two", 8011)) == 0


def test_review_queue_cancel_and_verified_release(tmp_path: Path) -> None:
    free = True
    queue = wt.ReviewQueue(tmp_path, lambda _: free)
    first, second, third = (
        wt.ReviewRequest("/checkout", name, None) for name in ("one", "two", "three")
    )
    assert queue.request(first) == 0
    assert queue.request(first) == 0
    assert queue.request(second) == 1
    assert queue.request(third) == 2
    queue.cancel(second)
    assert queue.request(third) == 1
    with pytest.raises(wt.WorktreeError, match="owner"):
        queue.release(third)
    free = False
    with pytest.raises(wt.WorktreeError, match="occupied"):
        queue.release(first)
    free = True
    queue.release(first)
    assert queue.request(third) == 0


def test_review_queue_acquire_reports_changes_and_cancellation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    free = False
    queue = wt.ReviewQueue(tmp_path, lambda _: free)
    first, second = (wt.ReviewRequest("/checkout", name, None) for name in ("one", "two"))
    queue.request(first)
    calls = 0

    def sleep(_: int) -> None:
        nonlocal calls, free
        calls += 1
        if calls == 2:
            queue.cancel(first)
        if calls == 3:
            free = True

    monkeypatch.setattr(time, "sleep", sleep)
    queue.acquire(second)
    assert capsys.readouterr().out.splitlines() == [
        "review queue position: 2",
        "review queue position: 1",
        "review queue acquired",
    ]
    queue.release(second)
    free = False
    monkeypatch.setattr(time, "sleep", lambda _: queue.cancel(first))
    with pytest.raises(wt.WorktreeError, match="cancelled"):
        queue.acquire(first)
    assert queue.request(first, enqueue=False) == -1


def test_review_queue_keyboard_interrupt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    queue = wt.ReviewQueue(tmp_path, lambda _: False)
    first = wt.ReviewRequest("/checkout", "one", None)

    def interrupted(_: int) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(time, "sleep", interrupted)
    with pytest.raises(KeyboardInterrupt):
        queue.acquire(first)
    assert queue.request(first, enqueue=False) == -1


def test_review_queue_rejects_bad_state_and_changed_resources(tmp_path: Path) -> None:
    queue = wt.ReviewQueue(tmp_path, lambda _: True)
    first = wt.ReviewRequest("/checkout", "one", None)
    assert queue.request(first) == 0
    with pytest.raises(wt.WorktreeError, match="different resources"):
        queue.request(wt.ReviewRequest("/checkout", "one", 8010))
    with pytest.raises(wt.WorktreeError, match="owner"):
        queue.check(wt.ReviewRequest("/checkout", "two", None))
    (tmp_path / "queue.json").write_text("broken")
    with pytest.raises(wt.WorktreeError, match="invalid review queue"):
        queue.request(first)


_FREE_PORT_ATTEMPTS = 5


def _assert_a_released_port_probes_free(
    probe: Callable[[int], bool],
    attempts: int = _FREE_PORT_ATTEMPTS,
    family: socket.AddressFamily = socket.AF_INET,
) -> None:
    """Another process can take a port between its release and the probe, so retry on a new one."""
    for _ in range(attempts):
        with socket.socket(family, socket.SOCK_STREAM) as listener:
            listener.bind(("::1" if family == socket.AF_INET6 else "127.0.0.1", 0))
            port = listener.getsockname()[1]
        if probe(port):
            return
    raise AssertionError(f"no released port probed free in {attempts} attempts")


def test_review_queue_port_probe() -> None:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        assert not wt.review_port_free(listener.getsockname()[1])
    _assert_a_released_port_probes_free(wt.review_port_free)


def test_review_queue_port_probe_retries_after_a_collision() -> None:
    results: list[bool] = []

    def collide_once(port: int) -> bool:
        if results:
            results.append(wt.review_port_free(port))
            return results[-1]
        with socket.socket() as other:
            # Another process may hold the port already; it is busy either way.
            with contextlib.suppress(OSError):
                other.bind(("127.0.0.1", port))
            results.append(wt.review_port_free(port))
        return results[-1]

    _assert_a_released_port_probes_free(collide_once)
    assert results[0] is False
    assert results[-1] is True


def test_review_queue_port_probe_fails_at_the_limit() -> None:
    probed: list[int] = []

    def always_busy(port: int) -> bool:
        probed.append(port)
        return False

    with pytest.raises(AssertionError, match="no released port probed free in 5 attempts"):
        _assert_a_released_port_probes_free(always_busy)
    assert len(probed) == 5


def test_review_queue_probe_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    request = wt.ReviewRequest("/checkout", "one", 8010)
    run = FakeRun()
    monkeypatch.setattr(wt, "review_port_free", lambda port: port != 8010)
    run.app_container = "true"
    assert not wt.review_resources_free(request, run=run)
    run.app_container = "false"
    assert not wt.review_resources_free(request, run=run)
    run.fail[("docker", "inspect")] = "daemon inaccessible"
    with pytest.raises(wt.CommandError):
        wt.review_resources_free(request, run=run)

    def probe(args: Sequence[str], **kwargs: Any) -> str:
        if args[0] == "docker":
            raise wt.CommandError(args, "No such object: ai-trainer-app-1")
        assert args == ["make", "-s", "stack-owner"]
        return "none"

    assert not wt.review_resources_free(request, run=probe)
    assert wt.review_resources_free(wt.ReviewRequest("/checkout", "one", None), run=probe)


def test_review_queue_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def run(args: Sequence[str], **kwargs: Any) -> str:
        if "--show-toplevel" in args:
            return str(tmp_path)
        return str(tmp_path / ".git")

    monkeypatch.setattr(wt, "subprocess_run", run)
    monkeypatch.setattr(wt, "review_resources_free", lambda request, run, probe_checkout: True)
    args = ["review-queue"]
    assert wt.main([*args, "acquire", "session", "--studio-port", "8010"]) == 0
    assert wt.main([*args, "check", "session", "--studio-port", "8010"]) == 0
    assert wt.main([*args, "check", "wrong"]) == 1
    assert wt.main([*args, "release", "session", "--studio-port", "8010"]) == 0
    assert wt.main([*args, "cancel", "session", "--studio-port", "8010"]) == 0
    assert wt.main([*args, "acquire", "session", "--owner-pid", "12345"]) == 0
    state = wt.ReviewQueue.read(tmp_path / ".git/review-queue/queue.json")
    assert state.owner is not None
    assert state.owner.owner_pid == 12345
    assert wt.main([*args, "check", "session"]) == 0
    assert wt.main([*args, "release", "session"]) == 0
    for action, pid in [("acquire", "0"), ("acquire", "-1"), ("release", "12")]:
        with pytest.raises(SystemExit):
            wt.main([*args, action, "session", "--owner-pid", pid])
    for extra in (["acquire", ""], ["acquire", "session", "--studio-port", "8000"]):
        with pytest.raises(SystemExit):
            wt.main([*args, *extra])


def test_review_queue_port_probe_ambiguous(monkeypatch: pytest.MonkeyPatch) -> None:
    def denied(self: socket.socket, address: Any) -> None:
        raise PermissionError("cannot probe")

    monkeypatch.setattr(socket.socket, "bind", denied)
    with pytest.raises(PermissionError):
        wt.review_port_free(8010)


def test_review_queue_cli_interrupt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def interrupted(args: Sequence[str], **kwargs: Any) -> str:
        raise KeyboardInterrupt

    monkeypatch.setattr(wt, "subprocess_run", interrupted)
    assert wt.main(["review-queue", "acquire", "session"]) == 130


def test_review_queue_probe_failure_removes_waiter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = False

    def available(request: wt.ReviewRequest) -> bool:
        if broken:
            raise wt.WorktreeError("ambiguous service status")
        return False

    def sleep(_: int) -> None:
        nonlocal broken
        broken = True

    queue = wt.ReviewQueue(tmp_path, available)
    first = wt.ReviewRequest("/checkout", "one", None)
    monkeypatch.setattr(time, "sleep", sleep)
    with pytest.raises(wt.WorktreeError, match="ambiguous"):
        queue.acquire(first)
    assert queue.request(first, enqueue=False) == -1


def _waiting_review_process(directory: Path) -> None:
    def run(args: Sequence[str], **kwargs: Any) -> str:
        return "/checkout" if "--show-toplevel" in args else str(directory)

    raise SystemExit(wt.review_queue_main(["acquire", "waiting"], run=run))


def test_review_queue_sigterm_removes_waiter_and_hands_off(tmp_path: Path) -> None:
    import multiprocessing

    directory = tmp_path / "review-queue"
    queue = wt.ReviewQueue(directory, lambda _: True)
    owner = wt.ReviewRequest("/checkout", "owner", None)
    successor = wt.ReviewRequest("/checkout", "successor", None)
    assert queue.request(owner) == 0
    process = multiprocessing.get_context("spawn").Process(
        target=_waiting_review_process, args=(tmp_path,)
    )
    process.start()
    try:
        deadline = time.monotonic() + 10
        while queue.request(wt.ReviewRequest("/checkout", "waiting", None), enqueue=False) == -1:
            assert time.monotonic() < deadline
            time.sleep(0.01)
        assert queue.request(successor) == 2
        process.terminate()
        process.join(10)
        assert not process.is_alive()
        assert queue.request(successor) == 1
        assert queue.request(owner) == 0
        queue.release(owner)
        assert queue.request(successor) == 0
    finally:
        if process.is_alive():
            process.kill()
            process.join(10)


def test_review_queue_stack_owner_race_keeps_position(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    occupied = True

    def run(args: Sequence[str], **kwargs: Any) -> str:
        if args[0] == "docker":
            return "false"
        if occupied:
            raise wt.CommandError(args, "make: Error 3", stdout="other /manual\n")
        return "none"

    monkeypatch.setattr(wt, "review_port_free", lambda _: True)
    queue = wt.ReviewQueue(tmp_path, lambda request: wt.review_resources_free(request, run=run))
    first = wt.ReviewRequest("/checkout", "first", None)
    second = wt.ReviewRequest("/checkout", "second", None)
    assert queue.request(first) == 1
    assert queue.request(second) == 2
    occupied = False
    assert queue.request(first, enqueue=False) == 0
    assert queue.request(second) == 1


def test_review_queue_ipv6_only_listener() -> None:
    if not socket.has_ipv6:
        pytest.skip("IPv6 unavailable")
    with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as listener:
        listener.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        listener.bind(("::1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        assert not wt.review_port_free(port)
    _assert_a_released_port_probes_free(wt.review_port_free, family=socket.AF_INET6)


def test_review_queue_ipv6_probe_retries_after_a_collision() -> None:
    if not socket.has_ipv6:
        pytest.skip("IPv6 unavailable")
    results: list[bool] = []

    def collide_once(port: int) -> bool:
        if results:
            results.append(wt.review_port_free(port))
            return results[-1]
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as other:
            other.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            # Another process may hold the port already; it is busy either way.
            with contextlib.suppress(OSError):
                other.bind(("::1", port))
            results.append(wt.review_port_free(port))
        return results[-1]

    _assert_a_released_port_probes_free(collide_once, family=socket.AF_INET6)
    assert results[0] is False
    assert results[-1] is True


def test_review_queue_ipv6_probe_fails_at_the_limit() -> None:
    if not socket.has_ipv6:
        pytest.skip("IPv6 unavailable")
    probed: list[int] = []

    def always_busy(port: int) -> bool:
        probed.append(port)
        return False

    with pytest.raises(AssertionError, match="no released port probed free in 5 attempts"):
        _assert_a_released_port_probes_free(always_busy, family=socket.AF_INET6)
    assert len(probed) == 5


def test_review_queue_sigterm_after_grant_preserves_owner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import builtins
    import signal

    def run(args: Sequence[str], **kwargs: Any) -> str:
        return "/checkout" if "--show-toplevel" in args else str(tmp_path)

    def interrupted(*args: Any, **kwargs: Any) -> None:
        assert args == ("review queue acquired",)
        signal.raise_signal(signal.SIGTERM)

    monkeypatch.setattr(wt, "review_resources_free", lambda request, run, probe_checkout: True)
    previous = signal.getsignal(signal.SIGTERM)
    with monkeypatch.context() as patch:
        patch.setattr(builtins, "print", interrupted)
        assert wt.review_queue_main(["acquire", "owner"], run=run) == 143
    assert signal.getsignal(signal.SIGTERM) == previous
    queue = wt.ReviewQueue(tmp_path / "review-queue", lambda _: True)
    owner = wt.ReviewRequest("/checkout", "owner", None)
    next_request = wt.ReviewRequest("/checkout", "next", None)
    assert queue.request(next_request) == 1
    queue.release(owner)
    assert queue.request(next_request) == 0


def test_review_queue_unsupported_ipv6_allows_ipv4(monkeypatch: pytest.MonkeyPatch) -> None:
    import errno

    real_socket = socket.socket

    def create(family: socket.AddressFamily, kind: socket.SocketKind) -> socket.socket:
        if family == socket.AF_INET6:
            raise OSError(errno.EAFNOSUPPORT, "IPv6 unavailable")
        return real_socket(family, kind)

    monkeypatch.setattr(socket, "has_ipv6", True)
    monkeypatch.setattr(socket, "socket", create)
    assert wt.review_port_free(0)


def test_review_queue_stack_owner_probe_unknown_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    def run(args: Sequence[str], **kwargs: Any) -> str:
        if args[0] == "docker":
            return "false"
        raise wt.CommandError(args, "ambiguous")

    with pytest.raises(wt.CommandError, match="ambiguous"):
        wt.review_resources_free(wt.ReviewRequest("/checkout", "owner", None), run=run)


def test_failed_command_preserves_stdout(tmp_path: Path) -> None:
    import sys

    with pytest.raises(wt.CommandError) as error:
        wt.subprocess_run(
            [sys.executable, "-c", "import sys; print('other /manual'); sys.exit('Error 3')"],
            cwd=tmp_path,
        )
    assert error.value.stdout == "other /manual\n"
    assert "Error 3" in str(error.value)


def test_review_recovery_dead_owner_hands_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = wt.ReviewRequest("/old", "old", 8010, owner_pid=12345)
    successor = wt.ReviewRequest("/new", "new", 8011)
    calls: list[wt.ReviewRequest] = []

    def available(request: wt.ReviewRequest) -> bool:
        calls.append(request)
        return True

    def dead(pid: int, signal: int) -> None:
        assert (pid, signal) == (12345, 0)
        raise ProcessLookupError

    queue = wt.ReviewQueue(tmp_path, available)
    assert queue.request(owner) == 0
    monkeypatch.setattr(os, "kill", lambda pid, signal: None)
    assert queue.request(successor) == 1
    later = wt.ReviewRequest("/later", "later", None)
    assert queue.request(later) == 2
    monkeypatch.setattr(os, "kill", dead)
    calls.clear()
    queue = wt.ReviewQueue(tmp_path, available)
    assert queue.request(later, enqueue=False) == 2
    assert queue.read(tmp_path / "queue.json").owner == owner
    assert queue.request(successor, enqueue=False) == 0
    # The head rechecks the original resources at its own handoff.
    assert calls == [owner, owner, successor]


def test_review_recovery_idle_live_owner_retains_slot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = wt.ReviewRequest("/old", "old", None, owner_pid=12345)
    successor = wt.ReviewRequest("/new", "new", None)
    probes: list[tuple[int, int]] = []
    monkeypatch.setattr(os, "kill", lambda pid, signal: probes.append((pid, signal)))
    queue = wt.ReviewQueue(tmp_path, lambda _: True)
    assert queue.request(owner) == 0
    assert queue.request(successor) == 1
    assert probes == [(12345, 0)]
    assert queue.request(owner) == 0


@pytest.mark.parametrize("probe_error", [False, True])
def test_review_recovery_ambiguous_service_preserves_owner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, probe_error: bool
) -> None:
    owner = wt.ReviewRequest("/old", "old", 8010, owner_pid=12345)
    successor = wt.ReviewRequest("/new", "new", 8011)
    assert wt.ReviewQueue(tmp_path, lambda _: True).request(owner) == 0

    def dead(pid: int, signal: int) -> None:
        raise ProcessLookupError

    commands: list[list[str]] = []

    def run(args: Sequence[str], **kwargs: Any) -> str:
        commands.append(list(args))
        if args[0] == "docker":
            return "false"
        assert kwargs["cwd"] == Path(owner.checkout)
        if probe_error:
            raise wt.CommandError(args, "unknown stack")
        raise wt.CommandError(args, "foreign stack", stdout="other /foreign")

    monkeypatch.setattr(os, "kill", dead)
    queue = wt.ReviewQueue(tmp_path, lambda request: wt.review_resources_free(request, run=run))
    with pytest.raises(wt.WorktreeError, match="cannot recover"):
        queue.request(successor)
    assert queue.read(tmp_path / "queue.json").owner == owner
    assert commands == [
        ["docker", "inspect", "ai-trainer-app-1", "--format", "{{.State.Running}}"],
        ["make", "-s", "stack-owner"],
    ]


def test_review_recovery_uncertain_liveness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = wt.ReviewRequest("/old", "old", None, owner_pid=12345)
    successor = wt.ReviewRequest("/new", "new", None)
    queue = wt.ReviewQueue(tmp_path, lambda _: True)
    assert queue.request(owner) == 0

    def denied(pid: int, signal: int) -> None:
        raise PermissionError

    monkeypatch.setattr(os, "kill", denied)
    with pytest.raises(wt.WorktreeError, match="cannot verify review owner liveness"):
        queue.request(successor)
    assert queue.read(tmp_path / "queue.json").owner == owner
    with pytest.raises(wt.WorktreeError, match="invalid review owner PID"):
        wt.review_process_dead(0)


def test_review_recovery_legacy_owner_retains_slot(tmp_path: Path) -> None:
    (tmp_path / "queue.json").write_text(
        '{"owner":{"checkout":"/old","session":"old","studio_port":null},"waiters":[]}'
    )
    queue = wt.ReviewQueue(tmp_path, lambda _: True)
    assert queue.request(wt.ReviewRequest("/new", "new", None)) == 1
    queue.release(wt.ReviewRequest("/old", "old", None))
    assert queue.request(wt.ReviewRequest("/new", "new", None)) == 0


def test_worktree_database_adapter(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import MagicMock

    conn = MagicMock()
    conn.__enter__.return_value = conn
    connector = MagicMock(return_value=conn)
    monkeypatch.setattr(psycopg, "connect", connector)
    db = wt.PostgresDatabases("postgresql+psycopg://user:pass@localhost/db")
    cursor = conn.execute.return_value
    assert db.exists("ticket")
    cursor.fetchone.return_value = None
    assert not db.exists("ticket")
    cursor.description = None
    db.create("ticket")
    db.drop("ticket")
    connector.side_effect = psycopg.OperationalError("unreachable")
    with pytest.raises(wt.DatabaseUnavailableError):
        db.exists("ticket")
    connector.side_effect = psycopg.Error("refused")
    with pytest.raises(wt.WorktreeError):
        db.exists("ticket")


def test_review_recovery_legacy_client_interoperability(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import asdict, dataclass

    @dataclass(frozen=True)
    class LegacyRequest:
        checkout: str
        session: str
        studio_port: int | None

    owner = wt.ReviewRequest("/old", "old", 8010, owner_pid=12345)
    first = wt.ReviewRequest("/new", "first", 8011, owner_pid=23456)
    second = wt.ReviewRequest("/later", "second", None)
    queue = wt.ReviewQueue(tmp_path, lambda _: True)
    monkeypatch.setattr(os, "kill", lambda pid, signal: None)
    assert queue.request(owner) == 0
    assert queue.request(first) == 1
    path = tmp_path / "queue.json"
    raw = json.loads(path.read_text())
    old_owner = LegacyRequest(**raw["owner"])
    old_waiters = [LegacyRequest(**item) for item in raw["waiters"]]
    old_waiters.append(LegacyRequest("/later", "second", None))
    # The old implementation rewrites precisely this schema on each transaction.
    path.write_text(
        json.dumps({"owner": asdict(old_owner), "waiters": [asdict(item) for item in old_waiters]})
    )
    state = queue.read(path)
    assert state.owner is not None
    assert state.owner.owner_pid == 12345
    assert state.waiters[0].owner_pid == 23456
    assert state.waiters[1] == second
    assert queue.request(second) == 2


@pytest.mark.parametrize("probe_error", [False, True])
def test_review_recovery_acquire_pauses_and_retries_fifo(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    probe_error: bool,
) -> None:
    owner = wt.ReviewRequest("/old", "old", None, owner_pid=12345)
    first = wt.ReviewRequest("/first", "first", None)
    second = wt.ReviewRequest("/second", "second", None)
    free = True

    def available(request: wt.ReviewRequest) -> bool:
        if not free and request == owner and probe_error:
            raise wt.WorktreeError("unknown stack")
        return free

    queue = wt.ReviewQueue(tmp_path, available)
    assert queue.request(owner) == 0
    monkeypatch.setattr(os, "kill", lambda pid, signal: None)
    assert queue.request(first) == 1
    free = False

    def dead(pid: int, signal: int) -> None:
        raise ProcessLookupError

    monkeypatch.setattr(os, "kill", dead)
    sleeps = 0

    def sleep(seconds: float) -> None:
        nonlocal sleeps, free
        sleeps += 1
        state = queue.read(tmp_path / "queue.json")
        assert state.owner == owner
        if sleeps == 1:
            with pytest.raises(wt.ReviewPausedError) as pause:
                queue.request(second)
            assert pause.value.position == 2
        else:
            assert state.waiters == [first, second]
            free = True

    monkeypatch.setattr(time, "sleep", sleep)
    queue.acquire(first)
    assert queue.read(tmp_path / "queue.json").owner == first
    assert queue.read(tmp_path / "queue.json").waiters == [second]
    assert capsys.readouterr().out.count("cannot recover") == 1


def test_review_recovery_cancel_while_paused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = wt.ReviewRequest("/old", "old", None, owner_pid=12345)
    waiter = wt.ReviewRequest("/first", "first", None)
    assert wt.ReviewQueue(tmp_path, lambda _: True).request(owner) == 0
    queue = wt.ReviewQueue(tmp_path, lambda _: False)

    def dead(pid: int, signal: int) -> None:
        raise ProcessLookupError

    def interrupted(seconds: float) -> None:
        assert queue.read(tmp_path / "queue.json").waiters == [waiter]
        raise KeyboardInterrupt

    monkeypatch.setattr(os, "kill", dead)
    monkeypatch.setattr(time, "sleep", interrupted)
    with pytest.raises(KeyboardInterrupt):
        queue.acquire(waiter)
    state = queue.read(tmp_path / "queue.json")
    assert state.owner == owner
    assert state.waiters == []


def test_review_recovery_interrupted_metadata_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = wt.ReviewRequest("/old", "old", None, owner_pid=12345)
    successor = wt.ReviewRequest("/new", "new", None, owner_pid=23456)
    queue = wt.ReviewQueue(tmp_path, lambda _: True)
    assert queue.request(owner) == 0

    def dead(pid: int, signal: int) -> None:
        raise ProcessLookupError

    monkeypatch.setattr(os, "kill", dead)
    write = wt._write_review_json

    def interrupted(path: Path, value: object) -> None:
        if path.name == "queue.json":
            raise OSError("interrupted queue commit")
        write(path, value)

    monkeypatch.setattr(wt, "_write_review_json", interrupted)
    with pytest.raises(OSError, match="interrupted queue commit"):
        queue.request(successor)
    state = queue.read(tmp_path / "queue.json")
    assert state.owner is not None
    assert state.owner.owner_pid == 12345
    monkeypatch.setattr(wt, "_write_review_json", write)
    assert queue.request(successor) == 0
    state = queue.read(tmp_path / "queue.json")
    assert state.owner is not None
    assert state.owner.owner_pid == 23456


@pytest.mark.parametrize("foreign_stack", [False, True])
def test_review_recovery_pruned_checkout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    foreign_stack: bool,
) -> None:
    old = wt.ReviewRequest(str(tmp_path / "pruned"), "old", 8010, owner_pid=12345)
    current = tmp_path / "current"
    current.mkdir()
    directory = tmp_path / "common" / "review-queue"
    queue = wt.ReviewQueue(directory, lambda _: True)
    assert queue.request(old) == 0
    assert not Path(old.checkout).exists()
    ports: list[int] = []
    was_foreign = foreign_stack

    def dead(pid: int, signal: int) -> None:
        assert (pid, signal) == (12345, 0)
        raise ProcessLookupError

    def run(args: Sequence[str], **kwargs: Any) -> str:
        if "--show-toplevel" in args:
            return str(current)
        if "--git-common-dir" in args:
            return str(directory.parent)
        if args[0] == "docker":
            return "false"
        assert args == ["make", "-s", "stack-owner"]
        assert kwargs["cwd"] == current
        if foreign_stack:
            raise wt.CommandError(args, "foreign stack", stdout="other /foreign")
        return "none"

    def port_free(port: int) -> bool:
        ports.append(port)
        return True

    def sleep(seconds: float) -> None:
        nonlocal foreign_stack
        assert foreign_stack
        state = queue.read(directory / "queue.json")
        assert state.owner == old
        assert state.waiters == [wt.ReviewRequest(str(current), "new", 8011)]
        foreign_stack = False

    monkeypatch.setattr(os, "kill", dead)
    monkeypatch.setattr(wt, "review_port_free", port_free)
    monkeypatch.setattr(time, "sleep", sleep)
    assert wt.review_queue_main(["acquire", "new", "--studio-port", "8011"], run=run) == 0
    assert queue.read(directory / "queue.json").owner == wt.ReviewRequest(str(current), "new", 8011)
    assert ports == [8000, 8010, 8000, 8011]
    assert ("cannot recover" in capsys.readouterr().out) == was_foreign


@pytest.mark.parametrize("stored_pid", [None, 12345])
@pytest.mark.parametrize("queued", [False, True])
def test_review_recovery_rejects_controller_pid_mismatch(
    tmp_path: Path, stored_pid: int | None, queued: bool
) -> None:
    queue = wt.ReviewQueue(tmp_path, lambda _: True)
    blocker = wt.ReviewRequest("/blocker", "blocker", None)
    original = wt.ReviewRequest("/checkout", "session", 8010, owner_pid=stored_pid)
    mismatched = wt.ReviewRequest("/checkout", "session", 8010, owner_pid=23456)
    legacy = wt.ReviewRequest("/checkout", "session", 8010)
    if queued:
        assert queue.request(blocker) == 0
    assert queue.request(original) == int(queued)
    assert queue.request(original) == int(queued)
    with pytest.raises(wt.WorktreeError, match="different controller PID"):
        queue.request(mismatched)
    with pytest.raises(wt.WorktreeError, match="different controller PID"):
        queue.acquire(mismatched)
    state = queue.read(tmp_path / "queue.json")
    if queued:
        assert state.owner == blocker
        assert state.waiters == [original]
        assert state.waiters[0].owner_pid == stored_pid
        queue.cancel(legacy)
        assert queue.read(tmp_path / "queue.json").waiters == []
    else:
        assert state.owner is not None
        assert state.owner == original
        assert state.owner.owner_pid == stored_pid
        queue.check(legacy)
        queue.release(legacy)
        assert queue.read(tmp_path / "queue.json").owner is None


@pytest.mark.parametrize("blocked_first", [False, True])
def test_review_recovery_successor_probe_pauses_handoff(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    blocked_first: bool,
) -> None:
    owner = wt.ReviewRequest("/old", "old", 8010, owner_pid=12345)
    first = wt.ReviewRequest("/first", "first", 8011)
    second = wt.ReviewRequest("/second", "second", None)
    attempts = 0

    def available(request: wt.ReviewRequest) -> bool:
        nonlocal attempts
        if request == owner:
            return True
        assert request == first
        attempts += 1
        if blocked_first and attempts == 1:
            return False
        if attempts == (2 if blocked_first else 1):
            raise wt.WorktreeError("unknown successor service status")
        return True

    queue = wt.ReviewQueue(tmp_path, available)
    assert queue.request(owner) == 0
    monkeypatch.setattr(os, "kill", lambda pid, signal: None)
    assert queue.request(first) == 1
    assert queue.request(second) == 2

    def dead(pid: int, signal: int) -> None:
        raise ProcessLookupError

    def sleep(seconds: float) -> None:
        state = queue.read(tmp_path / "queue.json")
        assert state.owner == owner
        assert state.waiters == [first, second]
        # A non-head waiter cannot clear the abandoned owner or probe its own ports.
        assert queue.request(second, enqueue=False) == 2
        assert queue.read(tmp_path / "queue.json").owner == owner

    monkeypatch.setattr(os, "kill", dead)
    monkeypatch.setattr(time, "sleep", sleep)
    queue.acquire(first)
    state = queue.read(tmp_path / "queue.json")
    assert state.owner == first
    assert state.waiters == [second]
    assert attempts == (3 if blocked_first else 2)
    assert "verify successor" in capsys.readouterr().out


def _codex(root: Path, run: FakeRun, databases: FakeDatabases) -> int:
    return wt.codex(351, root=root, run=run, databases=databases, base_url=BASE_URL)


def test_codex_setup_and_resume(root: Path) -> None:
    run, db = FakeRun(), FakeDatabases(["ai_trainer"])
    path = root / ".worktrees/ai-trainer-351"
    assert _codex(root, run, db) == 0
    assert (path / ".env").read_text() == ENV_TEXT.replace(BASE_URL, WT_URL)
    run.worktrees = _worktree_block(path, BRANCH)
    assert _codex(root, run, db) == 0
    assert db.log == ["create ai_trainer_wt351"]
    assert _create(root, run, db) == 1
    assert wt.remove(351, root=root, run=run, databases=db, base_url=BASE_URL) == 0
    assert ["git", "worktree", "remove", str(path)] in run.commands()


def test_codex_resume_legacy_and_reject_wrong_branch(root: Path) -> None:
    run, db = FakeRun(), FakeDatabases(["ai_trainer_wt351"])
    path = root.parent / "ai-trainer-351"
    path.mkdir()
    (path / ".env").write_text(f"DATABASE_URL={WT_URL}\n")
    run.worktrees = _worktree_block(path, BRANCH)
    assert _codex(root, run, db) == 0
    run.worktrees = _worktree_block(path, "main")
    assert _codex(root, run, db) == 1
    assert not db.log


def test_codex_rejects_redirect_and_ambiguous_cleanup(root: Path) -> None:
    run, db = FakeRun(), FakeDatabases(["ai_trainer_wt351"])
    sibling = _merged_worktree(root, run)
    parent = root / ".worktrees"
    parent.symlink_to(root.parent)
    assert _codex(root, run, db) == 1
    parent.unlink()
    run.worktrees += _worktree_block(parent / sibling.name, BRANCH)
    assert _prune(root, run, db) == 1
    assert wt.remove(351, root=root, run=run, databases=db, base_url=BASE_URL) == 1
    assert not db.log


def test_codex_nested_prune_and_rollback(root: Path) -> None:
    run, db = FakeRun(), FakeDatabases(["ai_trainer"])
    run.fail[("uv", "sync")] = "sync failed"
    assert _codex(root, run, db) == 1
    assert db.names == {"ai_trainer"}
    path = root / ".worktrees/ai-trainer-351"
    assert ["git", "worktree", "remove", "--force", str(path)] in run.commands()
    _merged_worktree(root, run)
    run.worktrees = _worktree_block(path, BRANCH)
    assert _prune(root, run, db) == 0
    assert ["git", "worktree", "remove", str(path)] in run.commands()


def test_codex_resume_requires_isolated_database(root: Path) -> None:
    run, db = FakeRun(), FakeDatabases(["ai_trainer"])
    path = root / ".worktrees/ai-trainer-351"
    path.mkdir(parents=True)
    run.worktrees = _worktree_block(path, BRANCH)
    assert _codex(root, run, db) == 1
    (path / ".env").write_text(f"DATABASE_URL={WT_URL}\n")
    assert _codex(root, run, db) == 1
    db.names.add("ai_trainer_wt351")
    (path / ".env").write_text(f"DATABASE_URL={WT_URL}\nDATABASE_URL={BASE_URL}\n")
    assert _codex(root, run, db) == 1
    assert not db.log
