"""Codex review CLI safety and resource ownership."""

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


class LocalStack:
    """Fake the OS boundaries, including a DB that predates this reservation."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.events: list[str] = []
        self.endings = ["approve"]
        self.problem = ""
        self.running = False

    def command(self, args: Sequence[str], **kwargs: object) -> str:
        if args[0] == "git":
            return str(self.path)
        if args[:2] == ["docker", "ps"]:
            services = "db-id ai-trainer-db-1 /shared\n"
            if self.running:
                owner = "/elsewhere" if self.problem == "conflict" else self.path
                services += f"app-id ai-trainer-app-1 {owner}\n"
            return services
        if args[0] == "make":
            if self.problem == "wrong-checkout":
                return "other"
            return "self" if self.running else "none"
        if args[:2] == ["docker", "exec"]:
            return "ai_trainer_wt777" if self.problem != "wrong-db" else "other"
        if args[:2] == ["docker", "stop"]:
            assert args[2:] == ["app-id"]
            self.events.append("stop")
            self.running = self.problem == "stuck"
            return ""
        raise AssertionError(args)

    def start(self, args: list[str], **kwargs: Any) -> SimpleNamespace:
        assert args == ["make", "start"]
        assert kwargs["stdout"] == kwargs["stderr"] == DEVNULL
        assert kwargs["start_new_session"]
        self.events.extend(["reserve", "start"])
        self.running = True
        return SimpleNamespace(
            pid=123,
            wait=lambda **kw: 0,
            poll=lambda: 1 if self.problem == "early-exit" else None,
        )

    def browser(self, **kwargs: Any) -> SimpleNamespace:
        assert not kwargs["headless"]
        if self.problem == "browser":
            raise RuntimeError
        self.events.append("open")
        return SimpleNamespace(close=self.close)

    def close(self) -> None:
        self.events.append("close")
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
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://localhost/ai_trainer")
    monkeypatch.setattr(sys, "argv", ["codex_review_browser.py", "--also", "empty"])
    with pytest.raises(SystemExit) as result:
        runpy.run_path(review.__file__, run_name="__main__")
    assert result.value.code == 1
    assert "DEBUG" not in os.environ
    assert "PWDEBUG" not in os.environ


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
