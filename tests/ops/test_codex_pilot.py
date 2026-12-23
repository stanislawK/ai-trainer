"""The helpers of the two-worktree Codex pilot (#776), without Docker, a browser or a database.

The pilot itself is opt-in, so these tests prove its checks can fail: each one is given the leak,
the wrong container or the stale round it is there to catch.
"""

import fcntl
import json
import os
import signal
import subprocess
import sys
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import nullcontext, suppress
from dataclasses import replace
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from urllib.error import HTTPError
from uuid import uuid4

import pytest
from PIL import Image

from scripts import codex_review_browser as review
from scripts import dev_session, worktree
from tests.e2e import codex_pilot as cp

BASE_URL = "postgresql+psycopg://dev:synthetic-password@localhost:5432/ai_trainer"
NOW = datetime(2026, 12, 23, 19, tzinfo=UTC)
HEAD = "c" * 40
SESSION = "d" * 32
APP = "a" * 64
OTHER_APP = "b" * 64
DATABASE_ID = "e" * 64


class Clock:
    """`time` for the helpers: sleeping is instant and moves the deadline closer."""

    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    fake = Clock()
    monkeypatch.setattr(cp, "time", fake)
    return fake


class FakeDatabases:
    def __init__(self) -> None:
        self.names: set[str] = set()

    def exists(self, name: str) -> bool:
        return name in self.names

    def create(self, name: str) -> None:
        self.names.add(name)

    def drop(self, name: str) -> None:
        self.names.discard(name)


class World:
    """Git, Docker and `ps` as the pilot sees them, with every command recorded."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.commands: list[list[str]] = []
        self.containers: list[review.Container] = []
        self.processes: list[cp.Process] = []
        self.branches: set[str] = set()
        self.worktrees: set[str] = set()
        self.postgres = "true hash"
        self.started = "today"
        self.changes = ""
        self.database = "ai_trainer_wt990001"
        self.fails: str | None = None
        self.stuck = False

    def run(
        self, args: Sequence[str], *, cwd: Path | None = None, env: Mapping[str, str] | None = None
    ) -> str:
        command = list(args)
        self.commands.append(command)
        text = " ".join(command)
        if self.fails and text.startswith(self.fails):
            raise worktree.CommandError(args, "refused for synthetic-password")
        if command[0] == "ps":
            return "\n".join(
                f"{p.pid} {p.parent} {p.group} {p.started} {p.command}" for p in self.processes
            )
        if text.startswith("git status"):
            return self.changes
        if text.startswith("git worktree list"):
            return "".join(f"worktree {path}\n" for path in self.worktrees)
        if text.startswith("git worktree remove"):
            self.worktrees.discard(command[-1])
        elif text.startswith("git branch --list"):
            return command[-1] if command[-1] in self.branches else ""
        elif text.startswith("git branch --delete"):
            self.branches.discard(command[-1])
        elif "--git-common-dir" in command:
            return f"{self.root}/.git\n"
        elif text.startswith("git rev-parse HEAD"):
            return HEAD
        elif text.startswith("docker compose"):
            return "db hash\n"
        elif text.startswith("docker exec"):
            return self.database + "\n"
        elif text.startswith("docker inspect"):
            if "config-hash" in text:
                return self.postgres
            names = command[2 : command.index("--format")]
            ids = [DATABASE_ID if name == cp.POSTGRES else name for name in names]
            return "".join(f"{each} {self.started} running\n" for each in ids)
        elif text.startswith("docker stop"):
            self.containers = [
                replace(row, state="exited") if row.id in command[2:] else row
                for row in self.containers
            ]
        elif text.startswith("docker rm") and not self.stuck:
            self.containers = [row for row in self.containers if row.id not in command[2:]]
        return ""


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    root = tmp_path / "ai-trainer"
    (root / ".git").mkdir(parents=True)
    fake = World(root)
    monkeypatch.setattr(review, "containers", lambda: list(fake.containers))
    monkeypatch.setattr(review, "available", lambda request: True)
    monkeypatch.setattr(worktree, "review_port_free", lambda port: True)
    for name in ("PGHOSTADDR", "PGSERVICE"):
        monkeypatch.delenv(name, raising=False)
    return fake


@pytest.fixture
def pilot(world: World) -> cp.Pilot:
    evidence = cp.Evidence(world.root / "evidence", HEAD, lambda: NOW)
    targets = cp.disposables(world.root, BASE_URL)
    return cp.Pilot(world.root, targets, world.run, FakeDatabases(), evidence)


def container(checkout: Path | str, **changes: str) -> review.Container:
    row = review.Container(
        APP, "ai-trainer-app-1", "running", "ai-trainer", "app", "False", SESSION, str(checkout)
    )
    return replace(row, **changes)


def process(pid: int, parent: int = 1, group: int = 1, command: str = "x") -> cp.Process:
    return cp.Process(pid, parent, group, "Wed Dec 23 19:00:00 2026", command)


# --- What the pilot makes ---


def test_disposables_have_their_own_paths_branches_and_databases(tmp_path: Path) -> None:
    alpha, beta = cp.disposables(tmp_path / "ai-trainer", BASE_URL)
    assert alpha.path == tmp_path / "ai-trainer-990001"
    assert beta.branch == "e2e/990002-codex-pilot-beta"
    assert beta.databases == ("ai_trainer_wt990002", "ai_trainer_wt990002_test")
    assert alpha.marker != beta.marker
    assert "synthetic-password" not in repr(alpha)


def test_base_url_is_the_main_checkouts_despite_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://elsewhere/other")
    (tmp_path / ".env").write_text(f"DATABASE_URL={BASE_URL}\n")
    assert cp.base_database_url(tmp_path) == BASE_URL
    (tmp_path / ".env").write_text("OTHER=1\n")
    with pytest.raises(cp.PilotError, match="no DATABASE_URL"):
        cp.base_database_url(tmp_path)


def test_creation_stays_offline_and_starts_at_the_ticket(world: World) -> None:
    run = cp.offline_run(world.run, HEAD, {990001: "codex pilot alpha"})
    issue = json.loads(run(["gh", "issue", "view", "990001", "--json", "title,labels"]))
    assert issue == {"title": "e2e: codex pilot alpha", "labels": [{"name": "area:e2e"}]}
    assert run(["git", "fetch", "origin", "main"]) == ""
    assert run(["git", "ls-remote", "--heads", "origin", "x"]) == ""
    assert world.commands == []
    run(["git", "worktree", "add", "-b", "x", "/path", "origin/main"])
    assert world.commands == [["git", "worktree", "add", "-b", "x", "/path", HEAD]]


def test_child_environment_drops_everything_that_redirects_a_checkout() -> None:
    kept = {"PATH": "/bin", "HOME": "/home"}
    dropped = dict.fromkeys(
        (
            "DATABASE_URL",
            "PUBLIC_BASE_URL",
            "VIRTUAL_ENV",
            "PGHOSTADDR",
            "COMPOSE_FILE",
            "PYTEST_CURRENT_TEST",
            "MAKEFLAGS",
            "AI_TRAINER_REVIEW_ID",
            "CODEX_PILOT",
        ),
        "x",
    )
    assert cp.checkout_env(kept | dropped) == kept


# --- Evidence ---


def test_evidence_keeps_results_and_refuses_anything_else(tmp_path: Path) -> None:
    evidence = cp.Evidence(tmp_path / "run", HEAD, lambda: NOW)
    evidence.record("a check", "PASS", {"images": ["f" * 64], "count": 2, "revision": HEAD})
    saved = (tmp_path / "run/evidence.json").read_text()
    assert json.loads(saved) == {
        "revision": HEAD,
        "checks": [
            {
                "check": "a check",
                "result": "PASS",
                "at": "2026-12-23T19:00:00+00:00",
                "images": ["f" * 64],
                "count": 2,
                "revision": HEAD,
            }
        ],
    }
    secrets: list[Any] = [str(uuid4()), SESSION, BASE_URL, [BASE_URL], [3], None]
    for secret in secrets:
        with pytest.raises(cp.PilotError, match="only check names"):
            evidence.record("leak", "PASS", {"value": secret})
    with pytest.raises(cp.PilotError):
        evidence.record(BASE_URL, "PASS", {})
    with pytest.raises(cp.PilotError):
        evidence.record("leak", "PASS", {BASE_URL: 1})
    assert (tmp_path / "run/evidence.json").read_text() == saved


# --- Processes ---


def test_process_table_reads_ps_and_finds_descendants(world: World) -> None:
    world.processes = [
        process(10, command="python -m review"),
        process(11, 10, 11, "/usr/bin/make start"),
        process(12, 11, 11, "docker compose watch"),
        process(13, 10, 10, "node driver"),
        process(14, 13, 14, "chrome --user-data-dir=/tmp/profile-1 --x"),
        process(20, 1, 20, "make start"),
    ]
    table = cp.process_table(world.run)
    assert table[14] == world.processes[4]
    assert [p.pid for p in cp.descendants(table, 10)] == [11, 13, 12, 14]
    # Another checkout's `make start` is not this controller's.
    assert [p.pid for p in cp.stack_processes(table, 10)] == [11, 12]
    assert cp.profiles(list(table.values())) == {"/tmp/profile-1"}
    reused = replace(table[12], started="Wed Dec 23 20:00:00 2026")
    assert cp.survivors([table[11], table[12]], table | {12: reused}) == [table[11]]


def test_process_without_a_command_is_read(world: World) -> None:
    world.processes = [process(10, command="")]
    assert cp.process_table(world.run)[10].command == ""


def test_separate_profiles() -> None:
    one = [process(1, command="chrome --user-data-dir=/tmp/one")]
    two = [process(2, command="chrome --user-data-dir=/tmp/two")]
    cp.check_separate_profiles(one, two)
    with pytest.raises(cp.PilotError, match="reuses"):
        cp.check_separate_profiles(one, one)
    with pytest.raises(cp.PilotError, match="no profile"):
        cp.check_separate_profiles(one, [])


# --- The controller ---

ECHO = """
import sys
print("Review reservation SESSION", flush=True)
for line in sys.stdin:
    print("got " + line.strip(), flush=True)
    if line.strip() == "end":
        raise SystemExit(3)
""".replace("SESSION", SESSION)


@pytest.fixture
def started(pilot: cp.Pilot) -> Iterator[Callable[..., cp.Controller]]:
    made: list[cp.Controller] = []
    pilot.alpha.path.mkdir()

    def start(code: str = ECHO) -> cp.Controller:
        made.append(
            cp.Controller(pilot.alpha, env=os.environ, command=[sys.executable, "-c", code])
        )
        return made[-1]

    yield start
    for each in made:
        if each.running:
            each.signal(signal.SIGKILL)
        each.finish()


def test_controller_talks_line_by_line(started: Callable[..., cp.Controller]) -> None:
    controller = started()
    assert controller.session == SESSION
    controller.send("one")
    assert controller.expect("got ") == "got one"
    mark = controller.mark()
    controller.send("two")
    assert controller.expect("got ", after=mark) == "got two"
    assert controller.running
    with pytest.raises(cp.PilotError, match=r"starting with 'never'.*\n(.*\n)*.*got two"):
        controller.expect("never", timeout=0.01)
    with pytest.raises(cp.PilotError, match="did not end in time"):
        controller.finish(timeout=0.01)
    controller.send("end")
    with pytest.raises(cp.PilotError, match="ended with 3, not 0"):
        controller.finish(expected=0)
    assert controller.finish(expected=3) == 3
    # Nothing more can come, so it does not wait for the timeout.
    with pytest.raises(cp.PilotError, match="no line"):
        controller.expect("never")


def test_controller_reports_a_command_that_failed(started: Callable[..., cp.Controller]) -> None:
    controller = started(ECHO.replace("got ", "Command failed: "))
    controller.send("approve")
    controller.expect("Command failed: approve")
    with pytest.raises(cp.PilotError, match="a review command failed"):
        controller.check_no_failure(after=0)
    controller.check_no_failure(after=controller.mark())


def test_controller_survives_input_nobody_read(started: Callable[..., cp.Controller]) -> None:
    controller = started("import time; time.sleep(60)")
    controller.signal(signal.SIGKILL)
    controller.process.wait(30)
    assert controller.process.stdin is not None
    controller.process.stdin.write("cancel\n")  # left in the buffer, so closing it breaks
    assert controller.finish(expected=-signal.SIGKILL) == -signal.SIGKILL


# --- What a page shows ---


class Response(BytesIO):
    status = 200


def test_history_is_fetched_with_the_given_session(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str | None] = []

    def answer(request: Any, timeout: float) -> Response:
        seen.append(request.get_header("Cookie"))
        if seen[-1] is None:
            raise HTTPError(request.full_url, 401, "", cast(Any, {}), BytesIO(b"sign in"))
        return Response(b"history")

    monkeypatch.setattr(cp, "urlopen", answer)
    assert cp.fetch_history("synthetic") == (200, "history")
    assert cp.fetch_history(None) == (401, "sign in")
    assert str(seen[0]).endswith("=synthetic")


def test_records_fail_on_a_leak_a_missing_record_or_a_refusal() -> None:
    page = "Pilot alpha deadlift, Back squat"
    cp.check_records(200, page, ["Pilot alpha deadlift"], "Pilot beta row")
    with pytest.raises(cp.PilotError, match="leaks"):
        cp.check_records(200, page + "Pilot beta row", ["Pilot alpha"], "Pilot beta row")
    with pytest.raises(cp.PilotError, match="does not show"):
        cp.check_records(200, "Back squat", ["Pilot alpha deadlift"], "Pilot beta row")
    with pytest.raises(cp.PilotError, match="answered 401"):
        cp.check_records(401, page, [], "Pilot beta row")


def test_session_checks_fail_on_the_opposite_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cp, "fetch_history", lambda session: (200, ""))
    cp.check_accepted("synthetic")
    with pytest.raises(cp.PilotError, match="200, not 401") as refused:
        cp.check_refused("synthetic")
    monkeypatch.setattr(cp, "fetch_history", lambda session: (401, ""))
    cp.check_refused("synthetic")
    with pytest.raises(cp.PilotError, match="401 to a live session") as accepted:
        cp.check_accepted("synthetic")
    assert "synthetic" not in f"{refused.value}{accepted.value}"


# --- Containers ---


def test_ownership_needs_project_service_checkout_and_reservation(tmp_path: Path) -> None:
    own = container(tmp_path)
    others = [
        container(tmp_path, project="ai-trainer-prod"),
        container(tmp_path, service="db"),
        container("/elsewhere"),
        container(tmp_path, marker=""),
        container(tmp_path, marker="f" * 32),
    ]
    assert cp.owned_containers([own, *others], tmp_path, {SESSION}) == [own]


def test_a_replaced_restarted_or_missing_container_is_noticed(world: World) -> None:
    before = cp.snapshot(world.run, [APP, cp.POSTGRES])
    assert before == {APP: ("today", "running"), DATABASE_ID: ("today", "running")}
    cp.check_unchanged(before, cp.snapshot(world.run, [APP, cp.POSTGRES]))
    world.started = "later"
    for after in (
        cp.snapshot(world.run, [APP, cp.POSTGRES]),
        {OTHER_APP: before[APP], DATABASE_ID: before[DATABASE_ID]},
        {APP: before[APP]},
    ):
        with pytest.raises(cp.PilotError, match="replaced, restarted or stopped"):
            cp.check_unchanged(before, after)
    with pytest.raises(cp.PilotError, match="no container"):
        cp.check_unchanged({}, {})


def test_the_served_app_must_be_the_expected_worktrees(world: World, tmp_path: Path) -> None:
    assert cp.check_served([container(tmp_path)], tmp_path) == APP
    for rows in ([], [container("/elsewhere")], [container(tmp_path, state="exited")]):
        with pytest.raises(cp.PilotError, match="not the expected worktree's"):
            cp.check_served(rows, tmp_path)
    cp.check_database(world.run, APP, "ai_trainer_wt990001")
    with pytest.raises(cp.PilotError, match="another worktree's database"):
        cp.check_database(world.run, APP, "ai_trainer_wt990002")


# --- Rounds of evidence ---


@pytest.fixture
def rounds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Callable[[int, str, str], review.ReviewEvidence]:
    monkeypatch.setattr(review, "revision", lambda checkout: (tmp_path / "revision").read_text())

    def seal(number: int, revision: str, color: str) -> review.ReviewEvidence:
        live = tmp_path / ".acceptance/990001/live"
        directory = live / SESSION / str(number)
        directory.mkdir(parents=True)
        image = directory / "history-list.png"
        Image.new("RGB", (2, 2), color).save(image)
        (tmp_path / "revision").write_text(revision)
        (live / "current.json").write_text(f"{SESSION}/{number}")
        sealed = review.ReviewEvidence(
            directory,
            tmp_path,
            revision,
            {str(image): review.image_digest(image)},
            review.HISTORY,
            None,
            None,
            (),
        )
        sealed.record("evidence.json")
        return sealed

    return seal


def test_rejoined_round_needs_new_revision_folder_and_images(
    rounds: Callable[[int, str, str], review.ReviewEvidence],
) -> None:
    old = rounds(1, "1" * 64, "red")
    cp.check_current(old)
    with pytest.raises(cp.PilotError, match="still counts"):
        cp.check_stale(old)
    with pytest.raises(cp.PilotError, match="reused"):
        cp.check_new_round(old, old)
    same = rounds(2, "2" * 64, "red")
    cp.check_new_round(old, same)
    with pytest.raises(cp.PilotError, match="does not show the fix"):
        cp.check_rejoined(old, same)
    cp.check_rejoined(old, rounds(3, "3" * 64, "blue"))
    with pytest.raises(cp.PilotError, match="not the current"):
        cp.check_current(old)


def test_latest_sealed_round_is_loaded(
    pilot: cp.Pilot, rounds: Callable[[int, str, str], review.ReviewEvidence]
) -> None:
    first, second = rounds(1, "1" * 64, "red"), rounds(2, "2" * 64, "blue")
    controller = SimpleNamespace(
        target=replace(pilot.alpha, path=first.checkout),
        lines=[f"Evidence ready: {each.directory / 'evidence.json'}" for each in (first, second)],
    )
    assert pilot.evidence_of(cast(cp.Controller, controller)) == second
    controller.lines = []
    with pytest.raises(cp.PilotError, match="sealed no evidence"):
        pilot.evidence_of(cast(cp.Controller, controller))


def test_an_approval_file_is_found(tmp_path: Path) -> None:
    cp.check_no_approval(tmp_path)
    folder = tmp_path / ".acceptance/990001/live/x/1"
    folder.mkdir(parents=True)
    cp.check_no_approval(tmp_path)
    (folder / "approval.json").touch()
    with pytest.raises(cp.PilotError, match="approval was recorded"):
        cp.check_no_approval(tmp_path)


# --- Records and sessions ---


class FakeSession:
    def __init__(self, *answers: object) -> None:
        self.answers = list(answers)
        self.added: list[Any] = []
        self.executed: list[Any] = []

    async def __aenter__(self) -> FakeSession:
        return self

    async def __aexit__(self, *error: object) -> None:
        return None

    def begin(self) -> FakeSession:
        return self

    async def scalar(self, statement: object) -> object:
        return self.answers.pop(0)

    async def execute(self, statement: object) -> None:
        self.executed.append(statement)

    def add(self, row: object) -> None:
        self.added.append(row)

    async def flush(self) -> None:
        return None


async def test_marker_workout_belongs_to_the_dev_user() -> None:
    user = SimpleNamespace(id=uuid4())
    db = FakeSession(user, None)
    await cp.seed_marker(cast(Any, lambda: db), "Pilot alpha deadlift")
    assert {row.user_id for row in db.added} == {user.id}
    assert "Pilot alpha deadlift" in [getattr(row, "name_as_typed", None) for row in db.added]
    # The shared seed owns 3 and 5 November and would refuse a changed workout there.
    assert db.added[0].occurred_on.day not in (3, 5)
    with pytest.raises(cp.PilotError, match="dev user is missing"):
        await cp.seed_marker(cast(Any, lambda: FakeSession(None)), "x")


async def test_every_session_is_expired() -> None:
    db = FakeSession()
    await cp.expire_all_sessions(cast(Any, lambda: db), NOW)
    statement = db.executed[0].compile()
    assert "WHERE" not in str(statement)
    assert statement.params["expires_at"] < NOW


async def test_session_is_made_in_the_worktrees_database(
    pilot: cp.Pilot, monkeypatch: pytest.MonkeyPatch
) -> None:
    used: list[str] = []

    async def seeded(*, settings: Any, output: Any) -> None:
        used.append(str(settings.database_url))
        output.write(json.dumps({"value": "synthetic"}))

    monkeypatch.setattr(dev_session, "main", seeded)
    monkeypatch.setenv("DATABASE_URL", BASE_URL)
    pilot.beta.path.mkdir()
    required = "OPENROUTER_API_KEY=synthetic\nEVAL_JUDGE_MODEL=synthetic/judge\n"
    (pilot.beta.path / ".env").write_text(required)
    assert await cp.new_session(pilot.beta) == "synthetic"
    assert used == [pilot.beta.url]


async def test_database_work_always_closes_its_engine(
    pilot: cp.Pilot, monkeypatch: pytest.MonkeyPatch
) -> None:
    closed: list[str] = []

    class Engine:
        def __init__(self, url: str) -> None:
            self.url = url

        async def dispose(self) -> None:
            closed.append(self.url)

    monkeypatch.setattr(cp, "build_engine", Engine)
    monkeypatch.setattr(cp, "build_session_factory", lambda engine: engine)

    async def fail(factory: object) -> None:
        raise ValueError("failed")

    with pytest.raises(ValueError, match="failed"):
        await cp.on_database(pilot.alpha, fail)
    assert closed == [pilot.alpha.url]


# --- Refusals before anything is made ---


def test_preflight_passes_on_a_free_machine(pilot: cp.Pilot) -> None:
    pilot.preflight()
    assert pilot.postgres == {DATABASE_ID: ("today", "running")}


def write_queue(world: World, owner: str | None, *waiters: str) -> None:
    def entry(session: str) -> dict[str, object]:
        return {"checkout": "/checkout", "session": session, "studio_port": None}

    folder = world.root / ".git/review-queue"
    folder.mkdir(exist_ok=True)
    state = {"owner": entry(owner) if owner else None, "waiters": [entry(w) for w in waiters]}
    (folder / "queue.json").write_text(json.dumps(state))


def test_preflight_refuses_whatever_is_already_there(
    pilot: cp.Pilot, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refused(reason: str) -> None:
        with pytest.raises(cp.PilotError, match=reason):
            pilot.preflight()

    world.changes = " M tests/e2e/codex_pilot.py\n"
    refused("uncommitted changes")
    world.changes = ""
    databases = cast(FakeDatabases, pilot.databases)
    databases.names = {"ai_trainer_wt990002_test"}
    refused("database ai_trainer_wt990002_test")
    databases.names = set()
    world.branches = {pilot.alpha.branch}
    refused("branch e2e/990001")
    world.branches = set()
    world.worktrees = {str(pilot.alpha.path)}
    refused("worktree .*990001")
    world.worktrees = set()
    pilot.beta.path.mkdir()
    refused("worktree .*990002")
    pilot.beta.path.rmdir()
    for owner, waiters in ((SESSION, ()), (None, (SESSION,))):
        write_queue(world, owner, *waiters)
        refused("queue is in use")
    write_queue(world, None)
    world.containers = [container("/elsewhere", state="exited")]
    refused("another stack is in the way: ai-trainer-app-1")
    world.containers = []
    for state in ("false hash", "true older"):
        world.postgres = state
        refused("stopped or defined differently")
    world.postgres = "true hash"
    monkeypatch.setattr(worktree, "review_port_free", lambda port: False)
    refused(":8000 is in use")
    monkeypatch.setenv("PGSERVICE", "elsewhere")
    refused("could not drop")
    changing = ("git worktree remove", "git branch --delete", "docker stop", "docker rm")
    assert not [c for c in world.commands if " ".join(c).startswith(changing)]


def test_creation_uses_the_ordinary_worktree_script(
    pilot: cp.Pilot, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[int, str]] = []

    def create(number: int, *, base_url: str, **rest: object) -> int:
        calls.append((number, base_url))
        return 0 if number == 990001 else 1

    monkeypatch.setattr(worktree, "create", create)
    with pytest.raises(cp.PilotError, match="could not make worktree 990002"):
        pilot.create(BASE_URL)
    assert calls == [(990001, BASE_URL), (990002, BASE_URL)]
    assert pilot.made == [pilot.alpha, pilot.beta]


# --- Scenarios, checks and the attended pause ---


def results(pilot: cp.Pilot) -> list[tuple[object, object]]:
    return [(each["check"], each["result"]) for each in pilot.evidence.checks]


def test_scenario_needs_the_one_before_it_and_an_untouched_postgres(
    pilot: cp.Pilot, world: World
) -> None:
    pilot.postgres = cp.snapshot(world.run, [cp.POSTGRES])
    with (
        pytest.raises(cp.PilotError, match="needs the 'first' scenario"),
        pilot.scenario("second", after="first"),
    ):
        raise NotImplementedError
    with pilot.scenario("first"):
        pass
    world.started = "later"
    with pytest.raises(cp.PilotError, match="restarted"), pilot.scenario("second", after="first"):
        pass
    assert pilot.passed == {"first"}
    assert [result for _, result in results(pilot)] == ["PASS", "FAIL"]


def test_check_records_a_failure_without_its_facts(pilot: cp.Pilot) -> None:
    with pilot.check("good") as facts:
        facts["count"] = 1
    with suppress(KeyboardInterrupt), pilot.check("bad") as facts:
        facts["count"] = 1
        raise KeyboardInterrupt
    assert results(pilot) == [("good", "PASS"), ("bad", "FAIL")]
    assert "count" not in pilot.evidence.checks[1]


def test_pause_waits_for_the_owner_only_when_attended(
    pilot: cp.Pilot, clock: Clock, capsys: pytest.CaptureFixture[str]
) -> None:
    pilot.pause("first")
    assert capsys.readouterr().out == ""
    pilot.attended = True
    with pytest.raises(cp.PilotError, match="nobody answered the pause at first"):
        pilot.pause("first")
    assert clock.now >= cp.ATTENDED_SECONDS
    answer = pilot.evidence.directory / "continue-first"
    assert f"to go on, create {answer}" in capsys.readouterr().out
    answer.touch()
    pilot.pause("first")
    assert "going on from first" in capsys.readouterr().out


# --- Steps ---


class FakeController:
    """A review whose process and output a test sets."""

    def __init__(self, target: cp.Disposable, session: str = SESSION, pid: int = 10) -> None:
        self.target = target
        self.session = session
        self.process = SimpleNamespace(pid=pid)
        self.running = True
        self.signals: list[int] = []
        self.finished = 0
        self.deaf = False
        self.lines = [f"Review reservation {session}"]
        self.on_signal: Callable[[], None] = lambda: None

    def printed(self, prefix: str) -> str | None:
        return next((line for line in self.lines if line.startswith(prefix)), None)

    def signal(self, number: int) -> None:
        self.signals.append(number)
        if not self.deaf or number == signal.SIGKILL:
            self.running = False
            self.on_signal()

    def finish(self, *, expected: int | None = None) -> int:
        self.finished += 1
        if self.running:
            raise cp.PilotError("the review controller did not end in time")
        return expected or 0


def fake(target: cp.Disposable, session: str = SESSION, pid: int = 10) -> Any:
    return FakeController(target, session, pid)


def test_launch_seeds_the_worktree_and_runs_its_own_controller(
    pilot: cp.Pilot, monkeypatch: pytest.MonkeyPatch
) -> None:
    events: list[object] = []

    async def session(target: cp.Disposable) -> str:
        events.append(("session", target.number))
        return "synthetic"

    async def seed(factory: object, marker: str) -> None:
        events.append(marker)

    async def database(target: cp.Disposable, work: Callable[[object], Any]) -> None:
        await work(None)

    async def expire(factory: object, now: datetime) -> None:
        events.append("expired")

    popen: dict[str, Any] = {}

    def spawn(command: list[str], **options: Any) -> Any:
        popen.update(options, command=command)
        return SimpleNamespace(stdout=[])

    monkeypatch.setattr(cp, "new_session", session)
    monkeypatch.setattr(cp, "seed_marker", seed)
    monkeypatch.setattr(cp, "on_database", database)
    monkeypatch.setattr(cp, "expire_all_sessions", expire)
    monkeypatch.setattr(cp, "Popen", spawn)
    controller = pilot.launch(pilot.alpha)
    assert events == [("session", 990001), pilot.alpha.marker]
    assert popen["command"][0] == str(pilot.alpha.path / ".venv/bin/python")
    assert popen["cwd"] == pilot.alpha.path
    assert "DATABASE_URL" not in popen["env"]
    pilot.controllers.append(fake(pilot.beta))
    assert pilot.latest(pilot.alpha) is controller
    assert pilot.open_session(pilot.beta) == "synthetic"
    pilot.expire_sessions(pilot.alpha)
    assert events[-1] == "expired"


def test_app_check_covers_checkout_database_and_records(
    pilot: cp.Pilot, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = f"{pilot.alpha.marker} {cp.FIXED_HEADING}"
    monkeypatch.setattr(pilot, "open_session", lambda target: "synthetic")
    monkeypatch.setattr(cp, "fetch_history", lambda session: (200, page))
    world.containers = [container(pilot.alpha.path)]
    pilot.verify_app(pilot.alpha, other=pilot.beta)
    pilot.verify_app(pilot.alpha, other=pilot.beta, text=cp.FIXED_HEADING)
    with pytest.raises(cp.PilotError, match="does not show"):
        pilot.verify_app(pilot.alpha, other=pilot.beta, text="another heading")
    with pytest.raises(cp.PilotError, match="expected worktree's"):
        pilot.verify_app(pilot.beta, other=pilot.alpha)
    page += pilot.beta.marker
    with pytest.raises(cp.PilotError, match="leaks"):
        pilot.verify_app(pilot.alpha, other=pilot.beta)


def test_fix_changes_the_heading_of_the_real_template(pilot: cp.Pilot, world: World) -> None:
    source = (cp.REPO_ROOT / cp._HISTORY_TEMPLATE).read_text()
    template = pilot.alpha.path / cp._HISTORY_TEMPLATE
    template.parent.mkdir(parents=True)
    template.write_text(source)
    pilot.commit_fix(pilot.alpha)
    assert cp.FIXED_HEADING in template.read_text()
    assert "commit" in world.commands[-1]
    with pytest.raises(cp.PilotError, match="heading moved"):
        pilot.commit_fix(pilot.alpha)


def test_waiting_and_queue_order(pilot: cp.Pilot, world: World) -> None:
    owner, first, last = (fake(pilot.alpha, letter * 32) for letter in "123")
    write_queue(world, owner.session, first.session, last.session)
    pilot.check_queue(owner, [first, last])
    for expected in ((owner, [last, first]), (first, [last]), (owner, [first])):
        with pytest.raises(cp.PilotError, match="another owner or order"):
            pilot.check_queue(*expected)
    write_queue(world, None)
    with pytest.raises(cp.PilotError, match="another owner or order"):
        pilot.check_queue(owner, [])
    pilot.check_waiting(first)
    first.lines.append("review queue acquired")
    last.running = False
    for controller in (first, last):
        with pytest.raises(cp.PilotError, match="did not keep waiting"):
            pilot.check_waiting(controller)


def review_processes() -> list[cp.Process]:
    return [
        process(10, 1, 10, "python -m scripts.codex_review_browser"),
        process(11, 10, 11, "make start"),
        process(12, 11, 11, "docker compose watch"),
        process(13, 10, 10, "node driver"),
        process(14, 13, 14, "chrome --user-data-dir=/tmp/one"),
    ]


def test_browser_of_a_review_leaves_out_its_stack(pilot: cp.Pilot, world: World) -> None:
    world.processes = review_processes()
    browser = pilot.browser_of(fake(pilot.alpha))
    assert [each.pid for each in browser] == [13, 14]
    with pytest.raises(cp.PilotError, match="left its browser behind"):
        pilot.check_gone(browser)
    world.processes = world.processes[:3]
    pilot.check_gone(browser)
    with pytest.raises(cp.PilotError, match="has no browser"):
        pilot.browser_of(fake(pilot.alpha))


@pytest.fixture
def killed(world: World, monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, int]]:
    """Signals sent to groups and processes, which end them in the fake table."""
    sent: list[tuple[str, int]] = []

    def killpg(group: int, number: int) -> None:
        sent.append(("group", group))
        world.processes = [each for each in world.processes if each.group != group]

    def kill(pid: int, number: int) -> None:
        sent.append(("process", pid))
        world.processes = [each for each in world.processes if each.pid != pid]

    monkeypatch.setattr(
        cp, "os", SimpleNamespace(killpg=killpg, kill=kill, path=os.path, environ={})
    )
    return sent


def crashed(pilot: cp.Pilot, world: World) -> cp.Stack:
    world.processes = review_processes()
    world.containers = [container(pilot.alpha.path), container("/elsewhere", id=OTHER_APP)]
    controller = fake(pilot.alpha)

    def orphan() -> None:
        world.processes = [replace(each, parent=1) for each in world.processes[1:3]]

    controller.on_signal = orphan
    pilot.controllers.append(controller)
    dead = pilot.crash(controller)
    assert controller.signals == [signal.SIGKILL]
    return dead


def test_crash_then_recovery_stops_only_the_dead_reviews_services(
    pilot: cp.Pilot, world: World, killed: list[tuple[str, int]]
) -> None:
    dead = crashed(pilot, world)
    pilot.check_services_unchanged(dead)
    write_queue(world, "9" * 32)
    with pytest.raises(cp.PilotError, match="alive or another one"):
        pilot.recover(dead)
    assert killed == []
    write_queue(world, SESSION)
    pilot.recover(dead)
    assert killed == [("group", 11)]
    assert [row.id for row in world.containers] == [OTHER_APP]
    assert ["docker", "stop", APP] in world.commands
    assert pilot.stacks == []


def test_no_waiter_can_take_the_slot_during_recovery(
    pilot: cp.Pilot, world: World, killed: list[tuple[str, int]], monkeypatch: pytest.MonkeyPatch
) -> None:
    dead = crashed(pilot, world)
    write_queue(world, SESSION, "9" * 32)
    held: dict[str, bool] = {}
    plain = world.run

    def watched(args: Sequence[str], **options: Any) -> str:
        with (world.root / ".git/review-queue/queue.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                held[" ".join(args[:2])] = False
            except BlockingIOError:
                held[" ".join(args[:2])] = True
        return plain(args, **options)

    monkeypatch.setattr(pilot, "run", watched)
    pilot.recover(dead)
    # A stopped container frees the slot but blocks the next start until it is removed.
    assert held["docker stop"]
    assert held["docker rm"]
    state = pilot.queue()
    assert state.owner is not None
    assert state.owner.session == SESSION
    assert [waiter.session for waiter in state.waiters] == ["9" * 32]


def test_crash_is_refused_without_proven_services(pilot: cp.Pilot, world: World) -> None:
    world.processes = review_processes()
    world.containers = [container("/elsewhere")]
    controller = fake(pilot.alpha)
    with pytest.raises(cp.PilotError, match="cannot prove"):
        pilot.crash(controller)
    assert controller.signals == []


def test_a_reused_process_number_is_never_signalled(
    pilot: cp.Pilot, world: World, killed: list[tuple[str, int]]
) -> None:
    recorded = review_processes()[1:3]
    world.processes = [replace(each, started="Wed Dec 23 20:00:00 2026") for each in recorded]
    pilot._stop_processes(recorded)
    assert killed == []


def test_services_that_stay_are_reported(
    pilot: cp.Pilot, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.processes = review_processes()[1:3]
    monkeypatch.setattr(cp, "os", SimpleNamespace(killpg=lambda group, number: None))
    with pytest.raises(cp.PilotError, match="still running"):
        pilot._stop_processes(world.processes)
    world.containers = [container(pilot.alpha.path)]
    world.stuck = True
    with pytest.raises(cp.PilotError, match="still there"):
        pilot._remove_containers(pilot.alpha, {SESSION})


@pytest.mark.parametrize("refused", ["docker stop", "docker rm"])
def test_a_container_that_removes_itself_is_no_failure(
    pilot: cp.Pilot, world: World, clock: Clock, monkeypatch: pytest.MonkeyPatch, refused: str
) -> None:
    """A one-off container can go between the listing and the command that names it."""
    world.containers = [container(pilot.alpha.path)]
    world.fails = refused
    world.stuck = True

    def sleep(seconds: float) -> None:
        clock.now += seconds
        world.containers = []

    monkeypatch.setattr(clock, "sleep", sleep)
    pilot._remove_containers(pilot.alpha, {SESSION})
    assert world.containers == []


class External:
    def __init__(self, command: list[str], **options: Any) -> None:
        self.command, self.options = command, options
        self.pid = 30
        self.code: int | None = None

    def poll(self) -> int | None:
        return self.code

    def wait(self, timeout: float) -> int:
        return 0


def test_external_stack_is_a_plain_make_start(
    pilot: cp.Pilot,
    world: World,
    killed: list[tuple[str, int]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cp, "Popen", External)
    monkeypatch.setattr(review, "healthy", lambda: True)
    world.processes = [process(30, 1, 30, "make start"), process(31, 30, 30, "docker compose")]
    app = container(pilot.alpha.path, marker="")
    # Without the worker the stack is still starting, so its snapshot would change by itself.
    world.containers = [app]
    with pytest.raises(cp.PilotError, match="did not start"):
        pilot.start_external(pilot.alpha)
    assert pilot.stacks == [world.processes]
    pilot.stacks.clear()
    world.containers += [
        replace(app, id=letter * 64, name=f"ai-trainer-{name}-1", service=name)
        for letter, name in (("1", "ingest"), ("2", "storage"))
    ]
    stack = pilot.start_external(pilot.alpha)
    assert cast(External, pilot.external).command == ["make", "start"]
    assert set(stack.containers) == {APP, "1" * 64, "2" * 64}
    pilot.check_services_unchanged(stack)
    world.started = "later"
    with pytest.raises(cp.PilotError, match="restarted"):
        pilot.check_services_unchanged(stack)
    pilot.stop_external(stack)
    assert (killed, world.containers, pilot.stacks) == ([("group", 30)], [], [])

    class Failing(External):
        def poll(self) -> int:
            return 2

    monkeypatch.setattr(cp, "Popen", Failing)
    world.containers = [app] + [
        replace(app, id=letter * 64, name=f"ai-trainer-{name}-1", service=name)
        for letter, name in (("1", "ingest"), ("2", "storage"))
    ]
    with pytest.raises(
        cp.PilotError, match=r"ended while starting \(exit 2, running: app, ingest, storage\)"
    ):
        pilot.start_external(pilot.alpha)


# --- Teardown ---


def make_everything(pilot: cp.Pilot, world: World) -> None:
    pilot.postgres = cp.snapshot(world.run, [cp.POSTGRES])
    pilot.made = [pilot.alpha, pilot.beta]
    for target in pilot.made:
        target.path.mkdir()
        world.worktrees.add(str(target.path))
        world.branches.add(target.branch)
        cast(FakeDatabases, pilot.databases).names.update(target.databases)


def test_close_removes_only_what_the_pilot_made(
    pilot: cp.Pilot, world: World, killed: list[tuple[str, int]]
) -> None:
    make_everything(pilot, world)
    dead = crashed(pilot, world)
    waiter = fake(pilot.beta, "7" * 32, pid=40)
    pilot.controllers.append(waiter)
    strangers = {"main", "other/351-ticket"}
    world.branches |= strangers
    world.worktrees.add("/elsewhere")
    databases = cast(FakeDatabases, pilot.databases)
    databases.names |= {"ai_trainer", "ai_trainer_wt351"}
    write_queue(world, SESSION, "7" * 32, "8" * 32)
    pilot.close()
    assert waiter.signals == [signal.SIGTERM]
    assert killed == [("group", dead.processes[0].group)]
    assert [row.checkout for row in world.containers] == ["/elsewhere"]
    assert world.branches == strangers
    assert world.worktrees == {"/elsewhere"}
    assert not any(target.path.exists() for target in pilot.targets)
    assert databases.names == {"ai_trainer", "ai_trainer_wt351"}
    state = pilot.queue()
    assert state.owner is None
    assert [each.session for each in state.waiters] == ["8" * 32]
    assert results(pilot)[-2:] == [
        ("nothing is left behind", "PASS"),
        ("shared postgres is unchanged after cleanup", "PASS"),
    ]


def test_close_goes_on_after_a_failed_step_and_hides_driver_messages(
    pilot: cp.Pilot, world: World
) -> None:
    make_everything(pilot, world)
    world.fails = f"git worktree remove --force --force {pilot.alpha.path}"
    with pytest.raises(cp.PilotError) as raised:
        pilot.close()
    message = str(raised.value)
    assert "remove a worktree (CommandError)" in message
    assert "check for leftovers (PilotError: something is left behind)" in message
    assert "synthetic-password" not in message
    assert world.worktrees == {str(pilot.alpha.path)}
    assert cast(FakeDatabases, pilot.databases).names == set()
    assert results(pilot) == [("nothing is left behind", "FAIL")]


@pytest.mark.parametrize("leftover", ["reservation", "container"])
def test_leftovers_are_found(pilot: cp.Pilot, world: World, leftover: str) -> None:
    pilot.controllers.append(fake(pilot.alpha))
    if leftover == "reservation":
        write_queue(world, None, SESSION)
    else:
        world.containers = [container(pilot.alpha.path, marker="6" * 32)]
    with pytest.raises(cp.PilotError, match="left behind"):
        pilot._check_clean()


def test_a_deaf_controller_is_killed_and_its_browser_closed(
    pilot: cp.Pilot, world: World, killed: list[tuple[str, int]]
) -> None:
    world.processes = review_processes()
    controller = fake(pilot.alpha)
    controller.deaf = True
    pilot.controllers.append(controller)
    pilot.close()
    assert controller.signals == [signal.SIGTERM, signal.SIGKILL]
    assert killed == [("group", 11), ("process", 13), ("process", 14)]


def test_nothing_made_means_nothing_touched(pilot: cp.Pilot, world: World) -> None:
    pilot.close()
    assert not [c for c in world.commands if c[0] == "docker" or c[:2] == ["git", "branch"]]


# --- The whole run ---


@pytest.fixture
def whole_run(world: World, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    events: list[str] = []
    monkeypatch.setattr(worktree, "subprocess_run", world.run)
    monkeypatch.setattr(cp, "EVIDENCE_ROOT", world.root / "runs")
    monkeypatch.setattr(cp, "base_database_url", lambda root: BASE_URL)
    monkeypatch.setattr(worktree, "PostgresDatabases", lambda url: FakeDatabases())
    monkeypatch.setattr(review, "defer_cancellation", nullcontext)
    monkeypatch.setattr(cp.Pilot, "preflight", lambda self: events.append("preflight"))
    monkeypatch.setattr(cp.Pilot, "create", lambda self, url: events.append("create"))
    monkeypatch.setattr(cp.Pilot, "close", lambda self: events.append("close"))
    return events


def test_a_terminated_run_still_cleans_up(whole_run: list[str]) -> None:
    before = signal.getsignal(signal.SIGTERM)
    with pytest.raises(KeyboardInterrupt), cp.running_pilot(attended=True):
        signal.raise_signal(signal.SIGTERM)
    assert whole_run == ["preflight", "create", "close"]
    assert signal.getsignal(signal.SIGTERM) == before


def test_an_ignored_interrupt_is_not_passed_on_to_the_reviews(whole_run: list[str]) -> None:
    """A shell starts background jobs with SIGINT ignored, and a child inherits that."""
    script = "import signal; print(signal.getsignal(signal.SIGINT) is signal.SIG_IGN)"
    before = signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        with cp.running_pilot(attended=False):
            child = subprocess.check_output([sys.executable, "-c", script], text=True)
        assert signal.getsignal(signal.SIGINT) is signal.SIG_IGN
    finally:
        signal.signal(signal.SIGINT, before)
    assert child == "False\n"


def test_cleanup_commands_survive_a_second_interrupt(
    whole_run: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ctrl-C reaches the terminal's whole process group, so they run outside it."""
    script = "import os; print(os.getpgrp())"
    groups: list[str] = []

    def close(pilot: cp.Pilot) -> None:
        for run in (pilot.run, worktree.subprocess_run):
            groups.append(run([sys.executable, "-c", script]).strip())
        with pytest.raises(worktree.CommandError, match="synthetic failure"):
            pilot.run([sys.executable, "-c", "raise SystemExit('synthetic failure')"])

    monkeypatch.setattr(cp.Pilot, "close", close)
    before = worktree.subprocess_run
    with cp.running_pilot(attended=False):
        pass
    assert len(groups) == 2
    assert str(os.getpgrp()) not in groups
    assert worktree.subprocess_run is before


def test_an_interrupted_creation_is_cleaned_up_and_a_refusal_is_not(
    whole_run: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def interrupted(self: cp.Pilot, url: str) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(cp.Pilot, "create", interrupted)
    with pytest.raises(KeyboardInterrupt), cp.running_pilot(attended=False):
        raise NotImplementedError
    assert whole_run == ["preflight", "close"]
    whole_run.clear()

    def refuse(self: cp.Pilot) -> None:
        raise cp.PilotError("the review queue is in use")

    monkeypatch.setattr(cp.Pilot, "preflight", refuse)
    with pytest.raises(cp.PilotError), cp.running_pilot(attended=False):
        raise NotImplementedError
    assert whole_run == []


def test_the_pilot_is_skipped_unless_asked_for() -> None:
    env = {name: value for name, value in os.environ.items() if not name.startswith("CODEX_PILOT")}
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-n", "0", "-q", "tests/e2e/test_codex_review_pilot.py"],
        cwd=cp.REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stdout
    assert "4 skipped" in done.stdout
