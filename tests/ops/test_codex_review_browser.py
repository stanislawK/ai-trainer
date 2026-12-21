"""Codex review CLI safety and resource ownership."""

import json
import os
import runpy
import signal
import sys
import time
from collections.abc import Sequence
from contextlib import nullcontext
from pathlib import Path
from subprocess import DEVNULL
from types import SimpleNamespace
from typing import Any, Protocol

import pytest

from scripts import codex_review_browser as review
from scripts import worktree


def test_review_redacts_cookie_from_failure_output(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sentinel = "synthetic-secret-sentinel"

    def failure(scenarios: list[str]) -> None:
        raise RuntimeError(f'{{"name":"session_id","value":"{sentinel}"}}')

    monkeypatch.setattr(review, "run_review", failure)
    assert review.main([]) == 1
    out, err = capsys.readouterr()
    leaked = sentinel in out + err or "session_id" in out + err
    assert not leaked
    assert "review failed" in err


APP_ID = "a" * 64
STORAGE_ID = "b" * 64


class LocalStack:
    """Fake the OS boundaries, including a DB that predates this reservation."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.events: list[str] = []
        self.endings = ["approve"]
        self.problem = ""
        self.running = False
        self.present = False
        self.storage_owner: Path | None = None
        self.owner_label: str | None = None
        self.removed: list[list[str]] = []
        self.independent: dict[str, str] = {}
        self.stopped: list[str] = []
        self.child_env: dict[str, str] = {}
        self.debug_at_launch: set[str] = set()

    def command(self, args: Sequence[str], **kwargs: object) -> str:
        if args[0] == "git":
            return str(self.path)
        if args[:2] == ["docker", "ps"]:
            marker = self.child_env.get("AI_TRAINER_REVIEW_ID", "")
            state = "running" if self.running else "exited"
            rows = [
                ["d" * 64, "ai-trainer-db-1", "running", "ai-trainer", "db", "False", "", "/shared"]
            ]
            if self.running or self.present:
                owner = "/elsewhere" if self.problem == "conflict" else str(self.path)
                if self.owner_label is not None:
                    owner = self.owner_label
                row = [
                    APP_ID,
                    "ai-trainer-app-1",
                    state,
                    "ai-trainer",
                    "app",
                    "False",
                    marker,
                    owner,
                ]
                if self.problem == "unmarked":
                    row[6] = ""
                if self.problem == "wrong-marker":
                    row[6] = "f" * 32
                if self.problem == "wrong-project":
                    row[3] = "another"
                if self.problem == "wrong-service":
                    row[4] = "ingest"
                if self.problem == "bad-id":
                    row[0] = "not-an-id"
                rows.append(row)
            if self.storage_owner:
                rows.append(
                    [
                        STORAGE_ID,
                        "ai-trainer-storage-1",
                        state,
                        "ai-trainer",
                        "storage",
                        "False",
                        marker,
                        str(self.storage_owner),
                    ]
                )
            if self.problem == "late-existing" and not self.independent:
                rows.append(
                    [
                        "c" * 64,
                        "ai-trainer-ingest-1",
                        "exited",
                        "ai-trainer",
                        "ingest",
                        "False",
                        "",
                        str(self.path),
                    ]
                )
            for key, name in self.independent.items():
                job = key == "job-id"
                rows.append(
                    [
                        ("e" if job else "c") * 64,
                        name,
                        "running",
                        "ai-trainer",
                        "app" if job else "ingest",
                        str(job),
                        "",
                        str(self.path),
                    ]
                )
            return "\n".join(json.dumps(row) for row in rows)
        if args[0] == "make":
            if self.problem == "wrong-checkout":
                return "other"
            return "self" if self.running else "none"
        if args[:2] == ["docker", "exec"]:
            assert args[2] == APP_ID
            if self.problem == "vanished":
                self.running = self.present = False
            return "ai_trainer_wt777" if self.problem != "wrong-db" else "other"
        if args[:2] == ["docker", "stop"]:
            self.stopped.extend(args[2:])
            assert args[2:] == ([APP_ID, STORAGE_ID] if self.storage_owner else [APP_ID])
            self.events.append("stop")
            self.running = self.problem == "stuck"
            return ""
        if args[:2] == ["docker", "rm"]:
            assert not self.running
            self.removed.append(list(args[2:]))
            if self.problem != "remove-failed":
                self.present = False
                self.storage_owner = None
            return ""
        raise AssertionError(args)

    def start(self, args: list[str], **kwargs: Any) -> SimpleNamespace:
        assert args == ["make", "start"]
        assert kwargs["stdout"] == kwargs["stderr"] == DEVNULL
        assert kwargs["start_new_session"]
        self.child_env = kwargs.get("env", dict(os.environ))
        self.events.extend(["reserve", "start"])
        if self.problem == "spawn-int":
            signal.raise_signal(signal.SIGINT)
        if self.problem == "spawn-term":
            signal.raise_signal(signal.SIGTERM)
        self.running = self.present = True
        if self.problem.startswith("during-"):
            self.independent["worker-id"] = "ai-trainer-ingest-1"
        if self.problem == "early-exit":
            self.independent["job-id"] = "ai-trainer-app-run-012345"
        if self.problem in {"storage", "remove-failed"} and self.storage_owner is None:
            self.storage_owner = self.path
        return SimpleNamespace(
            pid=123,
            wait=lambda **kw: 0,
            poll=self.poll,
        )

    def poll(self) -> int | None:
        if self.problem == "during-interrupt":
            raise KeyboardInterrupt
        return 1 if self.problem in {"early-exit", "during-failure"} else None

    def browser(self, **kwargs: Any) -> SimpleNamespace:
        self.debug_at_launch = {"DEBUG", "DEBUG_FILE", "DEBUGP", "PWDEBUG"}.intersection(os.environ)
        assert not kwargs["headless"]
        if self.problem == "browser":
            raise RuntimeError
        if self.problem == "interrupt-launch":
            raise KeyboardInterrupt
        self.events.append("open")
        return SimpleNamespace(close=self.close)

    def close(self) -> None:
        self.events.append("close")
        if self.problem == "terminate-close":
            signal.raise_signal(signal.SIGTERM)
        if self.problem == "close":
            raise RuntimeError
        if self.problem == "ownership-changed":
            self.problem = "conflict"

    def history(self, browser: object) -> SimpleNamespace:
        if self.problem == "setup-failure":
            raise RuntimeError
        self.events.append("history")
        return SimpleNamespace(bring_to_front=lambda: self.events.append("focus"))

    def read(self) -> str:
        if self.problem in {"oneoff", "new-service"}:
            self.independent["job-id"] = "ai-trainer-app-run-deadbeef"
        if self.problem in {"new-service", "late-existing"}:
            self.independent["worker-id"] = "ai-trainer-ingest-1"
        if self.problem == "terminate":
            signal.raise_signal(signal.SIGTERM)
        if self.problem == "interrupt":
            raise KeyboardInterrupt
        if self.problem == "eof":
            raise EOFError
        return self.endings.pop(0)


@pytest.fixture
def stack(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> LocalStack:
    fake = LocalStack(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(worktree, "subprocess_run", fake.command)
    monkeypatch.setattr(worktree, "review_resources_free", lambda *a, **k: not fake.running)
    original = worktree.ReviewQueue.release

    def release(queue: worktree.ReviewQueue, request: worktree.ReviewRequest) -> None:
        assert request.owner_pid == os.getpid()
        original(queue, request)
        fake.events.append("release")

    monkeypatch.setattr(worktree.ReviewQueue, "release", release)
    monkeypatch.setattr(
        review,
        "ticket_settings",
        lambda: SimpleNamespace(database_url="postgresql+psycopg://localhost/ai_trainer_wt777"),
    )
    monkeypatch.setattr(review, "Popen", fake.start, raising=False)
    monkeypatch.setattr(os, "killpg", lambda pid, sig: fake.events.append("watch-stop"))
    monkeypatch.setattr(review, "healthy", lambda: fake.problem != "unhealthy", raising=False)
    monkeypatch.setattr(
        review,
        "sync_playwright",
        lambda: nullcontext(SimpleNamespace(chromium=SimpleNamespace(launch=fake.browser))),
        raising=False,
    )
    monkeypatch.setattr(review, "open_history", fake.history)
    monkeypatch.setattr("builtins.input", fake.read)
    return fake


@pytest.mark.parametrize(
    "ending",
    [
        "approve",
        "cancel",
        "rebuild",
        "setup-failure",
        "ownership-changed",
        "terminate",
        "interrupt",
        "eof",
    ],
)
def test_review_cleanup_orders_owned_resources(stack: LocalStack, ending: str) -> None:
    stack.problem = ending
    stack.endings = [ending]
    result = review.main([])
    assert stack.events[:3] == ["reserve", "start", "open"]
    if ending == "ownership-changed":
        assert result != 0
        assert "close" in stack.events
        assert "stop" not in stack.events
        assert "release" not in stack.events
    else:
        assert stack.events[-4:] == ["close", "watch-stop", "stop", "release"]
        assert (result == 0) == (ending in {"approve", "cancel", "rebuild"})


@pytest.mark.parametrize("problem", ["wrong-db", "early-exit", "browser", "wrong-checkout"])
def test_failed_start_releases_owned_stack(
    stack: LocalStack, problem: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack.problem = problem
    if problem == "early-exit":

        def exited(pid: int, sig: int) -> None:
            raise ProcessLookupError

        monkeypatch.setattr(os, "killpg", exited)
    assert review.main([]) == 1
    assert "open" not in stack.events
    assert stack.events[-2:] == ["stop", "release"]


@pytest.mark.parametrize("problem", ["stuck", "close"])
def test_teardown_failure_keeps_reservation(stack: LocalStack, problem: str) -> None:
    stack.problem = problem
    assert review.main([]) == 1
    assert "close" in stack.events
    assert "release" not in stack.events
    assert ("stop" in stack.events) == (problem == "stuck")


def test_refresh_rechecks_baseline(stack: LocalStack, monkeypatch: pytest.MonkeyPatch) -> None:
    stack.endings = ["refresh", "approve"]
    monkeypatch.setattr(review, "open_scenario", lambda _, name: stack.events.append(name))
    monkeypatch.setattr(review, "verify_history", lambda _: stack.events.append("verify"))
    monkeypatch.setattr(review, "verify_scenario", lambda *_: None, raising=False)
    assert review.main(["pending"]) == 0
    assert stack.events[3:8] == ["history", "pending", "focus", "verify", "focus"]


def test_queue_failure_never_touches_services(
    stack: LocalStack, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unavailable(*args: object, **kwargs: object) -> bool:
        raise OSError

    monkeypatch.setattr(worktree, "review_resources_free", unavailable)
    assert review.main([]) == 1
    assert stack.events == []


def test_racing_stack_is_preserved(stack: LocalStack, monkeypatch: pytest.MonkeyPatch) -> None:
    original = worktree.ReviewQueue.check

    def race(queue: worktree.ReviewQueue, request: worktree.ReviewRequest) -> None:
        original(queue, request)
        stack.running = True

    monkeypatch.setattr(worktree.ReviewQueue, "check", race)
    assert review.main([]) == 1
    assert stack.events == []
    assert stack.running


@pytest.mark.parametrize(
    "url",
    ["postgresql+psycopg://foreign/ai_trainer_wt777", "postgresql+psycopg://localhost/ai_trainer"],
)
def test_rejects_non_ticket_database(url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv("PUBLIC_BASE_URL", review.BASE)
    with pytest.raises(ValueError, match="matching local ticket"):
        review.ticket_settings()


def test_health_failure_then_success(stack: LocalStack, monkeypatch: pytest.MonkeyPatch) -> None:
    attempts = iter([False, True])
    monkeypatch.setattr(review, "healthy", lambda: next(attempts))
    monkeypatch.setattr(time, "sleep", lambda _: None)
    assert review.main([]) == 0


def test_health_probe_uses_local_app(monkeypatch: pytest.MonkeyPatch) -> None:
    def probe(url: str, timeout: int) -> object:
        assert url == "http://localhost:8000/health"
        return nullcontext(SimpleNamespace(status=200))

    def refused(url: str, timeout: int) -> object:
        raise ConnectionRefusedError

    monkeypatch.setattr(review, "urlopen", probe)
    assert review.healthy()
    monkeypatch.setattr(review, "urlopen", refused)
    assert not review.healthy()


def test_cli_disables_driver_debug_output(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEBUG", "pw:protocol")
    monkeypatch.setenv("PWDEBUG", "1")
    monkeypatch.setenv("DEBUGP", "pw:protocol")
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://localhost/ai_trainer")
    monkeypatch.setattr(sys, "argv", ["codex_review_browser.py", "--also", "empty"])
    with pytest.raises(SystemExit) as result:
        runpy.run_path(review.__file__, run_name="__main__")
    assert result.value.code == 1
    debug_switches = {"DEBUG", "PWDEBUG", "DEBUGP"}
    remaining = debug_switches.intersection(os.environ)
    assert not remaining


async def test_new_pending_identity_is_never_activated(
    stack: LocalStack, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Identity(Protocol):
        @property
        def status(self) -> str: ...

        @property
        def email(self) -> str: ...

    created: list[Identity] = []

    class Users:
        async def get_by_sub(self, sub: str) -> None:
            return None

        async def create(self, user: Identity) -> None:
            created.append(user)
            raise RuntimeError("stop before session creation")

    monkeypatch.setattr(review, "SqlAlchemyUsersRepository", lambda _: Users())
    with pytest.raises(RuntimeError, match="stop before session creation"):
        await review.scenario_session("pending")
    assert len(created) == 1
    assert created[0].status == "pending"
    assert created[0].email == review.PENDING_EMAIL


def test_queue_recognizes_only_the_missing_app(monkeypatch: pytest.MonkeyPatch) -> None:
    message = "error: no such object: ai-trainer-app-1"

    def probe(args: Sequence[str], **kwargs: object) -> str:
        if args[:2] == ["docker", "inspect"]:
            raise worktree.CommandError(args, message)
        if args[0] == "make":
            return "none"
        assert args[:2] == ["docker", "ps"]
        return ""

    monkeypatch.setattr(worktree, "subprocess_run", probe)
    monkeypatch.setattr(worktree, "review_port_free", lambda _: True)
    request = worktree.ReviewRequest("/checkout", "review", None)
    assert review.available(request)
    for message in ("error: no such object: ai-trainer-app-10", "permission denied"):
        with pytest.raises(worktree.CommandError, match=message):
            review.available(request)


def test_interrupted_close_holds_stack_and_reservation(stack: LocalStack) -> None:
    stack.problem = "terminate-close"
    assert review.main([]) == 1
    assert stack.events[-1] == "close"
    assert stack.running


@pytest.mark.parametrize("label", ["", ".", "worktree/.."])
def test_unverified_owner_cannot_stop_containers(stack: LocalStack, label: str) -> None:
    stack.owner_label = label
    assert review.main([]) == 1
    assert "stop" not in stack.events
    assert "release" not in stack.events


def test_second_worktree_gets_fresh_storage_container(
    stack: LocalStack, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack.problem = "storage"
    stack.endings = ["approve", "approve"]
    assert review.main([]) == 0
    stack.path = stack.path / "second"
    stack.path.mkdir()
    monkeypatch.chdir(stack.path)
    assert review.main([]) == 0
    assert stack.removed == [[APP_ID, STORAGE_ID], [APP_ID, STORAGE_ID]]
    assert stack.events.count("release") == 2


def test_stopped_container_left_over_keeps_reservation(stack: LocalStack) -> None:
    stack.problem = "remove-failed"
    assert review.main([]) == 1
    assert stack.removed == [[APP_ID, STORAGE_ID]]
    assert "release" not in stack.events


@pytest.mark.parametrize("problem", ["oneoff", "new-service", "early-exit", "late-existing"])
def test_cleanup_targets_only_recorded_review_services(stack: LocalStack, problem: str) -> None:
    stack.problem = problem
    result = review.main([])
    if problem == "late-existing":
        assert result == 1
        assert "start" not in stack.events
        assert not stack.stopped
        assert not stack.removed
        return
    assert stack.stopped == [APP_ID]
    assert stack.removed == [[APP_ID]]
    assert (result == 0) == (problem == "oneoff")
    # A new shared service prevents a safe handoff. A one-off alone does not.
    assert ("release" in stack.events) == (problem not in {"new-service", "late-existing"})


def test_stopped_foreign_storage_blocks_start_without_removal(stack: LocalStack) -> None:
    stack.storage_owner = Path("/other/checkout")
    assert review.main([]) == 1
    assert "start" not in stack.events
    assert not stack.stopped
    assert not stack.removed
    assert stack.storage_owner == Path("/other/checkout")
    assert "release" in stack.events


def test_a_oneoff_cannot_claim_a_reserved_service_name(stack: LocalStack) -> None:
    stack.independent["job-id"] = "ai-trainer-storage-1"
    assert review.main([]) == 1
    assert "start" not in stack.events
    assert not stack.stopped
    assert not stack.removed


def test_missing_app_at_ownership_capture_never_opens_browser(stack: LocalStack) -> None:
    stack.problem = "vanished"
    assert review.main([]) == 1
    assert "open" not in stack.events
    assert stack.events[-1] == "release"


@pytest.mark.parametrize("stage", ["ready", "failure", "interrupt"])
def test_same_checkout_race_never_claims_an_independent_worker(
    stack: LocalStack, stage: str
) -> None:
    stack.problem = f"during-{stage}"
    assert review.main([]) == 1
    assert stack.stopped == [APP_ID]
    assert stack.removed == [[APP_ID]]
    assert "open" not in stack.events
    assert "release" not in stack.events


def test_make_start_uses_a_private_marker_and_fixed_compose_project(
    stack: LocalStack, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "competing-project")
    monkeypatch.setenv("AI_TRAINER_REVIEW_ID", "inherited")
    monkeypatch.setenv("MAKEFLAGS", "COMPOSE_PROJECT_NAME=other")
    stack.endings = ["approve", "approve"]
    assert review.main([]) == 0
    assert stack.child_env["COMPOSE_PROJECT_NAME"] == "ai-trainer"
    assert "MAKEFLAGS" not in stack.child_env
    marker = stack.child_env["AI_TRAINER_REVIEW_ID"]
    assert len(marker) == 32
    assert review.main([]) == 0
    assert stack.child_env["AI_TRAINER_REVIEW_ID"] != marker
    assert os.environ["AI_TRAINER_REVIEW_ID"] == "inherited"


def test_direct_preview_disables_driver_debug_before_launch(
    stack: LocalStack, monkeypatch: pytest.MonkeyPatch
) -> None:
    for key in ("DEBUG", "DEBUGP", "DEBUG_FILE", "PWDEBUG"):
        monkeypatch.setenv(key, "enabled")
    assert review.main([]) == 0
    assert not stack.debug_at_launch


async def test_pending_signup_race_rereads_and_validates_the_winner(
    stack: LocalStack, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Users:
        reads = 0

        async def get_by_sub(self, sub: str) -> SimpleNamespace | None:
            self.reads += 1
            if self.reads == 1:
                return None
            return SimpleNamespace(email=review.PENDING_EMAIL, status="active")

        async def create(self, user: object) -> None:
            from scripts import dev_session

            raise vars(dev_session)["UserAlreadyExistsError"]("dev-history-pending")

    users = Users()
    monkeypatch.setattr(review, "SqlAlchemyUsersRepository", lambda _: users)
    with pytest.raises(ValueError, match="Unexpected review identity"):
        await review.scenario_session("pending")
    assert users.reads == 2


@pytest.mark.parametrize(
    "problem", ["unmarked", "wrong-marker", "wrong-project", "wrong-service", "bad-id"]
)
def test_ambiguous_services_are_never_claimed(stack: LocalStack, problem: str) -> None:
    stack.problem = problem
    assert review.main([]) == 1
    assert "open" not in stack.events
    assert not stack.stopped
    assert not stack.removed
    assert "release" not in stack.events


def test_interrupted_launch_holds_slot_on_unconfirmed_browser_close(stack: LocalStack) -> None:
    stack.problem = "interrupt-launch"
    assert review.main([]) == 1
    assert stack.running
    assert "release" not in stack.events


@pytest.mark.parametrize("problem", ["spawn-term", "spawn-int"])
def test_cancellation_during_spawn_reaps_child_before_release(
    stack: LocalStack, problem: str
) -> None:
    stack.problem = problem
    assert review.main([]) == 1
    assert stack.events == ["reserve", "start", "watch-stop", "stop", "release"]


def test_review_startup_verifies_each_service_before_start_and_watch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    marker = "a" * 32
    monkeypatch.setenv("AI_TRAINER_REVIEW_ID", marker)
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "ai-trainer")
    inventory: list[review.Container] = []
    monkeypatch.setattr(review, "containers", lambda: inventory)
    review.check_start("empty")
    with pytest.raises(RuntimeError, match="Unexpected Compose"):
        review.check_start("created")

    def services(state: str, app_marker: str) -> list[review.Container]:
        return [
            review.Container(
                f"{number:064x}",
                f"ai-trainer-{name}-1",
                state,
                "ai-trainer",
                name,
                "False",
                app_marker if name == "app" else marker,
                str(Path.cwd()),
            )
            for number, name in enumerate(review.REVIEW_SERVICES)
        ]

    inventory = services("created", marker)
    review.check_start("created")
    with pytest.raises(RuntimeError, match="app is not running"):
        review.check_start("running")
    for stage in ("created", "running"):
        inventory = services("running", "other")
        with pytest.raises(RuntimeError, match="Unexpected Compose"):
            review.check_start(stage)
    inventory = services("running", marker)
    review.check_start("running")
    monkeypatch.setenv("AI_TRAINER_REVIEW_ID", "")
    with pytest.raises(RuntimeError, match="Invalid review reservation"):
        review.check_start("empty")
