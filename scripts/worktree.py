"""Start, remove or prune a ticket's own checkout and database (ADR-0035 parallel lanes, #351,
#366).

Run with `make worktree issue=<n>`, `make antigravity-worktree issue=<n>`,
`make worktree-rm issue=<n>`, `make worktree-prune` and `make stack-owner`, or
`uv run python -m scripts.worktree create|codex|init|remove <n>` / `prune` / `stack-owner`.

`create` makes `../ai-trainer-<n>` on `<area>/<n>-<slug>` from `origin/main`, copies `.env` with
`DATABASE_URL` pointing at `ai_trainer_wt<n>`, creates and migrates that database, runs
`uv sync` and prints the path, which the ticket's Claude tab then enters with `EnterWorktree`.
`codex` resumes a registered ticket or creates it under the main checkout's .worktrees/.
`init` (`make antigravity-worktree`) runs inside an already-created linked worktree (such as
Antigravity's New Worktree mode): it switches that worktree onto `<area>/<n>-<slug>` from
`origin/main`, writes its `.env`, creates and migrates `ai_trainer_wt<n>`, and runs `uv sync`.
Every check runs before anything is made; a step that fails afterwards undoes the earlier ones.
`remove` removes the worktree (git refuses while it has uncommitted changes) and then drops its
database and the test suite's `<db>_test` beside it; the branch stays for its PR. `prune` does the
same for every ticket worktree whose PR is merged, and also deletes its branch. Both find a
ticket's worktree wherever `git worktree list` shows it: an `ai-trainer-<n>` folder beside the
repo or in `.worktrees/`, or anywhere else by its `<area>/<n>-<slug>` branch (#880). Neither takes
the main checkout, and `prune` leaves a branch without a ticket number alone. `stack-owner` says
which checkout `make start` serves.
"""

import argparse
import errno
import fcntl
import json
import os
import re
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Protocol

import psycopg
from psycopg import sql
from sqlalchemy.engine import make_url

from ai_trainer.adapters.health import to_psycopg_dsn
from ai_trainer.settings import Settings

# `apply-ticket`'s own example, "start the stack with Docker Compose" →
# `start-stack-with-docker-compose`, leaves out only the articles.
_ARTICLES = frozenset({"a", "an", "the"})
_SLUG_WORDS = 5
_TICKET_BRANCH = re.compile(r"[^/]+/(?!\d{4}-\d{2}-\d{2})(\d+)-.+")  # not a dated docs/ branch

_SUITE_SUFFIX = "_test"
_LOOPBACK = frozenset({"localhost", "127.0.0.1", "::1"})
_NAME_BYTES = 63  # Postgres silently cuts a longer identifier


class WorktreeError(Exception):
    """A reason to stop, printed as is."""


class CommandError(WorktreeError):
    def __init__(self, args: Sequence[str], output: str, *, stdout: str = "") -> None:
        super().__init__(f"`{' '.join(args)}` failed: {output.strip()}")
        self.stdout = stdout


class DatabaseUnavailableError(WorktreeError):
    pass


class Run(Protocol):
    def __call__(
        self, args: Sequence[str], *, cwd: Path | None = None, env: Mapping[str, str] | None = None
    ) -> str: ...


class Databases(Protocol):
    def exists(self, name: str) -> bool: ...
    def create(self, name: str) -> None: ...
    def drop(self, name: str) -> None: ...


def subprocess_run(
    args: Sequence[str], *, cwd: Path | None = None, env: Mapping[str, str] | None = None
) -> str:
    """Runs a command and returns its stdout; `env` is added to this process's environment."""
    # Without this `uv sync` in the worktree would reuse the main checkout's virtualenv.
    full_env = {k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"} | dict(env or {})
    try:
        done = subprocess.run(
            list(args), cwd=cwd, env=full_env, capture_output=True, text=True, check=False
        )
    except FileNotFoundError:
        raise CommandError(args, f"{args[0]}: command not found") from None
    if done.returncode != 0:
        raise CommandError(args, done.stderr or done.stdout, stdout=done.stdout)
    return done.stdout


class PostgresDatabases:
    """Databases on the server the shared one lives on, reached through the shared one."""

    def __init__(self, shared_url: str) -> None:
        self._dsn = to_psycopg_dsn(shared_url)

    def _execute(self, statement: sql.SQL | sql.Composed, params: Sequence[str] = ()) -> bool:
        try:
            # CREATE/DROP DATABASE can't run inside a transaction block, hence autocommit.
            with psycopg.connect(self._dsn, autocommit=True, connect_timeout=5) as conn:
                cursor = conn.execute(statement, params)
                return cursor.description is not None and cursor.fetchone() is not None
        except psycopg.OperationalError as error:
            raise DatabaseUnavailableError(f"Postgres is not reachable: {error}") from None
        except psycopg.Error as error:
            raise WorktreeError(f"Postgres refused: {error}") from None

    def exists(self, name: str) -> bool:
        return self._execute(sql.SQL("SELECT 1 FROM pg_database WHERE datname = %s"), [name])

    def create(self, name: str) -> None:
        self._execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))

    def drop(self, name: str) -> None:
        self._execute(
            sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name))
        )


def branch_name(number: int, title: str, labels: Sequence[str]) -> str:
    """`<area>/<n>-<slug>`: the slug is the title without its `area:` prefix, lowercase
    kebab-case, at most five words (`apply-ticket` step 6)."""
    area = next((label.removeprefix("area:") for label in labels if label.startswith("area:")), "")
    if not area:
        raise WorktreeError(f"issue #{number} has no area: label")
    # A word is what spaces separate, so "sign-in" stays one word and "app's" becomes "apps".
    words = (
        re.sub(r"[^a-z0-9]+", "-", w.replace("'", "")).strip("-")
        for w in title.split(":", 1)[-1].lower().split()
    )
    kept = [word for word in words if word and word not in _ARTICLES][:_SLUG_WORDS]
    return f"{area}/{number}-{'-'.join(kept)}"


def worktree_database_url(base_url: str, number: int) -> str:
    base = make_url(base_url)
    return base.set(database=f"{base.database}_wt{number}").render_as_string(hide_password=False)


def suite_database_url(app_url: str) -> str:
    """The test suite's own database, beside the app's (ADR-0013, #878)."""
    app = make_url(app_url)
    return app.set(database=f"{app.database}{_SUITE_SUFFIX}").render_as_string(hide_password=False)


def undroppable_reason(url: str) -> str | None:
    """Why the suite's database at `url` must not be dropped, or None when it may be: only a
    `*_test` database on this machine ever is (ADR-0013, #878). Everything that could send the
    connection elsewhere counts, so check it before connecting."""
    parsed = make_url(url)
    name = parsed.database or ""
    redirects = [key for key in ("PGHOSTADDR", "PGSERVICE") if key in os.environ]
    if parsed.host not in _LOOPBACK:
        return f"host {parsed.host!r} is not a loopback address"
    if parsed.query:
        return "its URL has a query, which can redirect the connection"
    if redirects:
        return f"{redirects[0]} is set, which can redirect the connection"
    if not name.endswith(_SUITE_SUFFIX):
        return f"database {name!r} does not end in {_SUITE_SUFFIX}"
    if len(name.encode()) > _NAME_BYTES:
        return f"Postgres cuts the name {name!r} at {_NAME_BYTES} bytes, to another database's"
    return None


def worktree_env(env_text: str, database_url: str) -> str:
    """The main checkout's `.env` with only `DATABASE_URL` changed."""
    lines = env_text.splitlines()
    line = f"DATABASE_URL={database_url}"
    if any(old.startswith("DATABASE_URL=") for old in lines):
        lines = [line if old.startswith("DATABASE_URL=") else old for old in lines]
    else:
        lines.append(line)
    return "\n".join(lines) + "\n"


def _worktree_path(root: Path, number: int) -> Path:
    return root.parent / f"{root.name}-{number}"


def _ticket_path(root: Path, number: int, listing: str, *, nested: bool = False) -> Path:
    """Resolve one ticket across both layouts, including stale Git registrations."""
    sibling = _worktree_path(root, number)
    local = root / ".worktrees" / sibling.name
    if local.parent.is_symlink() or local.is_symlink() or sibling.is_symlink():
        raise WorktreeError(f"redirected worktree path for #{number}")
    present = [p for p in (local, sibling) if p.exists() or f"worktree {p}\n" in listing]
    if len(present) > 1:
        raise WorktreeError(f"conflicting worktrees for #{number}")
    return present[0] if present else local if nested else sibling


def codex(number: int, *, root: Path, run: Run, databases: Databases, base_url: str) -> int:
    """Resume without rewriting the checkout, or use ordinary creation with nested placement."""
    try:
        listing = run(["git", "worktree", "list", "--porcelain"])
        path = _ticket_path(root, number, listing, nested=True)
        for block in listing.split("\n\n"):
            if not block.startswith(f"worktree {path}\n"):
                continue
            branch = re.search(r"^branch refs/heads/([^\n]+)$", block, re.M)
            if not branch or not re.fullmatch(rf"[^/]+/{number}-.+", branch[1]):
                raise WorktreeError(f"unexpected branch for #{number}")
            env = path / ".env"
            url = worktree_database_url(base_url, number)
            if (
                env.is_symlink()
                or not env.is_file()
                or re.findall(r"^(?:export[ \t]+)?DATABASE_URL[ \t]*=(.*)$", env.read_text(), re.M)
                != [url]
            ):
                raise WorktreeError(f"invalid ticket environment for #{number}")
            if not databases.exists(make_url(url).database or ""):
                raise WorktreeError(f"missing ticket database for #{number}")
            print(f"worktree: {path} on {branch[1]} (resumed)")
            return 0
    except (OSError, WorktreeError) as error:
        print(f"worktree: {error}", file=sys.stderr)
        return 1
    return create(number, root=root, run=run, databases=databases, base_url=base_url, nested=True)


def _branch_exists_locally(run: Run, branch: str) -> bool:
    try:
        run(["git", "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"])
    except CommandError:
        return False
    return True


def _require_env(root: Path) -> None:
    env_file = root / ".env"
    if not env_file.is_file():
        raise WorktreeError(f"{env_file} is missing; copy .env.example to .env first")


def _preflight_issue_and_db(
    number: int, *, run: Run, databases: Databases, base_url: str
) -> tuple[str, str, str]:
    """Validate issue branch availability and database availability."""
    issue = json.loads(run(["gh", "issue", "view", str(number), "--json", "title,labels"]))
    branch = branch_name(number, issue["title"], [label["name"] for label in issue["labels"]])
    if _branch_exists_locally(run, branch):
        raise WorktreeError(f"branch {branch} already exists")
    if run(["git", "ls-remote", "--heads", "origin", branch]).strip():
        raise WorktreeError(f"branch {branch} already exists on origin")
    database_url = worktree_database_url(base_url, number)
    database = make_url(database_url).database or ""
    if databases.exists(database):
        raise WorktreeError(f"database {database} already exists")
    return branch, database_url, database


def _preflight(
    number: int, *, nested: bool, root: Path, run: Run, databases: Databases, base_url: str
) -> tuple[Path, str, str, str]:
    """Every reason not to start, checked before anything is made."""
    _require_env(root)
    listing = run(["git", "worktree", "list", "--porcelain"])
    path = _ticket_path(root, number, listing, nested=nested)
    if path.exists() or path.is_symlink():
        raise WorktreeError(f"{path} already exists")
    if f"worktree {path}\n" in listing:
        raise WorktreeError(f"git still lists {path} as a worktree; run `git worktree prune`")
    branch, database_url, database = _preflight_issue_and_db(
        number, run=run, databases=databases, base_url=base_url
    )
    return path, branch, database_url, database


def _rollback(undo: Sequence[Callable[[], object]]) -> None:
    for step in reversed(undo):
        try:
            step()
        except WorktreeError as undo_error:
            print(f"worktree: could not undo: {undo_error}", file=sys.stderr)


def _link_designs(root: Path, target: Path, undo: list[Callable[[], object]]) -> None:
    """Symlink the main checkout's `.designs/` archive into the worktree when present (ADR-0019)."""
    source = root / ".designs"
    link = target / ".designs"
    if not source.is_dir() or link.exists() or link.is_symlink():
        return
    link.symlink_to(source)
    undo.append(lambda: link.unlink(missing_ok=True))


def _designs_link(root: Path, path: Path) -> Path | None:
    """The `.designs` link `_link_designs` made in `path`, or None. An older branch's ignore rule
    misses it, so git reports it as untracked and refuses to remove the worktree (#880)."""
    link = path / ".designs"
    if link.is_symlink() and link.resolve() == (root / ".designs").resolve():
        return link
    return None


def _remove_worktree(root: Path, path: Path, run: Run) -> None:
    """`git worktree remove`, without our `.designs` link in its way; the link comes back when git
    refuses for another reason."""
    link = _designs_link(root, path)
    target = link.readlink() if link else None
    if link:
        link.unlink()
    try:
        run(["git", "worktree", "remove", str(path)])
    except WorktreeError:
        if link and target:
            link.symlink_to(target)
        raise


def _setup_env_and_db(
    *,
    root: Path,
    target: Path,
    database_url: str,
    database: str,
    run: Run,
    databases: Databases,
    undo: list[Callable[[], object]],
    restore_env: bool = False,
) -> None:
    env_path = target / ".env"
    previous_env = env_path.read_text() if restore_env and env_path.is_file() else None
    env_path.write_text(worktree_env((root / ".env").read_text(), database_url))
    if restore_env:
        undo.append(
            lambda: (
                env_path.write_text(previous_env)
                if previous_env is not None
                else env_path.unlink(missing_ok=True)
            )
        )
    _link_designs(root, target, undo)
    databases.create(database)
    undo.append(lambda: databases.drop(database))
    run(["uv", "sync"], cwd=target)
    run(["uv", "run", "alembic", "upgrade", "head"], cwd=target, env={"DATABASE_URL": database_url})


def create(
    number: int, *, nested: bool = False, root: Path, run: Run, databases: Databases, base_url: str
) -> int:
    try:
        path, branch, database_url, database = _preflight(
            number, nested=nested, root=root, run=run, databases=databases, base_url=base_url
        )
    except WorktreeError as error:
        print(f"worktree: {error}; nothing was created", file=sys.stderr)
        return 1

    undo: list[Callable[[], object]] = []
    try:
        run(["git", "fetch", "origin", "main"])
        # A failing `git worktree add -b` may already have made the branch.
        undo.append(
            lambda: _branch_exists_locally(run, branch) and run(["git", "branch", "-D", branch])
        )
        run(["git", "worktree", "add", "-b", branch, str(path), "origin/main"])
        undo.append(lambda: run(["git", "worktree", "remove", "--force", str(path)]))
        _setup_env_and_db(
            root=root,
            target=path,
            database_url=database_url,
            database=database,
            run=run,
            databases=databases,
            undo=undo,
        )
    except (WorktreeError, OSError) as error:
        print(f"worktree: {error}; undoing what was made", file=sys.stderr)
        _rollback(undo)
        return 1

    print(f"worktree: {path} on {branch}, database {database} at head")
    return 0


def _current_ref(run: Run, here: Path) -> tuple[str, bool]:
    """`(ref, detached)` for `here` before switching branches, so rollback can restore it."""
    try:
        branch = run(["git", "symbolic-ref", "--quiet", "--short", "HEAD"], cwd=here).strip()
    except CommandError:
        return run(["git", "rev-parse", "HEAD"], cwd=here).strip(), True
    return branch, False


def init(
    number: int, *, root: Path, here: Path, run: Run, databases: Databases, base_url: str
) -> int:
    """Initialize an existing linked worktree (e.g. Antigravity's New Worktree mode) for `#n`."""
    try:
        if here.resolve() == root.resolve():
            raise WorktreeError(
                "run this inside an Antigravity worktree, not the main checkout; "
                "use `make worktree issue=<n>` from main"
            )
        if run(["git", "status", "--porcelain"], cwd=here).strip():
            raise WorktreeError(f"{here} has uncommitted changes")
        _require_env(root)
        branch, database_url, database = _preflight_issue_and_db(
            number, run=run, databases=databases, base_url=base_url
        )
        prev_ref, detached = _current_ref(run, here)
    except WorktreeError as error:
        print(f"worktree: {error}; nothing was created", file=sys.stderr)
        return 1

    restore_cmd = (
        ["git", "switch", "--detach", prev_ref] if detached else ["git", "switch", prev_ref]
    )
    undo: list[Callable[[], object]] = []
    try:
        run(["git", "fetch", "origin", "main"], cwd=here)
        undo.append(
            lambda: (
                _branch_exists_locally(run, branch)
                and run(["git", "branch", "-D", branch], cwd=here)
            )
        )
        run(["git", "switch", "-c", branch, "origin/main"], cwd=here)
        undo.append(lambda: run(restore_cmd, cwd=here))
        _setup_env_and_db(
            root=root,
            target=here,
            database_url=database_url,
            database=database,
            run=run,
            databases=databases,
            undo=undo,
            restore_env=True,
        )
    except (WorktreeError, OSError) as error:
        print(f"worktree: {error}; undoing what was made", file=sys.stderr)
        _rollback(undo)
        return 1

    print(f"worktree: {here} on {branch}, database {database} at head")
    return 0


def _drop_databases(number: int, *, databases: Databases, base_url: str) -> str:
    """Drops a worktree's database, then its suite's when that one may be dropped; returns what
    was dropped, for the closing line."""
    url = worktree_database_url(base_url, number)
    suite_url = suite_database_url(url)
    database, suite = (make_url(each).database or "" for each in (url, suite_url))
    databases.drop(database)
    reason = undroppable_reason(suite_url)
    if not reason:
        try:
            databases.drop(suite)
        except WorktreeError as error:
            # The worktree is already gone, so no rerun would get here: finish and name what stays.
            reason = str(error)
    if reason:
        print(f"worktree: kept {suite}: {reason}", file=sys.stderr)
        return database
    return f"{database} and {suite}"


@dataclass(frozen=True)
class _Checkout:
    number: int
    path: Path
    branch: str  # empty on a detached HEAD
    gone: bool  # the folder is no longer there
    managed: bool  # found by its folder name, where `make worktree` puts it


def _ticket_checkouts(root: Path, listing: str) -> list[_Checkout]:
    """Every linked worktree that belongs to a ticket: by its folder's name where `make worktree`
    puts them, anywhere else by its branch. Never the main checkout."""
    pattern = re.compile(rf"{re.escape(root.name)}-(\d+)")
    found = []
    for block in listing.split("\n\n"):
        fields = dict(line.partition(" ")[::2] for line in block.splitlines())
        path = Path(fields.get("worktree", ""))
        if "worktree" not in fields or path.resolve() == root.resolve():
            continue
        branch = fields.get("branch", "").removeprefix("refs/heads/")
        managed = path.parent in (root.parent, root / ".worktrees")
        match = (pattern.fullmatch(path.name) if managed else None) or _TICKET_BRANCH.fullmatch(
            branch
        )
        if not match:
            continue
        number = int(match[1])
        # git never marks a locked entry prunable, even with its folder deleted.
        gone = "prunable" in fields or ("locked" in fields and not path.is_dir())
        found.append(_Checkout(number, path, branch, gone, managed=match.re is pattern))
    return found


def remove(number: int, *, root: Path, run: Run, databases: Databases, base_url: str) -> int:
    try:
        listing = run(["git", "worktree", "list", "--porcelain"])
        path = _ticket_path(root, number, listing)
        found = [c for c in _ticket_checkouts(root, listing) if c.number == number]
        claims = [c.path for c in found if not c.gone] or [c.path for c in found]
        if len(claims) > 1:
            raise WorktreeError(f"conflicting worktrees for #{number}")
        path = claims[0] if claims else path
        _remove_worktree(root, path, run)
        dropped = _drop_databases(number, databases=databases, base_url=base_url)
    except (WorktreeError, OSError) as error:
        print(f"worktree: {error}", file=sys.stderr)
        return 1
    print(f"worktree: removed {path} and dropped {dropped}; the branch stays")
    return 0


_PR_FIELDS = "number,state,headRefName,headRefOid"
_WORKING_DIR = '{{index .Config.Labels "com.docker.compose.project.working_dir"}}'


def _served_checkout(run: Run) -> str | None:
    """The checkout the running `make start` app serves, `unknown` when its compose label is
    missing, or None when no app container runs."""
    try:
        state = run(
            [
                "docker",
                "inspect",
                "ai-trainer-app-1",
                "--format",
                f"{{{{.State.Running}}}} {_WORKING_DIR}",
            ]
        )
    except CommandError:
        return None
    running, _, served = state.strip().partition(" ")
    if running != "true":
        return None
    return served if served and served != "<no value>" else "unknown"


def _keep_reason(
    root: Path,
    path: Path,
    branch: str,
    prs: Sequence[Mapping[str, str]],
    served: str | None,
    *,
    run: Run,
) -> str | None:
    """Why a ticket worktree stays, or None when it can go: its PR is merged, the merged head is
    still the branch tip, nothing is uncommitted and `make start` doesn't serve it."""
    merged = next((pr for pr in prs if pr["state"] == "MERGED"), None)
    if merged is None:
        return f"PR #{prs[0]['number']} is {prs[0]['state']}" if prs else "no PR"
    if served is not None and served != "unknown" and Path(served).resolve() == path.resolve():
        return f"PR #{merged['number']} merged, but `make start` serves it; run `make stop` first"
    changes = run(["git", "status", "--porcelain"], cwd=path).splitlines()
    if _designs_link(root, path):
        changes = [change for change in changes if change != "?? .designs"]
    if changes:
        return f"PR #{merged['number']} merged, but it has uncommitted changes"
    if run(["git", "rev-parse", f"refs/heads/{branch}"]).strip() != merged["headRefOid"]:
        return f"PR #{merged['number']} merged, but {branch} has commits after it"
    return None


def _why_kept(
    root: Path,
    checkout: _Checkout,
    prs: Sequence[Mapping[str, str]],
    served: str | None,
    *,
    run: Run,
) -> str | None:
    """`_keep_reason`, after the cases where there is nothing to ask git about."""
    if not _TICKET_BRANCH.fullmatch(checkout.branch):
        return f"its branch {checkout.branch} has no ticket number"
    if checkout.gone:
        return "its folder is gone; see `git worktree list`"
    return _keep_reason(root, checkout.path, checkout.branch, prs, served, run=run)


def _remove_merged(
    checkout: _Checkout,
    holder: Path | None,
    *,
    root: Path,
    run: Run,
    databases: Databases,
    base_url: str,
) -> str:
    """Removes a merged worktree and its branch, and its databases unless `holder`, another
    worktree of the ticket, still uses them; returns the closing line."""
    database = make_url(worktree_database_url(base_url, checkout.number)).database or ""
    databases.exists(database)  # fails fast while Postgres is down, before git changes
    _remove_worktree(root, checkout.path, run)
    dropped = ""
    if holder is None:
        dropped = _drop_databases(checkout.number, databases=databases, base_url=base_url)
    run(["git", "branch", "-D", checkout.branch])
    if holder is None:
        return f"removed {checkout.path}, {dropped}, {checkout.branch}"
    return (
        f"removed {checkout.path}, {checkout.branch}; "
        f"kept {database} and its test database: {holder} holds them"
    )


def prune(*, root: Path, run: Run, databases: Databases, base_url: str) -> int:
    """Removes every ticket worktree whose PR is merged, with its databases and branch."""
    try:
        listing = run(["git", "worktree", "list", "--porcelain"])
        claims = _ticket_checkouts(root, listing)
        for claim in claims:
            if claim.managed and claim.branch:
                _ticket_path(root, claim.number, listing)  # refuses a redirected or doubled one
        listed = json.loads(
            run(["gh", "pr", "list", "--state", "all", "--limit", "5000", "--json", _PR_FIELDS])
        )
    except WorktreeError as error:
        print(
            f"worktree: can't list PRs or ticket worktrees: {error}; nothing was removed",
            file=sys.stderr,
        )
        return 1
    prs_by_branch: dict[str, list[dict[str, str]]] = {}
    for pr in listed:
        prs_by_branch.setdefault(pr["headRefName"], []).append(pr)
    served = _served_checkout(run)
    failed = False
    for checkout in list(claims):
        number, path = checkout.number, checkout.path
        if not checkout.branch:  # silent while detached, as during a rebase
            continue
        try:
            prs = prs_by_branch.get(checkout.branch, [])
            reason = _why_kept(root, checkout, prs, served, run=run)
            if reason is not None:
                print(f"worktree: #{number}: {reason}, kept")
                continue
            holder = next(
                (c.path for c in claims if c.number == number and c.path != path and not c.gone),
                None,
            )
            done = _remove_merged(
                checkout, holder, root=root, run=run, databases=databases, base_url=base_url
            )
        except (WorktreeError, OSError) as error:
            print(f"worktree: #{number}: {error}", file=sys.stderr)
            failed = True
            continue
        claims.remove(checkout)
        print(f"worktree: #{number}: PR merged; {done}")
    return 1 if failed else 0


def current_checkout(run: Run) -> Path:
    """The current checkout's root (main checkout or linked worktree)."""
    return Path(run(["git", "rev-parse", "--show-toplevel"]).strip())


def stack_owner(*, run: Run) -> int:
    """Prints `none`, `self` or `other <path>` for the checkout `make start` serves; 3 on other."""
    here = current_checkout(run)
    served = _served_checkout(run)
    if served is None:
        print("none")
        return 0
    if served != "unknown" and Path(served).resolve() == here.resolve():
        print("self")
        return 0
    print(f"other {served}")
    return 3


def main_checkout(run: Run) -> Path:
    """The main checkout's root, also when called from inside a worktree."""
    common = run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"])
    return Path(common.strip()).parent


def shared_database_url(root: Path) -> str:
    """The main checkout's database, also when called from inside a worktree."""
    return str(Settings(_env_file=root / ".env").database_url)


@dataclass(frozen=True)
class ReviewRequest:
    checkout: str
    session: str
    studio_port: int | None
    owner_pid: int | None = field(default=None, compare=False)


@dataclass
class ReviewState:
    owner: ReviewRequest | None = None
    waiters: list[ReviewRequest] = field(default_factory=list)

    def validate(self, request: ReviewRequest) -> None:
        for entry in [self.owner, *self.waiters]:
            if entry is None or (entry.checkout, entry.session) != (
                request.checkout,
                request.session,
            ):
                continue
            if entry != request:
                raise WorktreeError("review session already requested different resources")
            if request.owner_pid is not None and entry.owner_pid != request.owner_pid:
                raise WorktreeError(
                    "review session already requested with a different controller PID"
                )


class ReviewPausedError(WorktreeError):
    """An occupied or unverified abandoned reservation keeps the queue paused."""

    def __init__(self, position: int, diagnostic: str) -> None:
        super().__init__(diagnostic)
        self.position = position


def _write_review_json(path: Path, value: object) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value))
    temporary.replace(path)


def _review_record(request: ReviewRequest) -> dict[str, object]:
    # Old clients unpack the exact queue record into their three-field dataclass.
    return {
        "checkout": request.checkout,
        "session": request.session,
        "studio_port": request.studio_port,
    }


class ReviewQueue:
    """One persistent, process-safe FIFO for shared live review resources."""

    def __init__(self, directory: Path, available: Callable[[ReviewRequest], bool]) -> None:
        self.directory = directory
        self.available = available

    @contextmanager
    def transaction(self) -> Iterator[ReviewState]:
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.directory / "queue.json"
        with (self.directory / "queue.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            state = self.read(path)
            before = self.controllers(state)
            yield state
            # The old queue schema stays intact. Preserve both sets of controller
            # identities until the queue commit, so interruption between writes
            # cannot discard the PID of a still-reserved entry.
            after = self.controllers(state)
            metadata = path.with_name("queue.pids.json")
            combined = {entry: entry for entry in [*before, *after]}
            _write_review_json(metadata, [asdict(entry) for entry in combined.values()])
            _write_review_json(
                path,
                {
                    "owner": _review_record(state.owner) if state.owner else None,
                    "waiters": [_review_record(entry) for entry in state.waiters],
                },
            )
            _write_review_json(metadata, [asdict(entry) for entry in after])

    @staticmethod
    def controllers(state: ReviewState) -> list[ReviewRequest]:
        return [
            entry
            for entry in [state.owner, *state.waiters]
            if entry is not None and entry.owner_pid is not None
        ]

    @staticmethod
    def read(path: Path) -> ReviewState:
        if not path.exists():
            return ReviewState()
        try:
            raw = json.loads(path.read_text())
            metadata_path = path.with_name("queue.pids.json")
            metadata = json.loads(metadata_path.read_text()) if metadata_path.exists() else []
            controllers = {
                entry: entry.owner_pid for entry in (ReviewRequest(**item) for item in metadata)
            }

            def decode(request: ReviewRequest) -> ReviewRequest:
                return replace(request, owner_pid=controllers.get(request, request.owner_pid))

            owner = decode(ReviewRequest(**raw["owner"])) if raw["owner"] is not None else None
            return ReviewState(owner, [decode(ReviewRequest(**item)) for item in raw["waiters"]])
        except (ValueError, KeyError, TypeError) as error:
            raise WorktreeError(
                "invalid review queue state; check ownership before recovery"
            ) from error

    def _verify_recovery_resources(self, request: ReviewRequest, diagnostic: str) -> None:
        try:
            free = self.available(request)
        except (WorktreeError, OSError) as error:
            raise WorktreeError(diagnostic) from error
        if not free:
            raise WorktreeError(diagnostic)

    def can_recover_owner(self, state: ReviewState, successor: ReviewRequest | None) -> bool:
        owner = state.owner
        if owner is None or owner.owner_pid is None:
            return False
        if not review_process_dead(owner.owner_pid):
            return False
        diagnostic = f"cannot recover review reservation {owner.session}"
        self._verify_recovery_resources(owner, f"{diagnostic}; verify service ownership")
        if successor is None:
            return False
        # Only the FIFO head can finish recovery, and the dead owner stays recorded
        # until both the original and successor resources are confirmed free.
        self._verify_recovery_resources(
            successor, f"{diagnostic}; verify successor service ownership"
        )
        return True

    def request(self, request: ReviewRequest, *, enqueue: bool = True) -> int:
        """Return zero for owner or the waiter's one-based FIFO position."""
        with self.transaction() as state:
            state.validate(request)
            if state.owner == request:
                return 0
            if request not in state.waiters:
                if not enqueue:
                    return -1
                state.waiters.append(request)
            position = state.waiters.index(request) + 1
            pause = None
            recovered = False
            try:
                recovered = self.can_recover_owner(state, request if position == 1 else None)
            except WorktreeError as error:
                pause = ReviewPausedError(position, str(error))
            if recovered or (state.owner is None and position == 1 and self.available(request)):
                state.owner = state.waiters.pop(0)
                return 0
        # Commit the waiter's position before surfacing a recoverable pause.
        if pause is not None:
            raise pause
        return position

    def check(self, request: ReviewRequest) -> None:
        with self.transaction() as state:
            if state.owner != request:
                raise WorktreeError("review reservation belongs to another owner")
            if not self.available(request):
                raise WorktreeError("review resources occupied; do not start")

    def cancel(self, request: ReviewRequest) -> None:
        with self.transaction() as state:
            state.validate(request)
            if request in state.waiters:
                state.waiters.remove(request)

    def release(self, request: ReviewRequest) -> None:
        with self.transaction() as state:
            if state.owner != request:
                raise WorktreeError("review reservation belongs to another owner")
            if not self.available(request):
                raise WorktreeError("review resources occupied; cannot verify release")
            state.owner = None

    def acquire(self, request: ReviewRequest) -> None:
        previous = -1
        previous_diagnostic = None
        enqueue = True
        try:
            while True:
                diagnostic = None
                try:
                    position = self.request(request, enqueue=enqueue)
                except ReviewPausedError as error:
                    position, diagnostic = error.position, str(error)
                if position <= 0:
                    break
                if position != previous:
                    print(f"review queue position: {position}", flush=True)
                    previous = position
                if diagnostic is not None and diagnostic != previous_diagnostic:
                    print(f"review queue paused: {diagnostic}", flush=True)
                previous_diagnostic = diagnostic
                enqueue = False
                time.sleep(1)
            if position < 0:
                raise WorktreeError("review queue request cancelled")
            print("review queue acquired", flush=True)
        except KeyboardInterrupt, WorktreeError, OSError:
            self.cancel(request)
            raise


def review_process_dead(pid: int) -> bool:
    if type(pid) is not int or pid <= 0:
        raise WorktreeError("invalid review owner PID; verify ownership")
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except (OSError, OverflowError) as error:
        raise WorktreeError("cannot verify review owner liveness") from error
    return False


def _review_bind_free(family: socket.AddressFamily, host: str, port: int) -> bool:
    # Binding catches listeners even when they aren't accepting connections.
    try:
        with socket.socket(family, socket.SOCK_STREAM) as probe:
            probe.bind((host, port))
    except OSError as error:
        if error.errno == errno.EADDRINUSE:
            return False
        if family == socket.AF_INET6 and error.errno in (errno.EAFNOSUPPORT, errno.EPROTONOSUPPORT):
            return True
        raise
    return True


def review_port_free(port: int) -> bool:
    return _review_bind_free(socket.AF_INET, "0.0.0.0", port) and (
        not socket.has_ipv6 or _review_bind_free(socket.AF_INET6, "::", port)
    )


def review_resources_free(
    request: ReviewRequest, *, run: Run, probe_checkout: Path | None = None
) -> bool:
    try:
        # Docker failures are ambiguous unless inspect explicitly declares the app absent.
        running = run(["docker", "inspect", "ai-trainer-app-1", "--format", "{{.State.Running}}"])
    except CommandError as error:
        if "No such object: ai-trainer-app-1" not in str(error):
            raise
        running = "false"
    if running.strip() != "false":
        return False
    try:
        # The shared stack can be inspected from the requesting checkout even
        # when the reserved owner's checkout was pruned after a crash.
        stack = run(["make", "-s", "stack-owner"], cwd=probe_checkout or Path(request.checkout))
    except CommandError as error:
        # The external app can start after inspect. Preserve the FIFO position when
        # stack-owner explicitly reports the other checkout despite make's nonzero exit.
        if error.stdout.strip().startswith("other "):
            return False
        raise
    if stack.strip() != "none":
        return False
    return review_port_free(8000) and (
        request.studio_port is None or review_port_free(request.studio_port)
    )


class ReviewTerminated(KeyboardInterrupt):
    """Ordinary SIGTERM during acquisition."""


def _review_terminate(signum: int, frame: object) -> None:
    raise ReviewTerminated


def _acquire_review(queue: ReviewQueue, request: ReviewRequest) -> None:
    previous = signal.signal(signal.SIGTERM, _review_terminate)
    try:
        queue.acquire(request)
    finally:
        signal.signal(signal.SIGTERM, previous)


def review_queue_main(argv: Sequence[str], *, run: Run) -> int:
    parser = argparse.ArgumentParser(description="Reserve shared live review resources")
    parser.add_argument("action", choices=["acquire", "check", "cancel", "release"])
    parser.add_argument("session")
    parser.add_argument("--studio-port", type=int)
    parser.add_argument("--owner-pid", type=int)
    args = parser.parse_args(argv)
    if args.owner_pid is not None and (args.action != "acquire" or args.owner_pid <= 0):
        parser.error("--owner-pid requires acquire and a positive controller PID")
    if not args.session.strip():
        parser.error("session must be nonempty")
    if args.studio_port is not None and (
        not 1 <= args.studio_port <= 65535 or args.studio_port == 8000
    ):
        parser.error("Studio port must be a distinct TCP port")
    try:
        checkout = current_checkout(run).resolve()
        directory = Path(
            run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"]).strip()
        )
        request = ReviewRequest(str(checkout), args.session, args.studio_port, args.owner_pid)
        queue = ReviewQueue(
            directory / "review-queue",
            lambda item: review_resources_free(item, run=run, probe_checkout=checkout),
        )
        if args.action == "acquire":
            _acquire_review(queue, request)
        else:
            action: Callable[[ReviewRequest], None] = getattr(queue, args.action)
            action(request)
    except ReviewTerminated:
        return 143
    except KeyboardInterrupt:
        return 130
    except (WorktreeError, OSError) as error:
        print(f"review queue: {error}", file=sys.stderr)
        return 1
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments[:1] == ["review-queue"]:
        return review_queue_main(arguments[1:], run=subprocess_run)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command", choices=["create", "codex", "init", "remove", "prune", "stack-owner"]
    )
    parser.add_argument("issue", type=int, nargs="?")
    args = parser.parse_args(argv)
    per_issue = args.command in ("create", "codex", "init", "remove")
    if per_issue and args.issue is None:
        parser.error(f"{args.command} needs an issue number")
    if not per_issue and args.issue is not None:
        parser.error(f"{args.command} takes no issue number")
    if args.command == "stack-owner":
        return stack_owner(run=subprocess_run)
    root = main_checkout(subprocess_run)
    base_url = shared_database_url(root)
    databases = PostgresDatabases(base_url)
    if args.command == "prune":
        return prune(root=root, run=subprocess_run, databases=databases, base_url=base_url)
    if args.command == "init":
        return init(
            args.issue,
            root=root,
            here=current_checkout(subprocess_run),
            run=subprocess_run,
            databases=databases,
            base_url=base_url,
        )
    if args.command == "codex":
        return codex(
            args.issue, root=root, run=subprocess_run, databases=databases, base_url=base_url
        )
    action = create if args.command == "create" else remove
    return action(args.issue, root=root, run=subprocess_run, databases=databases, base_url=base_url)


if __name__ == "__main__":
    sys.exit(main())  # pragma: no cover -- only runs via direct script execution, not import
