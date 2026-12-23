"""Helpers of the two-worktree Codex review pilot (#776, ADR-0035 *Pilot check*).

`running_pilot` makes two disposable worktrees with their own databases, hands a `Pilot` to
`test_codex_review_pilot.py` and removes them again, after a failure too. It touches only what it
can prove it made: worktrees 990001 and 990002, their branches and databases, the processes it
started, and the containers Compose labels with one of those two checkouts. The shared PostgreSQL
container is only ever read.

Sessions stay in memory. `Evidence` accepts nothing but check names, results, times, counts,
commit hashes and digests, so a cookie, DSN or path cannot reach the disk through it.
"""

import asyncio
import io
import json
import os
import re
import shutil
import signal
import subprocess
import threading
import time
from collections.abc import Callable, Coroutine, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
from subprocess import DEVNULL, PIPE, STDOUT, Popen, TimeoutExpired
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from dotenv import dotenv_values
from pydantic import PostgresDsn
from sqlalchemy import select, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.clock import UtcClock
from ai_trainer.adapters.db import build_engine, build_session_factory
from ai_trainer.adapters.orm import SessionOrm, UserOrm
from ai_trainer.settings import Settings
from ai_trainer.web.auth import SESSION_COOKIE_NAME
from scripts import codex_review_browser as review
from scripts import dev_session, worktree
from scripts import seed_acceptance_history as seed

REPO_ROOT = Path(__file__).resolve().parents[2]
EVIDENCE_ROOT = REPO_ROOT / ".acceptance" / "776" / "pilot"
POSTGRES = f"{review.PROJECT}-db-1"

READY_SECONDS = 900.0  # an image build, the migration and the first page
END_SECONDS = 240.0  # stopping the stack, then closed connections leaving :8000
STEP_SECONDS = 120.0
WAITING_SECONDS = 10.0  # ten polls of the review queue
ATTENDED_SECONDS = 3600.0

# The services that stay up. A snapshot taken before they all run would change by itself.
LONG_RUNNING = {"app", "ingest", "storage"}
HEADING = ">History</h1>"
FIXED_HEADING = "History after the pilot fix"
_HISTORY_TEMPLATE = "src/ai_trainer/web/templates/partials/history/index.html"


class PilotError(AssertionError):
    """A failed check. Its message never holds a page, a session or a database URL."""


# --- What the pilot makes ----------------------------------------------------------------------


@dataclass(frozen=True)
class Disposable:
    number: int
    title: str
    marker: str
    path: Path
    url: str = field(repr=False)

    @property
    def branch(self) -> str:
        return worktree.branch_name(self.number, self.title, ["area:e2e"])

    @property
    def databases(self) -> tuple[str, str]:
        """Its own database and the test suite's beside it."""
        urls = (self.url, worktree.suite_database_url(self.url))
        app, suite = (make_url(url).database or "" for url in urls)
        return app, suite


def disposables(root: Path, base_url: str) -> tuple[Disposable, Disposable]:
    def disposable(number: int, title: str, marker: str) -> Disposable:
        path = root.parent / f"{root.name}-{number}"
        url = worktree.worktree_database_url(base_url, number)
        return Disposable(number, title, marker, path, url)

    return (
        disposable(990001, "codex pilot alpha", "Pilot alpha deadlift"),
        disposable(990002, "codex pilot beta", "Pilot beta row"),
    )


def base_database_url(root: Path) -> str:
    """The shared database's URL from the main checkout's file. pytest rewrites `DATABASE_URL` in
    the environment, which `worktree.shared_database_url` would read first."""
    url = dotenv_values(root / ".env").get("DATABASE_URL")
    if not url:
        raise PilotError("the main checkout's .env has no DATABASE_URL")
    return url


def offline_run(run: worktree.Run, revision: str, titles: Mapping[int, str]) -> worktree.Run:
    """`scripts.worktree.create` without GitHub: the issue is answered here, and the branch starts
    at `revision`, this ticket's commit, instead of at `origin/main`."""

    def wrapped(
        args: Sequence[str], *, cwd: Path | None = None, env: Mapping[str, str] | None = None
    ) -> str:
        command = list(args)
        if command[:3] == ["gh", "issue", "view"]:
            title = f"e2e: {titles[int(command[3])]}"
            return json.dumps({"title": title, "labels": [{"name": "area:e2e"}]})
        if command[:2] in (["git", "fetch"], ["git", "ls-remote"]):
            return ""
        return run(
            [revision if part == "origin/main" else part for part in command], cwd=cwd, env=env
        )

    return wrapped


def checkout_env(environ: Mapping[str, str]) -> dict[str, str]:
    """The environment for a process that must read its own checkout's `.env`: without pytest's
    settings, this checkout's virtualenv and anything that redirects Compose, make or libpq."""
    settings = {name.upper() for name in Settings.model_fields}
    dropped = {
        "VIRTUAL_ENV",
        "PYTHONPATH",
        "AI_TRAINER_APP_DATABASE_URL",
        "AI_TRAINER_REVIEW_ID",
        "MAKEFLAGS",
        "MAKELEVEL",
        "MFLAGS",
    }
    return {
        name: value
        for name, value in environ.items()
        if name.upper() not in settings
        and name not in dropped
        and not name.startswith(("COMPOSE_", "PYTEST_", "PG", "CODEX_PILOT"))
    }


# --- Sanitized evidence ------------------------------------------------------------------------

type Fact = str | int | list[str]
_DIGEST = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_NAME = re.compile(r"[a-z0-9 -]+")


def _safe(fact: object) -> bool:
    if isinstance(fact, list):
        return all(isinstance(item, str) and _safe(item) for item in fact)
    return isinstance(fact, int) or (isinstance(fact, str) and bool(_DIGEST.fullmatch(fact)))


class Evidence:
    """One JSON file per run, rewritten after every check."""

    def __init__(self, directory: Path, revision: str, now: Callable[[], datetime]) -> None:
        self.directory = directory
        self.revision = revision
        self.now = now
        self.checks: list[dict[str, object]] = []

    def record(self, name: str, result: str, facts: Mapping[str, Fact]) -> None:
        if not _NAME.fullmatch(name) or not all(
            _NAME.fullmatch(key) and _safe(value) for key, value in facts.items()
        ):
            raise PilotError("evidence may hold only check names, counts, hashes and digests")
        at = self.now().isoformat(timespec="seconds")
        self.checks.append({"check": name, "result": result, "at": at, **facts})
        self.directory.mkdir(parents=True, exist_ok=True)
        summary = {"revision": self.revision, "checks": self.checks}
        (self.directory / "evidence.json").write_text(json.dumps(summary, indent=2) + "\n")
        print(f"pilot: {result} {name}", flush=True)


# --- Processes ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class Process:
    pid: int
    parent: int
    group: int
    started: str  # with the PID, tells a process from a later one that reuses its PID
    command: str = field(repr=False)


def process_table(run: worktree.Run) -> dict[int, Process]:
    rows = run(
        ["ps", "-axww", "-o", "pid=,ppid=,pgid=,lstart=,command="], env={"LC_ALL": "C"}
    ).splitlines()
    table = {}
    for row in rows:
        pid, parent, group, *started = row.split(None, 8)
        command = started.pop() if len(started) == 6 else ""
        table[int(pid)] = Process(int(pid), int(parent), int(group), " ".join(started), command)
    return table


def descendants(table: Mapping[int, Process], pid: int) -> list[Process]:
    found, parents = [], [pid]
    while parents:
        children = [process for process in table.values() if process.parent in parents]
        found.extend(children)
        parents = [child.pid for child in children]
    return found


def survivors(recorded: Sequence[Process], table: Mapping[int, Process]) -> list[Process]:
    return [
        process
        for process in recorded
        if process.pid in table and table[process.pid].started == process.started
    ]


def stack_processes(table: Mapping[int, Process], controller: int) -> list[Process]:
    """The process group of the `make start` this controller launched, which outlives it."""
    leaders = [
        process.pid
        for process in table.values()
        if process.parent == controller
        and process.group == process.pid
        and re.search(r"(^|/)make start$", process.command)
    ]
    return [process for process in table.values() if process.group in leaders]


def profiles(processes: Sequence[Process]) -> set[str]:
    """The browser profile folders, which hold the cookies."""
    return {
        match[1]
        for process in processes
        if (match := re.search(r"--user-data-dir=(\S+)", process.command))
    }


# --- The controller, as a user runs it ---------------------------------------------------------


class Controller:
    """One `scripts.codex_review_browser` process with its output read line by line.

    It leads its own session, so Ctrl-C in the pilot's terminal reaches only the pilot, which then
    ends each controller in order."""

    def __init__(
        self, target: Disposable, *, env: Mapping[str, str], command: Sequence[str] | None = None
    ) -> None:
        self.target = target
        self.process = Popen(
            command
            or [str(target.path / ".venv/bin/python"), "-m", "scripts.codex_review_browser"],
            cwd=target.path,
            env={**env, "PYTHONUNBUFFERED": "1"},
            stdin=PIPE,
            stdout=PIPE,
            stderr=STDOUT,
            text=True,
            start_new_session=True,
        )
        self.lines: list[str] = []
        self._changed = threading.Condition()
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()

    def _read(self) -> None:
        assert self.process.stdout is not None
        for line in self.process.stdout:
            with self._changed:
                self.lines.append(line.rstrip("\n"))
                self._changed.notify_all()
        with self._changed:
            self._changed.notify_all()

    @property
    def running(self) -> bool:
        return self.process.poll() is None

    @property
    def session(self) -> str:
        """The reservation ID, which is no login session."""
        return self.expect("Review reservation ").removeprefix("Review reservation ")

    def mark(self) -> int:
        """Where the output is now, for an `expect` that must not match an earlier line."""
        return len(self.lines)

    def printed(self, prefix: str, *, after: int = 0) -> str | None:
        return next((line for line in self.lines[after:] if line.startswith(prefix)), None)

    def expect(self, prefix: str, *, timeout: float = STEP_SECONDS, after: int = 0) -> str:
        with self._changed:
            self._changed.wait_for(
                lambda: self.printed(prefix, after=after) or not self._reader.is_alive(), timeout
            )
            line = self.printed(prefix, after=after)
        if line is None:
            # The controller keeps credentials out of what it prints.
            printed = "\n  ".join(self.lines[-12:])
            raise PilotError(f"no line starting with {prefix!r}; the last ones:\n  {printed}")
        return line

    def check_no_failure(self, *, after: int) -> None:
        """A command that failed also blocks the approval, whatever it failed on."""
        if self.printed("Command failed:", after=after):
            raise PilotError("a review command failed")

    def send(self, command: str) -> None:
        assert self.process.stdin is not None
        self.process.stdin.write(command + "\n")
        self.process.stdin.flush()

    def signal(self, number: int) -> None:
        self.process.send_signal(number)

    def finish(self, *, expected: int | None = None, timeout: float = END_SECONDS) -> int:
        try:
            code = self.process.wait(timeout)
        except TimeoutExpired:
            raise PilotError("the review controller did not end in time") from None
        self._reader.join(STEP_SECONDS)
        for pipe in (self.process.stdin, self.process.stdout):
            assert pipe is not None
            with suppress(BrokenPipeError):
                pipe.close()
        if expected is not None and code != expected:
            raise PilotError(f"the review controller ended with {code}, not {expected}")
        return code


# --- Checks on what a page, a container or a round shows ---------------------------------------


def fetch_history(session: str | None) -> tuple[int, str]:
    headers = {"Cookie": f"{SESSION_COOKIE_NAME}={session}"} if session else {}
    try:
        with urlopen(Request(review.HISTORY, headers=headers), timeout=10) as response:
            return response.status, response.read().decode()
    except HTTPError as error:
        with error:
            return error.code, error.read().decode()


def check_records(status: int, page: str, own: Sequence[str], foreign: str) -> None:
    if status != 200:
        raise PilotError(f"History answered {status} to its own session")
    for text in own:
        if text not in page:
            raise PilotError(f"History does not show {text!r}")
    if foreign in page:
        raise PilotError(f"History leaks {foreign!r} from the other worktree")


def check_accepted(session: str) -> None:
    status, _ = fetch_history(session)
    if status != 200:
        raise PilotError(f"the app answered {status} to a live session")


def check_refused(session: str) -> None:
    status, _ = fetch_history(session)
    if status != 401:
        raise PilotError(f"the app answered {status}, not 401, to a foreign or expired session")


def check_separate_profiles(first: Sequence[Process], second: Sequence[Process]) -> None:
    before, after = profiles(first), profiles(second)
    if not before or not after:
        raise PilotError("a review browser has no profile folder to compare")
    if before & after:
        raise PilotError("the second review reuses the first one's browser profile")


def owned_containers(
    rows: Sequence[review.Container], checkout: Path, markers: set[str]
) -> list[review.Container]:
    """Those Compose labels with this checkout and one of these reservations (empty for a plain
    `make start`). PostgreSQL is no review service, so it is never among them."""
    return [
        row
        for row in rows
        if row.project == review.PROJECT
        and row.service in review.REVIEW_SERVICES
        and row.checkout == str(checkout)
        and row.marker in markers
    ]


type Snapshot = dict[str, tuple[str, str]]


def snapshot(run: worktree.Run, names: Sequence[str]) -> Snapshot:
    """Each container's ID with its start time and state, so a restart shows as well."""
    template = "{{.Id}} {{.State.StartedAt}} {{.State.Status}}"
    rows = run(["docker", "inspect", *names, "--format", template]).splitlines()
    return {row.split()[0]: (row.split()[1], row.split()[2]) for row in rows}


def check_unchanged(before: Snapshot, after: Snapshot) -> None:
    if not before:
        raise PilotError("there is no container to compare")
    if before != after:
        raise PilotError("a container was replaced, restarted or stopped")


def check_served(rows: Sequence[review.Container], checkout: Path) -> str:
    """The ID of the running app, which must be this checkout's."""
    running = [
        row for row in rows if row.name == f"{review.PROJECT}-app-1" and row.state == "running"
    ]
    if [row.checkout for row in running] != [str(checkout)]:
        raise PilotError("the app on :8000 is not the expected worktree's")
    return running[0].id


def check_database(run: worktree.Run, app: str, expected: str) -> None:
    # Only the name leaves the container, never its URL.
    code = "import os, urllib.parse as u; print(u.urlsplit(os.environ['DATABASE_URL']).path[1:])"
    if run(["docker", "exec", app, "python", "-c", code]).strip() != expected:
        raise PilotError("the app uses another worktree's database")


def load_evidence(controller: Controller) -> review.ReviewEvidence:
    """The controller's latest sealed round."""
    sealed = [line for line in controller.lines if line.startswith("Evidence ready: ")]
    if not sealed:
        raise PilotError("the review sealed no evidence")
    path = Path(sealed[-1].removeprefix("Evidence ready: "))
    data = json.loads(path.read_text())
    return review.ReviewEvidence(
        path.parent,
        controller.target.path,
        data["revision"],
        data["files"],
        data["return_link"],
        data["compare_link"],
        data["changed"],
        tuple(data["differences"]),
    )


def check_current(evidence: review.ReviewEvidence) -> None:
    if not evidence.files or not evidence.current() or not evidence.sealed():
        raise PilotError("the round is not the current, sealed one of this revision")


def check_stale(evidence: review.ReviewEvidence) -> None:
    if evidence.current() or evidence.valid():
        raise PilotError("the old round still counts after a fix and a new review")


def check_new_round(old: review.ReviewEvidence, new: review.ReviewEvidence) -> None:
    check_current(new)
    if new.directory == old.directory or old.files.keys() & new.files.keys():
        raise PilotError("the refresh reused the old round's captures")


def check_rejoined(old: review.ReviewEvidence, new: review.ReviewEvidence) -> None:
    check_new_round(old, new)
    check_stale(old)

    def listing(evidence: review.ReviewEvidence) -> str:
        return evidence.files[str(evidence.directory / "history-list.png")]

    if listing(old) == listing(new):
        raise PilotError("the new History screenshot does not show the fix")


def check_no_approval(checkout: Path) -> None:
    if any((checkout / ".acceptance").rglob("approval.json")):
        raise PilotError("an approval was recorded on an expired session")


# --- Records and sessions in a disposable database ---------------------------------------------


async def seed_marker(factory: Callable[[], AsyncSession], marker: str) -> None:
    """One more workout for the dev user, which only this worktree has. A rerun changes nothing."""
    async with factory() as db, db.begin():
        user = await db.scalar(select(UserOrm).where(UserOrm.sub == dev_session.DEV_SESSION_SUB))
        if user is None:
            raise PilotError("the dev user is missing")
        await seed._ensure_workout(db, seed._workout(user.id, 9, marker, 100))


async def expire_all_sessions(factory: Callable[[], AsyncSession], now: datetime) -> None:
    async with factory() as db, db.begin():
        await db.execute(update(SessionOrm).values(expires_at=now - timedelta(hours=1)))


async def new_session(target: Disposable) -> str:
    """Signs the dev user in and returns the session, which stays in memory."""
    settings = Settings(_env_file=target.path / ".env", database_url=PostgresDsn(target.url))
    with io.StringIO() as output:
        await dev_session.main(settings=settings, output=output)
        value: str = json.loads(output.getvalue())["value"]
    return value


async def on_database(
    target: Disposable,
    work: Callable[[Callable[[], AsyncSession]], Coroutine[object, object, None]],
) -> None:
    engine = build_engine(target.url)
    try:
        await work(build_session_factory(engine))
    finally:
        await engine.dispose()


# --- The pilot ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class Stack:
    """A running set of services with everything that proves whose it is."""

    target: Disposable
    marker: str
    processes: list[Process]
    containers: Snapshot
    controller: Controller | None = None
    browser: Sequence[Process] = ()


@dataclass
class Pilot:
    root: Path
    targets: tuple[Disposable, Disposable]
    run: worktree.Run
    databases: worktree.Databases
    evidence: Evidence
    attended: bool = False
    controllers: list[Controller] = field(default_factory=list)
    # Process groups of `make start`, kept until they are stopped.
    stacks: list[list[Process]] = field(default_factory=list)
    browsers: list[Process] = field(default_factory=list)
    made: list[Disposable] = field(default_factory=list)
    passed: set[str] = field(default_factory=set)
    postgres: Snapshot = field(default_factory=dict)
    external: Popen[bytes] | None = None

    @property
    def alpha(self) -> Disposable:
        return self.targets[0]

    @property
    def beta(self) -> Disposable:
        return self.targets[1]

    # Setup

    def existing(self) -> list[str]:
        """What is left of the disposable worktrees, their branches and databases."""
        listing = self.run(["git", "worktree", "list", "--porcelain"]).splitlines()
        found = []
        for target in self.targets:
            if os.path.lexists(target.path) or f"worktree {target.path}" in listing:
                found.append(f"worktree {target.path}")
            if self.run(["git", "branch", "--list", target.branch]).strip():
                found.append(f"branch {target.branch}")
            found += [
                f"database {name}" for name in target.databases if self.databases.exists(name)
            ]
        return found

    def queue_directory(self) -> Path:
        common = self.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"])
        return Path(common.strip()) / "review-queue"

    def queue(self) -> worktree.ReviewState:
        return worktree.ReviewQueue.read(self.queue_directory() / "queue.json")

    def preflight(self) -> None:
        """Refuses before anything is made. Nothing found here is ever stopped or removed."""
        # The worktrees are made from the commit, and the evidence names it.
        if self.run(["git", "status", "--porcelain"], cwd=REPO_ROOT).strip():
            raise PilotError("this checkout has uncommitted changes, which the pilot would not run")
        for target in self.targets:
            if reason := worktree.undroppable_reason(worktree.suite_database_url(target.url)):
                raise PilotError(f"could not drop the disposable databases again: {reason}")
        if found := self.existing():
            raise PilotError(f"left from an earlier run, see docs/COMMANDS.md: {', '.join(found)}")
        state = self.queue()
        if state.owner or state.waiters:
            raise PilotError("the review queue is in use")
        if busy := sorted(row.name for row in review.containers() if row.ordinary):
            raise PilotError(f"another stack is in the way: {', '.join(busy)}")
        if not worktree.review_port_free(8000):
            raise PilotError(":8000 is in use")
        # A plain `make start` would recreate a PostgreSQL made from another definition.
        compose = ["docker", "compose", "-f", "compose.yaml", "-f", "compose.dev.yaml"]
        wanted = self.run([*compose, "config", "--hash", "db"]).split()[-1]
        label = '{{.State.Running}} {{index .Config.Labels "com.docker.compose.config-hash"}}'
        actual = self.run(["docker", "inspect", POSTGRES, "--format", label]).split()
        if actual != ["true", wanted]:
            raise PilotError("the shared PostgreSQL is stopped or defined differently")
        self.postgres = snapshot(self.run, [POSTGRES])

    def create(self, base_url: str) -> None:
        run = offline_run(
            self.run,
            self.evidence.revision,
            {target.number: target.title for target in self.targets},
        )
        for target in self.targets:
            # Before the call, so an interrupted one is cleaned up as well.
            self.made.append(target)
            made = worktree.create(
                target.number, root=self.root, run=run, databases=self.databases, base_url=base_url
            )
            if made != 0:
                raise PilotError(f"could not make worktree {target.number}")

    # Steps

    @contextmanager
    def scenario(self, name: str, *, after: str | None = None) -> Iterator[None]:
        if after is not None and after not in self.passed:
            raise PilotError(f"needs the {after!r} scenario to pass first")
        yield
        with self.check(f"shared postgres is unchanged after {name}"):
            check_unchanged(self.postgres, snapshot(self.run, [POSTGRES]))
        self.passed.add(name)

    @contextmanager
    def check(self, name: str) -> Iterator[dict[str, Fact]]:
        facts: dict[str, Fact] = {}
        try:
            yield facts
        except BaseException:
            self.evidence.record(name, "FAIL", {})
            raise
        self.evidence.record(name, "PASS", facts)

    def pause(self, name: str) -> None:
        """In an attended run, waits until the owner has looked at the open window. The agent that
        runs the pilot cannot type into it, so it answers with a file."""
        if not self.attended:
            return
        answer = self.evidence.directory / f"continue-{name}"
        answer.parent.mkdir(parents=True, exist_ok=True)
        print(f"pilot: PAUSED at {name}. The review window is open.", flush=True)
        print(f"pilot: to go on, create {answer}", flush=True)
        deadline = time.monotonic() + ATTENDED_SECONDS
        while not answer.exists():
            if time.monotonic() >= deadline:
                raise PilotError(f"nobody answered the pause at {name}")
            time.sleep(1)
        print(f"pilot: going on from {name}", flush=True)

    def launch(self, target: Disposable) -> Controller:
        asyncio.run(self._prepare(target))
        controller = Controller(target, env=checkout_env(os.environ))
        self.controllers.append(controller)
        return controller

    async def _prepare(self, target: Disposable) -> None:
        await new_session(target)  # creates the dev user on the first launch
        await on_database(target, lambda factory: seed_marker(factory, target.marker))

    def latest(self, target: Disposable) -> Controller:
        return next(each for each in reversed(self.controllers) if each.target == target)

    def open_session(self, target: Disposable) -> str:
        return asyncio.run(new_session(target))

    def expire_sessions(self, target: Disposable) -> None:
        asyncio.run(
            on_database(target, lambda factory: expire_all_sessions(factory, UtcClock().now()))
        )

    def evidence_of(self, controller: Controller) -> review.ReviewEvidence:
        return load_evidence(controller)

    def verify_app(self, target: Disposable, *, other: Disposable, text: str = "") -> None:
        app = check_served(review.containers(), target.path)
        check_database(self.run, app, target.databases[0])
        status, page = fetch_history(self.open_session(target))
        check_records(status, page, [target.marker, *([text] if text else [])], other.marker)

    def commit_fix(self, target: Disposable) -> None:
        """A visible change, as after a change request. It stays on the disposable branch."""
        template = target.path / _HISTORY_TEMPLATE
        source = template.read_text()
        if source.count(HEADING) != 1:
            raise PilotError("the History heading moved; update the pilot's fix")
        template.write_text(source.replace(HEADING, f">{FIXED_HEADING}</h1>"))
        commit = ["git", "-c", "commit.gpgsign=false", "commit", "--quiet", "--all"]
        self.run([*commit, "--message", "test: pilot fix"], cwd=target.path)

    # The queue

    def check_waiting(self, controller: Controller) -> None:
        """It stays a waiter over several of its own polls."""
        time.sleep(WAITING_SECONDS)
        if not controller.running or controller.printed("review queue acquired"):
            raise PilotError("the waiting review did not keep waiting")

    def check_queue(self, owner: Controller, waiters: Sequence[Controller]) -> None:
        state = self.queue()
        actual = [entry.session if entry else None for entry in (state.owner, *state.waiters)]
        if actual != [each.session for each in (owner, *waiters)]:
            raise PilotError("the review queue has another owner or order")

    # Processes and stacks

    def browser_of(self, controller: Controller) -> list[Process]:
        """The Playwright driver and the browser of a review, without its `make start`."""
        table = process_table(self.run)
        stack = {process.pid for process in stack_processes(table, controller.process.pid)}
        found = [
            process
            for process in descendants(table, controller.process.pid)
            if process.pid not in stack
        ]
        if not profiles(found):
            raise PilotError("the review has no browser")
        return found

    def check_gone(self, processes: Sequence[Process], *, timeout: float = 30) -> None:
        if not self._wait_gone(processes, timeout):
            raise PilotError("the ended review left its browser behind")

    def _wait_gone(self, processes: Sequence[Process], timeout: float) -> bool:
        return self._wait(lambda: not survivors(processes, process_table(self.run)), timeout)

    @staticmethod
    def _wait(done: Callable[[], bool], timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        while not done():
            if time.monotonic() >= deadline:
                return False
            time.sleep(1)
        return True

    def _stack(
        self,
        target: Disposable,
        marker: str,
        processes: list[Process],
        controller: Controller | None = None,
        browser: Sequence[Process] = (),
    ) -> Stack:
        owned = owned_containers(review.containers(), target.path, {marker})
        if not owned or not processes:
            raise PilotError("cannot prove which services belong to this stack")
        services = snapshot(self.run, sorted(row.id for row in owned))
        return Stack(target, marker, processes, services, controller, browser)

    def crash(self, controller: Controller) -> Stack:
        """Kills a review's controller outright. Its `make start` and containers live on."""
        # Read before the kill: an orphan no longer names its parent.
        browser = self.browser_of(controller)
        processes = stack_processes(process_table(self.run), controller.process.pid)
        dead = self._stack(controller.target, controller.session, processes, controller, browser)
        self.stacks.append(processes)
        self.browsers += browser
        controller.signal(signal.SIGKILL)
        controller.finish(expected=-signal.SIGKILL)
        self.check_gone(browser)
        return dead

    def check_services_unchanged(self, stack: Stack) -> None:
        check_unchanged(stack.containers, snapshot(self.run, sorted(stack.containers)))

    def recover(self, dead: Stack) -> None:
        """What ADR-0035 asks before a reservation is taken over: the owner is dead, and the
        services are proven to be its own. Only then are they stopped.

        The queue stays locked throughout: a stopped container already frees the slot, but a
        waiter that takes it then fails on the container that is still there."""
        assert dead.controller is not None
        with worktree.ReviewQueue(self.queue_directory(), review.available).transaction() as state:
            owner = state.owner
            if dead.controller.running or owner is None or owner.session != dead.marker:
                raise PilotError("the reservation's owner is alive or another one")
            self._stop_processes(dead.processes)
            self._remove_containers(dead.target, {dead.marker})

    def start_external(self, target: Disposable) -> Stack:
        """A plain `make start`, which knows nothing of the queue."""
        self.external = Popen(
            ["make", "start"],
            cwd=target.path,
            env=checkout_env(os.environ),
            stdin=DEVNULL,
            stdout=DEVNULL,
            stderr=DEVNULL,
            start_new_session=True,
        )
        processes: list[Process] = []
        self.stacks.append(processes)

        def started() -> bool:
            assert self.external is not None
            leader = self.external.pid
            # Recorded on every poll, so a start that fails halfway is cleaned up as well.
            if group := [p for p in process_table(self.run).values() if p.group == leader]:
                processes[:] = group
            running = {
                row.service
                for row in owned_containers(review.containers(), target.path, {""})
                if row.state == "running"
            }
            if (code := self.external.poll()) is not None:
                # Its output may show settings, so it is not kept. This says how far it came.
                services = ", ".join(sorted(running)) or "none"
                raise PilotError(
                    f"the external stack ended while starting (exit {code}, running: {services})"
                )
            return running >= LONG_RUNNING and review.healthy()

        if not self._wait(started, READY_SECONDS):
            raise PilotError("the external stack did not start")
        check_served(review.containers(), target.path)
        return self._stack(target, "", processes)

    def stop_external(self, stack: Stack) -> None:
        self._stop_processes(stack.processes)
        self._remove_containers(stack.target, {""})

    def _stop_processes(self, processes: list[Process]) -> None:
        """Ends one recorded process group, unless its number now means another."""
        if survivors(processes, process_table(self.run)):
            with suppress(ProcessLookupError):
                os.killpg(processes[0].group, signal.SIGTERM)
            if self.external is not None and self.external.pid == processes[0].group:
                self.external.wait(END_SECONDS)  # reaped, or it would stay in the table
        if not self._wait_gone(processes, 60):
            raise PilotError("a stack's processes are still running")
        self.stacks = [each for each in self.stacks if each is not processes]

    def _remove_containers(self, target: Disposable, markers: set[str]) -> None:
        def owned() -> list[review.Container]:
            return owned_containers(review.containers(), target.path, markers)

        # A one-off container removes itself once it stops, so Docker may no longer know one that
        # was just listed. It still handles the others, and only what stays is a failure.
        if active := sorted(row.id for row in owned() if row.active):
            with suppress(worktree.CommandError):
                self.run(["docker", "stop", *active])
        if stopped := sorted(row.id for row in owned()):
            with suppress(worktree.CommandError):
                self.run(["docker", "rm", *stopped])
        if not self._wait(lambda: not owned(), 10):
            raise PilotError("the stack's containers are still there")

    # Teardown

    def close(self) -> None:
        """Removes everything this run made, whatever state it is in. Each step runs even when an
        earlier one fails."""
        problems: list[str] = []

        def step(name: str, action: Callable[[], object]) -> None:
            try:
                action()
            except Exception as error:
                # The type only: a driver's message can hold a database URL.
                detail = f": {error}" if isinstance(error, PilotError) else ""
                problems.append(f"{name} ({type(error).__name__}{detail})")

        # Newest first, so no waiter takes the slot its predecessor leaves.
        for controller in reversed(self.controllers):
            step("end a review", partial(self._end, controller))
        for processes in list(self.stacks):
            step("stop a stack", partial(self._stop_processes, processes))
        step("close the browsers", self._close_browsers)
        markers = {"", *self._sessions()}
        for target in self.made:
            step("remove containers", partial(self._remove_containers, target, markers))
        step("clear the queue", self._leave_queue)
        for target in self.made:
            step("remove a worktree", partial(self._remove_worktree, target))
            for name in target.databases:
                step("drop a database", partial(self.databases.drop, name))
            step("delete a branch", partial(self._delete_branch, target))
        if self.made:
            step("check for leftovers", self._check_clean)
        if problems:
            raise PilotError(f"cleanup is incomplete, see docs/COMMANDS.md: {'; '.join(problems)}")

    def _sessions(self) -> set[str]:
        lines = (each.printed("Review reservation ") for each in self.controllers)
        return {line.removeprefix("Review reservation ") for line in lines if line}

    def _end(self, controller: Controller) -> None:
        if not controller.running:
            controller.finish()
            return
        table = process_table(self.run)
        if stack := stack_processes(table, controller.process.pid):
            self.stacks.append(stack)
        self.browsers += [
            process
            for process in descendants(table, controller.process.pid)
            if process not in stack
        ]
        controller.signal(signal.SIGTERM)
        try:
            controller.finish()
        except PilotError:
            controller.signal(signal.SIGKILL)
            controller.finish()

    def _close_browsers(self) -> None:
        if self._wait_gone(self.browsers, 10):
            return
        for process in survivors(self.browsers, process_table(self.run)):
            with suppress(ProcessLookupError):
                os.kill(process.pid, signal.SIGTERM)
        self.check_gone(self.browsers)

    def _leave_queue(self) -> None:
        """Drops only this run's own reservations, whose controllers have ended by now."""
        queue = worktree.ReviewQueue(self.queue_directory(), review.available)
        state, sessions = self.queue(), self._sessions()
        for waiter in state.waiters:
            if waiter.session in sessions:
                queue.cancel(waiter)
        owner = state.owner
        if owner is not None and owner.session in sessions:
            review.wait_free(lambda: review.available(owner))
            queue.release(owner)

    def _remove_worktree(self, target: Disposable) -> None:
        """Forced twice: an interrupted `git worktree add` leaves its folder locked."""
        listing = self.run(["git", "worktree", "list", "--porcelain"]).splitlines()
        if f"worktree {target.path}" in listing:
            self.run(["git", "worktree", "remove", "--force", "--force", str(target.path)])
        if target.path.exists():
            # Git stopped halfway. `preflight` saw that this folder was not there before.
            shutil.rmtree(target.path)

    def _delete_branch(self, target: Disposable) -> None:
        if self.run(["git", "branch", "--list", target.branch]).strip():
            self.run(["git", "branch", "--delete", "--force", target.branch])

    def _check_clean(self) -> None:
        with self.check("nothing is left behind"):
            state, sessions = self.queue(), self._sessions()
            queued = [entry for entry in (state.owner, *state.waiters) if entry]
            paths = {str(target.path) for target in self.targets}
            if (
                self.existing()
                or any(entry.session in sessions for entry in queued)
                or any(row.checkout in paths for row in review.containers())
            ):
                raise PilotError("something is left behind")
        with self.check("shared postgres is unchanged after cleanup"):
            check_unchanged(self.postgres, snapshot(self.run, [POSTGRES]))


@contextmanager
def terminated_as_interrupt() -> Iterator[None]:
    """SIGTERM would end pytest without its teardown. Ctrl-C does not. A background job starts
    with SIGINT ignored, which the reviews would inherit, so it gets a handler as well."""

    def interrupt(number: int, frame: object) -> None:
        raise KeyboardInterrupt

    previous = {
        number: signal.signal(number, interrupt) for number in (signal.SIGINT, signal.SIGTERM)
    }
    try:
        yield
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)


def detached_run(
    args: Sequence[str], *, cwd: Path | None = None, env: Mapping[str, str] | None = None
) -> str:
    """`worktree.subprocess_run` in a session of its own, out of reach of the terminal's Ctrl-C."""
    done = subprocess.run(
        list(args),
        cwd=cwd,
        env=os.environ | dict(env or {}),
        capture_output=True,
        text=True,
        check=False,
        start_new_session=True,
    )
    if done.returncode != 0:
        raise worktree.CommandError(args, done.stderr or done.stdout, stdout=done.stdout)
    return done.stdout


@contextmanager
def detached_commands(pilot: Pilot) -> Iterator[None]:
    """For the cleanup only. The review and worktree scripts look their runner up on each call."""
    previous = worktree.subprocess_run
    pilot.run = worktree.subprocess_run = detached_run
    try:
        yield
    finally:
        worktree.subprocess_run = previous


@contextmanager
def running_pilot(*, attended: bool) -> Iterator[Pilot]:
    run = worktree.subprocess_run
    root = worktree.main_checkout(run)
    base_url = base_database_url(root)
    clock = UtcClock()
    evidence = Evidence(
        EVIDENCE_ROOT / clock.now().strftime("%Y%m%dT%H%M%SZ"),
        run(["git", "rev-parse", "HEAD"]).strip(),
        clock.now,
    )
    databases = worktree.PostgresDatabases(base_url)
    pilot = Pilot(root, disposables(root, base_url), run, databases, evidence, attended)
    with terminated_as_interrupt():
        pilot.preflight()
        try:
            pilot.create(base_url)
            yield pilot
        finally:
            # A second Ctrl-C waits until the cleanup is done.
            with review.defer_cancellation(), detached_commands(pilot):
                pilot.close()
