"""Hand a local ticket's synthetic History detail to its reviewer."""

import argparse
import asyncio
import io
import json
import os
import re
import signal
import sys
import time
from collections.abc import Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from subprocess import DEVNULL, Popen
from typing import cast
from urllib.parse import urlsplit
from urllib.request import urlopen
from uuid import uuid4

from playwright._impl._api_structures import SetCookieParam
from playwright.sync_api import Browser, Page, expect, sync_playwright

from ai_trainer.adapters.clock import UtcClock
from ai_trainer.adapters.db import build_engine, build_session_factory
from ai_trainer.adapters.sessions_repository import SqlAlchemySessionsRepository
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.domain.sessions import NewSession
from ai_trainer.domain.users import NewUser, UserAlreadyExistsError, UserStatus
from scripts import dev_session, worktree
from scripts import seed_acceptance_history as seed

BASE = "http://localhost:8000"
HISTORY = f"{BASE}/history"
PENDING_SUB = "dev-history-pending"
PENDING_EMAIL = "dev-history-pending@example.com"
SCENARIOS = ("empty", "pending", "signed-out")
PROJECT = "ai-trainer"
REVIEW_SERVICES = {"app", "ingest", "migrate", "storage", "storage-init"}
SERVICE_NAMES = {f"{PROJECT}-{name}-1" for name in REVIEW_SERVICES}


def ticket_settings() -> seed.SeedSettings:
    settings = seed.SeedSettings()
    if not seed._local_ticket(settings):
        raise ValueError("Requires a matching local ticket checkout")
    return settings


async def scenario_session(scenario: str) -> SetCookieParam:
    settings = ticket_settings()
    engine = build_engine(str(settings.database_url))
    try:
        factory = build_session_factory(engine)
        users = SqlAlchemyUsersRepository(factory)
        identity = (
            NewUser(
                sub=PENDING_SUB,
                email=PENDING_EMAIL,
                name=None,
                locale="en",
                status=UserStatus.PENDING,
            )
            if scenario == "pending"
            else NewUser(
                sub=seed.EMPTY_SUB,
                email=seed.EMPTY_EMAIL,
                name=None,
                locale="en",
                status=UserStatus.ACTIVE,
            )
        )
        user = await users.get_by_sub(identity.sub)
        if user is None and scenario == "pending":
            try:
                user = await users.create(identity)
            except UserAlreadyExistsError:
                user = await users.get_by_sub(identity.sub)
        if user is None or (user.email, user.status) != (identity.email, identity.status):
            raise ValueError("Unexpected review identity")
        session = await SqlAlchemySessionsRepository(factory).create(
            NewSession(
                user_id=user.id,
                expires_at=UtcClock().now() + timedelta(days=settings.session_ttl_days),
            )
        )
        cookie = cast(
            SetCookieParam,
            dev_session.build_cookie_payload(session, secure=settings.session_cookie_secure),
        )
        return cookie
    finally:
        await engine.dispose()


async def seed_baseline() -> SetCookieParam:
    settings = ticket_settings()
    with io.StringIO() as output:
        await dev_session.main(settings=settings, output=output)
        cookie: SetCookieParam = json.loads(output.getvalue())
    engine = build_engine(str(settings.database_url))
    try:
        await seed.seed_history(build_session_factory(engine))
    finally:
        await engine.dispose()
    return cookie


_managed_browser_ids: set[int] = set()


def quiet_transport() -> None:
    # Node reads these at launch. Python reads DEBUGP on *each* protocol message.
    for key in (
        "DEBUG",
        "DEBUG_FILE",
        "DEBUGP",
        "PWDEBUG",
        "PWDEBUGIMPL",
        "npm_config_pwdebug",
        "npm_package_config_pwdebug",
    ):
        os.environ.pop(key, None)


def authenticate(page: Page, scenario: str = "history") -> None:
    if id(page.context.browser) not in _managed_browser_ids:
        raise RuntimeError("Review sessions require a managed browser")
    # Sync Playwright owns the caller's event loop. Keep the async DB work off it.
    with ThreadPoolExecutor(max_workers=1) as pool:
        setup = seed_baseline() if scenario == "history" else scenario_session(scenario)
        cookie = pool.submit(asyncio.run, setup).result()
    quiet_transport()
    try:
        page.context.add_cookies([cookie])
    except Exception:
        raise RuntimeError("Failed to install review session") from None
    finally:
        del cookie


def verify_history(page: Page) -> None:
    if not check_history(page):
        authenticate(page)
        if not check_history(page):
            raise RuntimeError("Review session expired after retry")


def check_history(page: Page) -> bool:
    """Return False only for a lost session. Other verification failures propagate."""
    page.goto(HISTORY)
    response = page.reload()
    if response is not None and response.status == 401:
        return False
    expect(page).to_have_url(HISTORY)
    expect(page.get_by_text(dev_session.DEV_SESSION_EMAIL, exact=True)).to_be_visible()
    squat = page.get_by_role("link", name=re.compile(r"Tue\s*3\s*Nov"))
    bench = page.get_by_role("link", name=re.compile(r"Thu\s*5\s*Nov"))
    expect(squat).to_contain_text("Back squat")
    expect(bench).to_contain_text("Bench press")
    detail_url = re.compile(rf"^{HISTORY}/[a-f0-9-]+$")
    with page.expect_response(detail_url) as opened:
        bench.click()
    if opened.value.status == 401:
        return False
    expect(page).to_have_url(detail_url)
    response = page.reload()
    if response is not None and response.status == 401:
        return False
    expect(page.get_by_text(dev_session.DEV_SESSION_EMAIL, exact=True)).to_be_visible()
    detail = page.get_by_role("region", name="Saved session")
    expect(detail).to_be_visible()
    for value in ("Thu 5 Nov", "Bench press", "3 \u00d7 8 · 60 kg"):
        expect(detail).to_contain_text(value)
    return True


def open_history(browser: Browser) -> Page:
    page = browser.new_context().new_page()
    authenticate(page)
    verify_history(page)
    return page


def open_scenario(browser: Browser, scenario: str) -> Page:
    page = browser.new_context().new_page()
    if scenario != "signed-out":
        authenticate(page, scenario)
    verify_scenario(page, scenario)
    return page


def verify_scenario(page: Page, scenario: str) -> None:
    page.goto(HISTORY)
    response = page.reload()
    if scenario != "signed-out" and response is not None and response.status == 401:
        authenticate(page, scenario)
        page.reload()
    expect(page).to_have_url(HISTORY)
    if scenario == "empty":
        expect(page.get_by_text(seed.EMPTY_EMAIL, exact=True)).to_be_visible()
        expect(page.get_by_text("No sessions yet", exact=True)).to_be_visible()
    elif scenario == "pending":
        expect(page.get_by_text(f"Signed in as {PENDING_EMAIL}")).to_be_visible()
        expect(page.get_by_text("You're on the list", exact=True)).to_be_visible()
    else:
        expect(page.get_by_text("Please sign in", exact=True)).to_be_visible()


@dataclass(frozen=True)
class Container:
    id: str
    name: str
    state: str
    project: str
    service: str
    oneoff: str
    marker: str
    checkout: str

    @property
    def active(self) -> bool:
        return self.state not in {"created", "exited", "dead"}

    @property
    def ordinary(self) -> bool:
        # Other compose run jobs are independent, even from this same checkout.
        return self.name in SERVICE_NAMES or (
            self.service in REVIEW_SERVICES and self.oneoff != "True"
        )

    def belongs_to(self, request: worktree.ReviewRequest) -> bool:
        return (
            self.service in REVIEW_SERVICES
            and self.project == PROJECT
            and self.marker == request.session
            and self.checkout == request.checkout
            and self.oneoff == "False"
            and self.name == f"{PROJECT}-{self.service}-1"
        )


def containers() -> list[Container]:
    """Only non-sensitive metadata. JSON preserves empty labels and paths with spaces."""
    rows = worktree.subprocess_run(
        [
            "docker",
            "ps",
            "--all",
            "--no-trunc",
            "--filter",
            f"label=com.docker.compose.project={PROJECT}",
            "--format",
            "[{{json .ID}},{{json .Names}},{{json .State}},"
            '{{json (.Label "com.docker.compose.project")}},'
            '{{json (.Label "com.docker.compose.service")}},'
            '{{json (.Label "com.docker.compose.oneoff")}},'
            '{{json (.Label "ai-trainer.codex-review")}},'
            '{{json (.Label "com.docker.compose.project.working_dir")}}]',
        ]
    )
    result = []
    for line in rows.splitlines():
        fields = json.loads(line)
        if (
            not isinstance(fields, list)
            or len(fields) != 8
            or not all(isinstance(value, str) for value in fields)
            or not re.fullmatch("[0-9a-f]{64}", fields[0])
        ):
            raise worktree.WorktreeError("Malformed Compose identity")
        container = Container(*fields)
        if container.name in SERVICE_NAMES and container.oneoff != "False":
            raise worktree.WorktreeError("Ambiguous Compose service name")
        result.append(container)
    return result


def owned_services(request: worktree.ReviewRequest) -> list[Container]:
    return [service for service in containers() if service.belongs_to(request)]


def probe_resources(
    args: Sequence[str], *, cwd: Path | None = None, env: Mapping[str, str] | None = None
) -> str:
    """Docker also reports an absent app with a lowercase diagnostic."""
    try:
        return worktree.subprocess_run(args, cwd=cwd, env=env)
    except worktree.CommandError as error:
        inspect = ["docker", "inspect", "ai-trainer-app-1", "--format", "{{.State.Running}}"]
        missing = worktree.CommandError(inspect, "error: no such object: ai-trainer-app-1")
        if str(error) == str(missing):
            return "false"
        raise


def available(request: worktree.ReviewRequest) -> bool:
    # A worker or storage service can outlive the app. Compose would replace it.
    return worktree.review_resources_free(
        request, run=probe_resources, probe_checkout=Path.cwd()
    ) and not any(service.active and service.ordinary for service in containers())


def healthy() -> bool:
    try:
        with urlopen(f"{BASE}/health", timeout=5) as response:
            return bool(response.status == 200)
    except OSError:
        return False


def review_app_id(request: worktree.ReviewRequest) -> str:
    app = None
    for container in containers():
        if container.ordinary and not container.belongs_to(request):
            raise RuntimeError("Unexpected shared service")
        if container.name == f"{PROJECT}-app-1" and container.state == "running":
            app = container.id
    if app is None:
        raise RuntimeError("Review app is not running")
    return app


def verify_app(request: worktree.ReviewRequest) -> None:
    app_id = review_app_id(request)
    run = worktree.subprocess_run
    if run(["make", "-s", "stack-owner"]).strip() != "self":
        raise RuntimeError("Cannot verify the running checkout")
    expected = urlsplit(str(ticket_settings().database_url)).path.removeprefix("/")
    # Ask the container for just the DB name, never its environment or DSN.
    actual = run(
        [
            "docker",
            "exec",
            app_id,
            "python",
            "-c",
            "import os, urllib.parse; u=urllib.parse.urlsplit(os.environ['DATABASE_URL']); "
            "print(u.path[1:] if u.hostname == 'db' and u.port == 5432 and not u.query else '')",
        ]
    )
    if actual.strip() != expected or app_id != review_app_id(request):
        raise RuntimeError("Wrong review app or database")


def wait_ready(watch: Popen[bytes], request: worktree.ReviewRequest) -> None:
    deadline = time.monotonic() + 300
    while watch.poll() is None and time.monotonic() < deadline:
        if healthy():
            verify_app(request)
            return
        time.sleep(1)
    raise RuntimeError("Stack unavailable")


def check_start(stage: str) -> None:
    """Guard the review-only make recipe after build, creation and startup."""
    marker = os.environ["AI_TRAINER_REVIEW_ID"]
    if os.environ.get("COMPOSE_PROJECT_NAME") != PROJECT or not re.fullmatch(
        "[0-9a-f]{32}", marker
    ):
        raise RuntimeError("Invalid review reservation")
    request = worktree.ReviewRequest(str(Path.cwd()), marker, None)
    stack = [item for item in containers() if item.ordinary]
    expected = set() if stage == "empty" else REVIEW_SERVICES
    if (
        len(stack) != len(expected)
        or {item.service for item in stack} != expected
        or not all(item.belongs_to(request) for item in stack)
    ):
        raise RuntimeError("Unexpected Compose services during review startup")
    if stage == "running":
        review_app_id(request)


def start(request: worktree.ReviewRequest) -> Popen[bytes]:
    # Refuse even a stopped container: Compose could recreate it or reuse it
    # without ever proving that this reservation owns it. PostgreSQL is shared.
    if any(service.ordinary for service in containers()):
        raise RuntimeError("Pre-existing Compose service")
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("COMPOSE_")
        and key not in {"MAKEFLAGS", "MAKEFILES", "GNUMAKEFLAGS", "MFLAGS", "MAKEOVERRIDES"}
    }
    env.update(
        COMPOSE_PROJECT_NAME=PROJECT,
        AI_TRAINER_REVIEW_ID=request.session,
        COMPOSE_COMPATIBILITY="0",
        COMPOSE_REMOVE_ORPHANS="0",
    )
    return Popen(
        ["make", "start"],
        start_new_session=True,
        env=env,
        stdout=DEVNULL,
        stderr=DEVNULL,
        stdin=DEVNULL,
    )


def stop(watch: Popen[bytes], request: worktree.ReviewRequest) -> None:
    # Only the owned child process group and positively labelled service IDs.
    # This applies equally on startup failure, cancellation and successful review.
    with suppress(ProcessLookupError):
        os.killpg(watch.pid, signal.SIGTERM)
    watch.wait(timeout=30)
    active = sorted(c.id for c in owned_services(request) if c.active)
    if active:
        worktree.subprocess_run(["docker", "stop", *active])
    remaining = owned_services(request)
    if any(service.active for service in remaining):
        raise RuntimeError("Services still running")
    if remaining:
        worktree.subprocess_run(["docker", "rm", *sorted(c.id for c in remaining)])
    if owned_services(request):
        raise RuntimeError("Review containers still present")


class PreviewCloseError(Exception):
    """Retain the reservation and stack if closing the isolated browser failed."""


@contextmanager
def managed_browser(*, headless: bool = False) -> Iterator[Browser]:
    """Only drivers started with protocol logging off may receive sessions."""
    quiet_transport()
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(
                headless=headless, handle_sigint=False, handle_sigterm=False, handle_sighup=False
            )
        except KeyboardInterrupt:
            # The driver may already have launched Chromium without returning a handle.
            raise PreviewCloseError from None
        try:
            _managed_browser_ids.add(id(browser))
            yield browser
        finally:
            _managed_browser_ids.discard(id(browser))
            try:
                browser.close()
            except Exception, KeyboardInterrupt:
                raise PreviewCloseError from None


def preview(scenarios: list[str], request: worktree.ReviewRequest) -> None:
    with managed_browser() as browser:
        baseline = open_history(browser)
        companions = [(name, open_scenario(browser, name)) for name in scenarios]
        verify_app(request)
        baseline.bring_to_front()
        print("History ready. Enter approve, cancel, rebuild or refresh.", flush=True)
        while (action := input().strip()) not in {"approve", "cancel", "rebuild"}:
            if action == "refresh":
                verify_app(request)
                verify_history(baseline)
                for name, page in companions:
                    verify_scenario(page, name)
                baseline.bring_to_front()
                print("History refreshed.", flush=True)


@contextmanager
def defer_cancellation() -> Iterator[None]:
    """Record cancellation without passing blocked signals to a child process."""
    pending = False

    def remember(signum: int, frame: object) -> None:
        nonlocal pending
        pending = True

    previous_int = signal.signal(signal.SIGINT, remember)
    try:
        previous_term = signal.signal(signal.SIGTERM, remember)
        try:
            yield
        finally:
            signal.signal(signal.SIGTERM, previous_term)
    finally:
        signal.signal(signal.SIGINT, previous_int)
    if pending:
        raise KeyboardInterrupt


def run_review(scenarios: list[str]) -> None:
    ticket_settings()
    run = worktree.subprocess_run
    checkout = worktree.current_checkout(run).resolve()
    directory = Path(
        run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"]).strip()
    )
    queue = worktree.ReviewQueue(directory / "review-queue", available)
    request = worktree.ReviewRequest(str(checkout), uuid4().hex, None, os.getpid())
    print(f"Review reservation {request.session}", flush=True)
    queue.acquire(request)
    watch = None
    can_release = True
    try:
        queue.check(request)
        ticket_settings()
        with defer_cancellation():
            watch = start(request)
        wait_ready(watch, request)
        preview(scenarios, request)
    except PreviewCloseError:
        can_release = False
        raise
    finally:
        if can_release:
            with defer_cancellation():
                if watch is not None:
                    stop(watch, request)
                queue.release(request)


def interrupt(signum: int, frame: object) -> None:
    raise KeyboardInterrupt


def main(scenarios: list[str]) -> int:
    quiet_transport()
    old_term = signal.signal(signal.SIGTERM, interrupt)
    try:
        run_review(scenarios)
    except Exception, KeyboardInterrupt:
        # Playwright, child processes and DB exceptions may contain credentials.
        print("Codex review failed. Check ticket setup and service ownership.", file=sys.stderr)
        return 1
    finally:
        signal.signal(signal.SIGTERM, old_term)
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--also", action="append", choices=SCENARIOS, default=[])
    raise SystemExit(main(parser.parse_args().also))
