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
from typing import Any, Protocol, cast

import pytest
from PIL import Image
from playwright.sync_api import Browser, Page
from playwright.sync_api import Error as PlaywrightError

from scripts import codex_review_browser as review
from scripts import design_studio, worktree
from scripts import seed_acceptance_history as seed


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
        return self.page()

    def page(self) -> SimpleNamespace:
        return SimpleNamespace(
            bring_to_front=lambda: self.events.append("focus"),
            url=review.HISTORY + "/synthetic",
            is_closed=lambda: False,
            screenshot=lambda path, **_: Image.new("RGB", (5, 5)).save(path),
        )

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
    monkeypatch.setattr(review, "authenticate", lambda *_: None)
    monkeypatch.setattr(review, "open_scenario", lambda *_: fake.page())
    monkeypatch.setattr(review, "revision", lambda _: "revision")
    monkeypatch.setattr(review, "exercise_history", lambda *_: {})
    monkeypatch.setattr(review, "check_history", lambda _: True)
    monkeypatch.setattr(review, "check_scenario", lambda *_: True)
    monkeypatch.setattr("builtins.input", fake.read)
    monkeypatch.setattr(review, "PORT_WAIT_SECONDS", 0.0)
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

    def scenario(_: object, name: str) -> SimpleNamespace:
        stack.events.append(name)
        return stack.page()

    monkeypatch.setattr(review, "open_scenario", scenario)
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


def test_review_rejects_missing_evidence(
    stack: LocalStack, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = []

    def read() -> str:
        calls.append("request")
        if len(calls) == 1:
            for path in stack.path.rglob("first-decision.png"):
                path.unlink()
            return "approve"
        return "cancel"

    monkeypatch.setattr("builtins.input", read)
    assert review.main([]) == 0
    assert len(calls) == 2
    assert not list(stack.path.rglob("approval.json"))


def test_mock_review_requires_four_labeled_comparisons(
    stack: LocalStack, monkeypatch: pytest.MonkeyPatch
) -> None:
    references = {device: ("native", "/mocks/example.html") for device in ("phone", "desktop")}
    monkeypatch.setattr(design_studio, "resolve_design", lambda *_: references)

    missing = False

    def screenshot(
        *args: object, size: tuple[int, int], path: Path, **kwargs: object
    ) -> dict[str, object]:
        if missing and size == (1440, 900) and kwargs["theme"] == "trainer-light":
            return {"ready": False, "source": "native", "error": "TimeoutError"}
        Image.new("RGB", size).save(path)
        return {
            "ready": True,
            "viewport": f"{size[0]}x{size[1]}",
            "theme": kwargs["theme"],
            "source": kwargs.get("source", "app"),
        }

    monkeypatch.setattr(design_studio, "_capture_page", screenshot)
    options = review.ReviewOptions(
        mock="Example", frame=".frame-{device_short}-{theme}", changed="The header"
    )
    request = worktree.ReviewRequest(str(stack.path), "review", 8010)
    paths = review.capture_comparisons(
        cast(Browser, SimpleNamespace()), request, options, review.HISTORY, "777"
    )
    expected = {
        f"example-compare-{size}-{theme}.png"
        for size in ("390x844", "1440x900")
        for theme in ("trainer-dark", "trainer-light")
    }
    assert {path.name for path in paths if "-compare-" in path.name} == expected
    assert len(paths) == 12
    html = design_studio.render_compare_page(stack.path, "777")
    assert html is not None
    assert "Curtain slider" in html
    for size in ("390x844", "1440x900"):
        for theme in ("trainer-dark", "trainer-light"):
            assert f"example · {size} · {theme}" in html
    missing = True
    with pytest.raises(review.ReviewError, match=r"incomplete for native.*TimeoutError"):
        review.capture_comparisons(
            cast(Browser, SimpleNamespace()), request, options, review.HISTORY, "777"
        )
    assert not (
        stack.path / ".acceptance/777/parity/example-compare-1440x900-trainer-light.png"
    ).exists()


@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [
        ({"route": "https://example.com"}, "local app route"),
        ({"criteria": ("bad/id",)}, "Invalid criterion"),
        ({"criteria": ("a", "a")}, "Duplicate criterion"),
        ({"route": "/settings"}, "--criterion"),
        ({"route": "/settings", "criteria": ("a",)}, "--expect"),
        ({"account": "admin"}, "Unknown review account"),
        ({"account": "empty"}, "specific route"),
        ({"route": "/onboarding/summary", "criteria": ("a",)}, "starts at /onboarding/sport"),
        (
            {"route": "/onboarding/sport", "criteria": ("a",), "account": "history"},
            "redirected away",
        ),
        (
            {"route": "/history?view=1", "criteria": ("a",), "expected": "x", "account": "fresh"},
            "has not finished onboarding",
        ),
        ({"changed": "The header"}, "need --mock"),
        ({"differences": ("Shorter title",)}, "need --mock"),
        ({"mock": "Example"}, "--changed"),
        ({"mock": "Example", "changed": " "}, "--changed"),
        ({"mock": "Example", "changed": "Header", "differences": ("",)}, "its reason"),
        ({"mock": "Example", "changed": "Header", "frame": "#{unknown}"}, "--frame accepts"),
    ],
)
def test_review_options_require_local_route_and_distinct_criteria(
    kwargs: dict[str, Any], reason: str
) -> None:
    with pytest.raises(review.ReviewError, match=reason):
        review.ReviewOptions(**kwargs)


@pytest.mark.parametrize(
    ("options", "reason"),
    [
        (
            review.ReviewOptions(route="/settings", criteria=("a",), expected="Settings"),
            "--edge-expect",
        ),
        (review.ReviewOptions(route="/onboarding", criteria=("a",)), "is onboarded"),
    ],
    ids=["missing-edge-text", "onboarded-edge"],
)
def test_impossible_edge_is_refused_before_anything_starts(
    stack: LocalStack,
    capsys: pytest.CaptureFixture[str],
    options: review.ReviewOptions,
    reason: str,
) -> None:
    assert review.main(["empty"], options) == 1
    assert reason in capsys.readouterr().err
    assert stack.events == []
    assert not list(stack.path.rglob("current.json"))


def test_accounts_with_a_fixed_page_need_no_expected_text() -> None:
    for account in ("pending", "signed-out"):
        options = review.ReviewOptions(route="/settings", criteria=("a",), account=account)
        options.check_edges(["pending", "signed-out"])
        assert options.baseline_account == account


def test_fresh_account_may_review_pages_open_before_onboarding() -> None:
    for route in ("/settings", "/admin/users?q=a"):
        options = review.ReviewOptions(
            route=route, criteria=("a",), expected="Text", account="fresh"
        )
        assert options.baseline_account == "fresh"


def test_unknown_mock_keeps_the_current_approval(
    stack: LocalStack, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert review.main([]) == 0
    (path,) = stack.path.rglob("approval.json")
    stack.events.clear()

    def missing(*_: object) -> None:
        raise ValueError("design map has no approved reference for 'Typo'")

    monkeypatch.setattr(design_studio, "resolve_design", missing)
    assert review.main([], review.ReviewOptions(mock="Typo", changed="The header")) == 1
    assert "no approved reference for 'Typo'" in capsys.readouterr().err
    assert stack.events == []
    assert review.verify_approval(path) == 0


def test_cli_reports_bad_options_without_a_traceback(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as result:
        review.cli(["--route", "/settings", "--criterion", "view"])
    assert result.value.code == 2
    assert "--expect" in capsys.readouterr().err


def test_cli_passes_every_option(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[object] = []

    def run(scenarios: list[str], options: review.ReviewOptions) -> int:
        seen.extend([scenarios, options])
        return 0

    monkeypatch.setattr(review, "main", run)
    argv = [
        "--route",
        "/settings",
        "--account",
        "empty",
        "--criterion",
        "a",
        "--criterion",
        "b",
        "--also",
        "empty",
    ]
    argv += ["--expect", "Settings", "--edge-expect", "None yet", "--mock", "Example"]
    argv += ["--frame", "#{theme}", "--changed", "Header", "--difference", "No icon: G5"]
    assert review.cli(argv) == 0
    assert seen == [
        ["empty"],
        review.ReviewOptions(
            route="/settings",
            mock="Example",
            frame="#{theme}",
            criteria=("a", "b"),
            expected="Settings",
            edge_expected="None yet",
            account="empty",
            changed="Header",
            differences=("No icon: G5",),
        ),
    ]


def test_existing_containers_are_named(
    stack: LocalStack, capsys: pytest.CaptureFixture[str]
) -> None:
    stack.storage_owner = Path("/other/checkout")
    assert review.main([]) == 1
    assert "ai-trainer-storage-1" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("differences", "printed"),
    [((), "Intended difference: none"), (("No icon: G5",), "Intended difference: No icon: G5")],
    ids=["none", "one"],
)
def test_mock_approval_records_changed_area_and_differences(
    stack: LocalStack,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    differences: tuple[str, ...],
    printed: str,
) -> None:
    monkeypatch.setattr(design_studio, "resolve_design", lambda *_: {})
    monkeypatch.setattr(review, "start_studio", lambda: SimpleNamespace())
    monkeypatch.setattr(review, "wait_studio", lambda _: None)
    monkeypatch.setattr(review, "stop_studio", lambda _: None)
    monkeypatch.setattr(worktree, "review_port_free", lambda _: True)

    def comparisons(live: review.LiveReview) -> None:
        live.compare_link = "http://compare"
        live.comparison = cast(
            Page,
            SimpleNamespace(
                is_closed=lambda: False,
                url="http://compare",
                reload=lambda: SimpleNamespace(status=200),
                locator=lambda _: None,
            ),
        )

    monkeypatch.setattr(review.LiveReview, "prepare_comparisons", comparisons)
    monkeypatch.setattr(review, "expect", lambda _: SimpleNamespace(to_be_attached=lambda: None))
    options = review.ReviewOptions(mock="Example", changed="The header", differences=differences)
    assert review.main([], options) == 0
    out = capsys.readouterr().out
    assert "Changed area: The header" in out
    assert printed in out
    (path,) = stack.path.rglob("approval.json")
    record = json.loads(path.read_text())
    assert record["changed"] == "The header"
    assert record["differences"] == list(differences)
    assert review.verify_approval(path) == 0
    del record["changed"]
    path.write_text(json.dumps(record))
    assert review.verify_approval(path) == 1


def test_early_approve_keeps_the_round(
    stack: LocalStack, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(review, "open_review_page", lambda *_, **__: stack.page())
    monkeypatch.setattr(review, "first_decision", lambda *_: None)
    monkeypatch.setattr(review, "route_state", lambda *_, **__: True)
    stack.endings = ["approve", "capture view", "ready", "approve"]
    options = review.ReviewOptions(route="/settings", criteria=("view",), expected="Settings")
    assert review.main([], options) == 0
    assert "capture every criterion" in capsys.readouterr().out
    assert len(list(stack.path.rglob("approval.json"))) == 1


def test_failed_refresh_keeps_the_window_and_blocks_approval(
    stack: LocalStack, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def conflict(*_: object) -> None:
        raise review.ReviewError("History fixture conflict.")

    monkeypatch.setattr(review, "first_decision", conflict)
    stack.endings = ["refresh", "ready", "approve", "cancel"]
    assert review.main([]) == 0
    assert stack.endings == []
    assert "Command failed: History fixture conflict." in capsys.readouterr().out
    assert not list(stack.path.rglob("approval.json"))


def test_revision_includes_untracked_and_staged_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    content = tmp_path / "file.py"
    content.write_text("original")
    symlink = tmp_path / "link"
    symlink.symlink_to(content)
    staged = [b"staged"]

    def git(args: list[str], cwd: Path) -> bytes:
        assert cwd == tmp_path
        if "ls-files" in args:
            return b"file.py\0link\0"
        if "--cached" in args:
            return staged[0]
        return b"revision"

    monkeypatch.setattr(review, "check_output", git)
    first = review.revision(tmp_path)
    content.write_text("changed")
    second = review.revision(tmp_path)
    assert first != second
    staged[0] = b"other"
    assert second != review.revision(tmp_path)


def test_review_approval_requires_current_revision_manifest_and_images(
    stack: LocalStack, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert review.main([]) == 0
    (path,) = stack.path.rglob("approval.json")
    assert stack.events[-1] == "release"
    assert review.verify_approval(path) == 0
    evidence = path.with_name("evidence.json")
    sealed = evidence.read_text()
    evidence.unlink()
    assert review.verify_approval(path) == 1
    evidence.write_text(sealed)
    original = path.read_text()
    path.write_text("[]")
    assert review.verify_approval(path) == 1
    path.write_text(original)
    assert review.verify_approval(path.with_name("evidence.json")) == 1
    monkeypatch.setattr(review, "revision", lambda _: "new")
    assert review.verify_approval(path) == 1
    monkeypatch.setattr(review, "revision", lambda _: "revision")
    (path.parent / "first-decision.png").write_bytes(b"not an image")
    assert review.verify_approval(path) == 1


def test_review_does_not_record_approval_after_revision_changes_on_release(
    stack: LocalStack, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        review, "revision", lambda _: "new" if "release" in stack.events else "original"
    )
    assert review.main([]) == 1
    assert not list(stack.path.rglob("approval.json"))


def test_revision_changed_during_capture_never_announces_ready(
    stack: LocalStack, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    revisions = iter(["old", "new"])
    monkeypatch.setattr(review, "revision", lambda _: next(revisions))
    assert review.main([]) == 1
    assert "Evidence ready" not in capsys.readouterr().out
    assert stack.events[-1] == "release"


def test_studio_port_may_free_late(monkeypatch: pytest.MonkeyPatch) -> None:
    """Closed connections hold the port in TIME_WAIT for a while after Studio exits."""
    answers = iter([False, False, True])
    waits: list[float] = []
    monkeypatch.setattr(worktree, "review_port_free", lambda _: next(answers))
    monkeypatch.setattr(time, "sleep", waits.append)
    monkeypatch.setattr(os, "killpg", lambda *_: None)
    review.stop_studio(cast(Any, SimpleNamespace(pid=456, wait=lambda **_: 0)))
    assert len(waits) == 2


def test_release_waits_for_the_app_port(stack: LocalStack, monkeypatch: pytest.MonkeyPatch) -> None:
    """The final release checks the app port too, which frees as late as Studio's."""
    waits: list[float] = []
    monkeypatch.setattr(review, "PORT_WAIT_SECONDS", 75.0)
    monkeypatch.setattr(
        worktree, "review_resources_free", lambda *_, **__: not stack.stopped or len(waits) > 1
    )
    monkeypatch.setattr(time, "sleep", waits.append)
    stack.endings = ["cancel"]
    assert review.main([]) == 0
    assert len(waits) == 2
    assert stack.events[-1] == "release"


def test_comparisons_use_a_browser_without_a_window(
    live: review.LiveReview, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A visible window draws scrollbars inside the frame and clips the mock."""
    launched: list[dict[str, object]] = []
    closed: list[str] = []
    hidden = SimpleNamespace(close=lambda: closed.append("hidden"))

    def launch(**kwargs: object) -> SimpleNamespace:
        launched.append(kwargs)
        return hidden

    def comparisons(browser: object, *_: object) -> dict[Path, str]:
        assert browser is hidden
        assert id(browser) in review._managed_browser_ids
        assert closed == []
        return {}

    live.browser = cast(Browser, SimpleNamespace(browser_type=SimpleNamespace(launch=launch)))
    live.comparison = as_page(FakePage())
    monkeypatch.setattr(review, "capture_comparisons", comparisons)
    live.prepare_comparisons()
    assert [kwargs["headless"] for kwargs in launched] == [True]
    assert closed == ["hidden"]
    assert id(hidden) not in review._managed_browser_ids


@pytest.mark.parametrize("problem", ["", "occupied", "unavailable", "stuck"])
def test_mock_reserves_studio_with_app_and_releases_owned_processes(
    stack: LocalStack, monkeypatch: pytest.MonkeyPatch, problem: str
) -> None:
    monkeypatch.setattr(design_studio, "resolve_design", lambda *_: {})
    monkeypatch.setattr(review, "preview", lambda *args: None)
    requests = []
    original_queue = worktree.ReviewQueue.acquire

    def acquire(queue: worktree.ReviewQueue, request: worktree.ReviewRequest) -> None:
        requests.append(request)
        original_queue(queue, request)

    monkeypatch.setattr(worktree.ReviewQueue, "acquire", acquire)
    started = False
    stopped = False

    def studio_free(port: int) -> bool:
        assert port == 8010
        return not (problem == "occupied" or (started and not stopped and problem == "stuck"))

    def popen(args: list[str], **kwargs: Any) -> SimpleNamespace:
        nonlocal started
        if args == ["make", "start"]:
            return stack.start(args, **kwargs)
        assert args == ["make", "design-studio", "port=8010"]
        started = True
        stack.events.append("studio-start")
        return SimpleNamespace(
            pid=456, wait=lambda **kw: 0, poll=lambda: 1 if problem == "unavailable" else None
        )

    def kill(pid: int, sig: int) -> None:
        nonlocal stopped
        if pid == 456:
            stopped = problem != "stuck"
            stack.events.append("studio-stop")
        else:
            stack.events.append("watch-stop")

    attempts = 0

    def healthy(url: str, timeout: int) -> object:
        nonlocal attempts
        assert url == f"{review.STUDIO}/health"
        attempts += 1
        if attempts == 1:
            raise ConnectionRefusedError
        return nullcontext(SimpleNamespace(status=200))

    monkeypatch.setattr(review, "Popen", popen)
    monkeypatch.setattr(os, "killpg", kill)
    monkeypatch.setattr(worktree, "review_port_free", studio_free)
    clock = 0.0

    def sleep(seconds: float) -> None:
        nonlocal clock
        clock += seconds

    monkeypatch.setattr(time, "sleep", sleep)
    monkeypatch.setattr(time, "monotonic", lambda: clock)
    monkeypatch.setattr(review, "urlopen", healthy)
    options = review.ReviewOptions(mock="Example", changed="The header")
    assert review.main([], options) == int(bool(problem))
    assert requests[0].studio_port == 8010
    if problem == "occupied":
        assert "studio-start" not in stack.events
    else:
        assert "studio-start" in stack.events
        assert "studio-stop" in stack.events
    assert "stop" in stack.events
    assert ("release" in stack.events) == (problem != "stuck")


def test_verify_approval_cli_fails_closed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        sys,
        "argv",
        ["codex_review_browser.py", "--verify-approval", str(tmp_path / "approval.json")],
    )
    with pytest.raises(SystemExit) as result:
        runpy.run_path(review.__file__, run_name="__main__")
    assert result.value.code == 1


def test_seed_failure_prints_only_its_own_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    async def conflict() -> None:
        raise seed.SeedError("The empty History account is unavailable or already used.")

    page = cast(Page, SimpleNamespace(context=SimpleNamespace(browser=object())))
    monkeypatch.setattr(review, "_managed_browser_ids", {id(page.context.browser)})
    monkeypatch.setattr(review, "seed_baseline", conflict)
    with pytest.raises(review.ReviewError, match=r"already used\.$"):
        review.authenticate(page)


@pytest.mark.parametrize(
    ("row", "ok"),
    [
        ({"source": "archive", "ready": True, "external": ["unpkg.com"], "blocked": []}, True),
        ({"source": "archive", "ready": True, "blocked": ["other.test"]}, False),
        ({"source": "archive", "ready": True, "console": 1}, False),
        ({"source": "app", "ready": True, "external": ["unpkg.com"]}, False),
        ({"source": "app", "ready": True, "network": 1}, False),
        ({"source": "native", "ready": False}, False),
    ],
    ids=["pinned", "unpinned", "console", "app-external", "app-network", "not-ready"],
)
def test_comparison_side_must_be_complete_and_quiet(row: dict[str, object], ok: bool) -> None:
    if ok:
        review.require_capture(row)
    else:
        with pytest.raises(review.ReviewError, match="incomplete"):
            review.require_capture(row)


def test_previous_approval_is_superseded_by_cancelled_review(stack: LocalStack) -> None:
    stack.endings = ["approve", "cancel"]
    assert review.main([]) == 0
    (path,) = stack.path.rglob("approval.json")
    assert review.verify_approval(path) == 0
    assert review.main([]) == 0
    assert review.verify_approval(path) == 1


def test_ready_cannot_reseal_replaced_capture(
    stack: LocalStack, monkeypatch: pytest.MonkeyPatch
) -> None:
    actions = iter(["ready", "approve", "cancel"])
    observed = []

    def read() -> str:
        action = next(actions)
        observed.append(action)
        if len(observed) == 1:
            (path,) = stack.path.rglob("first-decision.png")
            Image.new("RGB", (5, 5), "red").save(path)
        return action

    monkeypatch.setattr("builtins.input", read)
    assert review.main([]) == 0
    assert observed == ["ready", "approve", "cancel"]
    assert not list(stack.path.rglob("approval.json"))


class FakePage:
    """A live window whose next responses are scripted."""

    def __init__(
        self, *statuses: int | None, url: str = review.HISTORY, size: tuple[int, int] = (5, 5)
    ) -> None:
        self.size = size
        self.statuses = list(statuses)
        self.url = url
        self.closed = False
        self.texts: list[str] = []

    def goto(self, url: str) -> SimpleNamespace | None:
        self.url = url
        return self.reload()

    def reload(self) -> SimpleNamespace | None:
        status = self.statuses.pop(0) if self.statuses else 200
        return None if status is None else SimpleNamespace(status=status)

    def is_closed(self) -> bool:
        return self.closed

    def bring_to_front(self) -> None:
        pass

    def get_by_text(self, text: str, **_: object) -> SimpleNamespace:
        self.texts.append(text)
        return SimpleNamespace(first=None)

    def locator(self, _: str) -> None:
        pass

    def get_by_role(self, *_: object, **__: object) -> FakePage:
        return self

    def screenshot(self, path: Path, **_: object) -> None:
        Image.new("RGB", self.size).save(path)


def as_page(page: FakePage) -> Page:
    return cast(Page, page)


SETTINGS = review.ReviewOptions(route="/settings", criteria=("view",), expected="Settings")
REQUEST_SESSION = "a" * 32


@pytest.fixture
def visible(monkeypatch: pytest.MonkeyPatch) -> None:
    passing = SimpleNamespace(to_be_visible=lambda: None, to_be_attached=lambda: None)
    monkeypatch.setattr(review, "expect", lambda _: passing)


@pytest.fixture
def live(stack: LocalStack, visible: None, monkeypatch: pytest.MonkeyPatch) -> review.LiveReview:
    """A sealed round for a route with one criterion and a signed-out edge."""
    monkeypatch.setattr(review, "verify_app", lambda _: None)
    request = worktree.ReviewRequest(str(stack.path), REQUEST_SESSION, None)
    edge = FakePage(401, 401, 401)
    result = review.LiveReview(
        cast(Browser, SimpleNamespace()),
        request,
        SETTINGS,
        as_page(FakePage(url=f"{review.BASE}/settings")),
        [("signed-out", as_page(edge))],
        "777",
    )
    review.select_round(request, "777", 0)
    result.refresh(initial=True)
    result.capture_criterion("view")
    result.ready()
    assert result.evidence is not None
    return result


@pytest.mark.usefixtures("visible")
def test_route_state_separates_a_lost_session_from_a_broken_page() -> None:
    assert not review.route_state(as_page(FakePage(401)), SETTINGS, "history")
    for status in (None, 500):
        with pytest.raises(RuntimeError, match="Cannot open"):
            review.route_state(as_page(FakePage(status)), SETTINGS, "history")
    pending = FakePage(200)
    assert review.route_state(as_page(pending), SETTINGS, "pending")
    assert "You're on the list" in pending.texts
    assert review.route_state(as_page(FakePage(401)), SETTINGS, "signed-out")
    assert not review.route_state(as_page(FakePage(200)), SETTINGS, "signed-out")


@pytest.mark.usefixtures("visible")
def test_session_lost_twice_fails_the_review(monkeypatch: pytest.MonkeyPatch) -> None:
    renewed = []
    monkeypatch.setattr(review, "authenticate", lambda _, account: renewed.append(account))
    with pytest.raises(RuntimeError, match="expired after retry"):
        review.verify_route(as_page(FakePage(401, 401)), SETTINGS, "history")
    monkeypatch.setattr(review, "check_scenario", lambda *_: False)
    with pytest.raises(RuntimeError, match="expired after retry"):
        review.verify_scenario(as_page(FakePage()), "empty")
    assert renewed == ["history", "empty"]


def test_fresh_session_must_still_be_open_in_the_app() -> None:
    assert review.session_open(as_page(FakePage(200, url=f"{review.BASE}/")))
    assert not review.session_open(as_page(FakePage(401, url=f"{review.BASE}/")))
    assert not review.session_open(as_page(FakePage(200, url="about:blank")))


def test_newer_review_supersedes_a_running_one(live: review.LiveReview) -> None:
    newer = worktree.ReviewRequest(live.request.checkout, "b" * 32, None)
    review.select_round(newer, "777", 0)
    assert live.approve() is None
    with pytest.raises(review.ReviewError, match="superseded"):
        live.refresh()


def test_evidence_without_a_current_round_is_not_current(live: review.LiveReview) -> None:
    assert live.evidence is not None
    assert live.evidence.current()
    (live.directory.parent.parent / "current.json").unlink()
    assert not live.evidence.current()


def test_repeated_ready_keeps_only_an_intact_seal(live: review.LiveReview) -> None:
    sealed = live.evidence
    live.ready()
    assert live.evidence is sealed
    (live.directory / "evidence.json").write_text("{}")
    live.ready()
    assert live.evidence is None


def test_edge_capture_keeps_the_first_window_image(live: review.LiveReview) -> None:
    main = live.directory / "criterion-view.png"
    before = main.read_bytes()
    live.companions = [
        ("signed-out", as_page(FakePage(size=(9, 9)))),
    ]
    live.capture_criterion("view signed-out")
    assert main.read_bytes() == before
    edge = live.directory / "criterion-view.signed-out.png"
    assert edge.read_bytes() != before
    assert {str(main), str(edge)} <= set(live.files)


@pytest.mark.parametrize("action", ["ready", "refresh", "capture view"])
@pytest.mark.parametrize(
    "error",
    [
        review.ReviewError("History fixture conflict."),
        AssertionError("cookie=secret"),
        PlaywrightError("cookie=secret"),
        RuntimeError("cookie=secret"),
        worktree.WorktreeError("cookie=secret"),
        OSError("cookie=secret"),
    ],
    ids=["review", "assertion", "playwright", "runtime", "command", "os"],
)
def test_failed_command_keeps_the_review_and_blocks_approval(
    live: review.LiveReview,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    action: str,
    error: Exception,
) -> None:
    def fail(*_: object) -> None:
        raise error

    live.evidence = None
    monkeypatch.setattr(review, "first_decision", fail)
    monkeypatch.setattr(review, "capture", fail)
    review.run_action(live, action)
    output = capsys.readouterr().out
    assert "Command failed: " in output
    assert "secret" not in output
    assert ("History fixture conflict." in output) == isinstance(error, review.ReviewError)
    assert live.approve() is None
    assert live.refresh_required


def test_stopped_app_blocks_approval_but_keeps_the_review(
    live: review.LiveReview, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def stopped(_: object) -> None:
        raise RuntimeError("cookie=secret")

    monkeypatch.setattr(review, "verify_app", stopped)
    assert review.run_action(live, "approve") is None
    output = capsys.readouterr().out
    assert "Command failed: " in output
    assert "secret" not in output
    assert live.refresh_required


def test_unclosed_capture_browser_still_ends_the_review(
    live: review.LiveReview, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unclosed() -> None:
        raise review.PreviewCloseError

    monkeypatch.setattr(live, "refresh", unclosed)
    with pytest.raises(review.PreviewCloseError):
        review.run_action(live, "refresh")


def test_missing_screenshot_blocks_capture_ready_and_approval(live: review.LiveReview) -> None:
    (live.directory / "criterion-view.png").unlink()
    live.capture_criterion("view")
    live.ready()
    assert live.approve() is None
    assert live.evidence is None


@pytest.mark.parametrize("window", ["baseline", "edge"])
def test_refresh_reopens_a_closed_window(
    live: review.LiveReview, monkeypatch: pytest.MonkeyPatch, window: str
) -> None:
    closed = live.baseline if window == "baseline" else live.companions[0][1]
    cast(FakePage, closed).closed = True
    assert live.approve() is None
    opened = []

    def reopen(*args: object, edge: bool = False) -> Page:
        opened.append("edge" if edge else "baseline")
        return as_page(FakePage(url=f"{review.BASE}/settings"))

    monkeypatch.setattr(review, "open_review_page", reopen)
    live.refresh()
    assert opened == [window]


def test_approval_needs_a_live_comparison(live: review.LiveReview) -> None:
    live.compare_link = "http://compare"
    assert not live.live_valid()
    comparison = FakePage(500, 200, url="http://compare")
    live.comparison = as_page(comparison)
    edge = cast(FakePage, live.companions[0][1])
    edge.statuses = [401, 401]
    assert not live.live_valid()
    assert live.live_valid()


def test_broken_first_decision_blocks_approval(live: review.LiveReview) -> None:
    cast(FakePage, live.baseline).statuses = [500]
    assert live.approve() is None


def test_mock_replaced_before_stitching_is_refused(
    stack: LocalStack, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        design_studio, "resolve_design", lambda *_: {"phone": ("native", "/mocks/a.html")}
    )

    def replace(*_: object, source: str, size: tuple[int, int], path: Path, **__: object) -> Any:
        Image.new("RGB", size).save(path)
        if source == "app":
            Image.new("RGB", size, "red").save(Path(str(path).replace("-app-", "-mock-")))
        return {"ready": True, "source": source}

    monkeypatch.setattr(design_studio, "_capture_page", replace)
    with pytest.raises(RuntimeError, match="changed before stitching"):
        review.capture_comparisons(
            cast(Browser, SimpleNamespace()),
            worktree.ReviewRequest(str(stack.path), "review", 8010),
            review.ReviewOptions(mock="Example", changed="The header"),
            review.HISTORY,
            "777",
        )


def seeded_options(**overrides: Any) -> review.ReviewOptions:
    kept = {"route": "/", "criteria": ("view",), "expected": "A ride", "account": "seed:cycling"}
    return review.ReviewOptions(**{**kept, **overrides})


# The `stack` fixture replaces it.
AUTHENTICATE = review.authenticate


def test_unknown_seed_scenario_is_refused_before_reservation(
    stack: LocalStack, capsys: pytest.CaptureFixture[str]
) -> None:
    assert review.main([]) == 0
    (approval,) = stack.path.rglob("approval.json")
    stack.events.clear()
    argv = ["--route", "/", "--criterion", "view", "--expect", "x", "--account", "seed:nope"]
    with pytest.raises(SystemExit) as result:
        review.cli(argv)
    assert result.value.code == 2
    assert "Unknown scenario: nope" in capsys.readouterr().err
    assert stack.events == []
    assert review.verify_approval(approval) == 0


@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [
        ({"account": "seed:fresh"}, "--account fresh or pending"),
        ({"account": "seed:pending"}, "--account fresh or pending"),
        ({"account": "seed:fresh,gym"}, "cannot be combined"),
        ({"account": "seed:athlete,admin"}, "one account"),
        ({"account": "seed:"}, "Unknown scenario"),
        ({"account": "seed"}, "Unknown review account"),
        ({"route": "/onboarding/sport"}, "redirected away"),
        ({"route": "/history", "criteria": ()}, "--criterion"),
        ({"route": "/history", "expected": None}, "--expect"),
    ],
)
def test_seed_accounts_a_review_cannot_open_are_refused(
    kwargs: dict[str, Any], reason: str
) -> None:
    assert seeded_options(account="seed:gym,cycling").baseline_account == "seed:gym,cycling"
    with pytest.raises(review.ReviewError, match=reason):
        seeded_options(**kwargs)


@pytest.mark.usefixtures("visible")
def test_route_state_expects_the_seed_email() -> None:
    page = FakePage(200)
    assert review.route_state(as_page(page), seeded_options(), "seed:cycling")
    assert page.texts == ["A ride", "seed-athlete@example.com"]


@pytest.fixture
def seed_calls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Records which of the two ways into a seed account ran, with no database behind either."""
    calls: list[str] = []

    def record(name: str) -> None:
        async def setup(account: str) -> dict[str, str]:
            calls.append(f"{name} {account}")
            return {}

        monkeypatch.setattr(review, name, setup)

    record("seed_account")
    record("renew_seed_session")
    return calls


def signed_in(monkeypatch: pytest.MonkeyPatch, page: FakePage) -> Page:
    """`page` in a managed browser whose context takes any cookie."""
    owner = object()
    context = SimpleNamespace(browser=owner, add_cookies=lambda _: None)
    monkeypatch.setattr(page, "context", context, raising=False)
    monkeypatch.setattr(review, "_managed_browser_ids", {id(owner)})
    return as_page(page)


@pytest.mark.usefixtures("visible")
def test_only_a_restore_rebuilds_the_seed_user(
    monkeypatch: pytest.MonkeyPatch, seed_calls: list[str]
) -> None:
    """A rebuild ends the open window's session, so a 401 or a mock capture must not cause one."""
    review.first_decision(signed_in(monkeypatch, FakePage(200)), seeded_options())
    assert seed_calls == ["seed_account seed:cycling"]
    seed_calls.clear()
    review.verify_route(
        signed_in(monkeypatch, FakePage(401, 200)), seeded_options(), "seed:cycling"
    )
    assert seed_calls == ["renew_seed_session seed:cycling"]


def test_mock_captures_only_renew_the_seed_session(
    stack: LocalStack, monkeypatch: pytest.MonkeyPatch
) -> None:
    signed: list[tuple[object, ...]] = []
    monkeypatch.setattr(
        review,
        "authenticate",
        lambda page, scenario, restore=False: signed.append((scenario, restore)),
    )
    monkeypatch.setattr(
        design_studio,
        "resolve_design",
        lambda *_: {device: ("native", "/a.html") for device in ("phone", "desktop")},
    )

    def shoot(
        *_: object, source: str, size: tuple[int, int], path: Path, sign_in: Any = None, **__: Any
    ) -> dict[str, object]:
        Image.new("RGB", size).save(path)
        if sign_in is not None:
            sign_in(None)
        return {"ready": True, "source": source}

    monkeypatch.setattr(design_studio, "_capture_page", shoot)
    monkeypatch.setattr(design_studio, "_write_capture_probes", lambda *_: None)
    review.capture_comparisons(
        cast(Browser, SimpleNamespace()),
        worktree.ReviewRequest(str(stack.path), "review", 8010),
        seeded_options(mock="Example", changed="The header"),
        f"{review.BASE}/",
        "777",
    )
    assert signed == [("seed:cycling", False)] * 4


@pytest.mark.parametrize("allowed", [False, True], ids=["wrong-checkout", "database-error"])
def test_seed_failure_output_has_no_credentials(
    live: review.LiveReview,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    allowed: bool,
) -> None:
    reached = []

    async def fail(*_: object, **__: object) -> None:
        reached.append("seed")
        raise RuntimeError("postgresql://user:secret@host cookie=secret")

    def checkout(_: object, *, allow_main: bool) -> bool:
        assert not allow_main
        return allowed

    monkeypatch.setattr(review, "local_checkout", checkout)
    monkeypatch.setattr(review, "seed_user", fail)
    page = signed_in(monkeypatch, FakePage())
    monkeypatch.setattr(
        review, "first_decision", lambda *_: AUTHENTICATE(page, "seed:cycling", True)
    )
    review.run_action(live, "refresh")
    out, err = capsys.readouterr()
    assert "Command failed: " in out
    assert "secret" not in out + err
    assert live.refresh_required
    assert reached == (["seed"] if allowed else [])


@pytest.mark.parametrize("found", ["missing", "changed"])
async def test_renewal_rebuilds_only_a_missing_seed_user(
    stack: LocalStack, monkeypatch: pytest.MonkeyPatch, found: str
) -> None:
    rebuilt: list[str] = []

    async def get_by_sub(sub: str) -> SimpleNamespace | None:
        assert sub == "seed-athlete"
        if found == "missing":
            return None
        return SimpleNamespace(email="someone-else@example.com", status="active")

    async def rebuild(account: str) -> dict[str, str]:
        rebuilt.append(account)
        return {}

    monkeypatch.setattr(review, "local_checkout", lambda *_, **__: True)
    monkeypatch.setattr(review, "seed_account", rebuild)
    users = SimpleNamespace(get_by_sub=get_by_sub)
    monkeypatch.setattr(review, "SqlAlchemyUsersRepository", lambda _: users)
    if found == "missing":
        await review.renew_seed_session("seed:cycling")
        assert rebuilt == ["seed:cycling"]
    else:
        with pytest.raises(ValueError, match="Unexpected review identity"):
            await review.renew_seed_session("seed:cycling")
        assert rebuilt == []


async def test_seed_cookie_is_for_the_host_the_review_browses(
    stack: LocalStack, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The seed command signs in on PUBLIC_BASE_URL's host, which may be 127.0.0.1."""

    async def seed_user(*_: object, **__: object) -> tuple[dict[str, str], str]:
        return {"name": "session_id", "domain": "127.0.0.1"}, "http://127.0.0.1:8000/"

    monkeypatch.setattr(review, "local_checkout", lambda *_, **__: True)
    monkeypatch.setattr(review, "seed_user", seed_user)
    cookie = await review.seed_account("seed:cycling")
    assert cookie["domain"] == "localhost"


def test_refused_seed_database_keeps_the_current_approval(
    stack: LocalStack, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert review.main([]) == 0
    (approval,) = stack.path.rglob("approval.json")
    stack.events.clear()
    monkeypatch.setattr(review, "local_checkout", lambda *_, **__: False)
    assert review.main([], seeded_options()) == 1
    assert "own local development database" in capsys.readouterr().err
    assert stack.events == []
    assert review.verify_approval(approval) == 0
