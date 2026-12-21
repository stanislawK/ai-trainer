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
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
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
from ai_trainer.domain.users import NewUser, UserStatus
from scripts import dev_session, worktree
from scripts import seed_acceptance_history as seed

BASE = "http://localhost:8000"
HISTORY = f"{BASE}/history"
PENDING_SUB = "dev-history-pending"
PENDING_EMAIL = "dev-history-pending@example.com"
SCENARIOS = ("empty", "pending", "signed-out")
# Pinned Compose project and its singleton services in compose{,.dev}.yaml.
REVIEW_SERVICES = {
    f"ai-trainer-{name}-1" for name in ("app", "ingest", "migrate", "storage", "storage-init", "db")
}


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
            user = await users.create(identity)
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


def authenticate(page: Page, scenario: str = "history") -> None:
    # Sync Playwright owns the caller's event loop. Keep the async DB work off it.
    with ThreadPoolExecutor(max_workers=1) as pool:
        setup = seed_baseline() if scenario == "history" else scenario_session(scenario)
        cookie = pool.submit(asyncio.run, setup).result()
    page.context.add_cookies([cookie])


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


def services(*, all_states: bool = False) -> dict[str, tuple[str, str]]:
    """Only non-sensitive metadata. Paths can include spaces."""
    rows = worktree.subprocess_run(
        [
            "docker",
            "ps",
            *(["--all"] if all_states else []),
            "--no-trunc",
            "--filter",
            "label=com.docker.compose.project=ai-trainer",
            "--format",
            '{{.ID}} {{.Names}} {{.Label "com.docker.compose.oneoff"}} '
            '{{.Label "com.docker.compose.project.working_dir"}}',
        ]
    )
    result = {}
    for row in rows.splitlines():
        container, name, oneoff, checkout = row.split(" ", 3)
        if name in REVIEW_SERVICES:
            if oneoff.lower() != "false":
                raise worktree.WorktreeError("Cannot verify Compose service identity")
            result[container] = name, checkout
    return result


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
    ) and all(name == "ai-trainer-db-1" for name, _ in services().values())


def healthy() -> bool:
    try:
        with urlopen(f"{BASE}/health", timeout=5) as response:
            return bool(response.status == 200)
    except OSError:
        return False


def verify_app() -> None:
    run = worktree.subprocess_run
    if run(["make", "-s", "stack-owner"]).strip() != "self":
        raise RuntimeError("Cannot verify the running checkout")
    expected = urlsplit(str(ticket_settings().database_url)).path.removeprefix("/")
    # Ask the container for just the DB name, never its environment or DSN.
    actual = run(
        [
            "docker",
            "exec",
            "ai-trainer-app-1",
            "python",
            "-c",
            "import os, urllib.parse; u=urllib.parse.urlsplit(os.environ['DATABASE_URL']); "
            "print(u.path[1:] if u.hostname == 'db' and u.port == 5432 and not u.query else '')",
        ]
    )
    if actual.strip() != expected:
        raise RuntimeError("Wrong app database")


def wait_ready(watch: Popen[bytes]) -> None:
    deadline = time.monotonic() + 300
    while watch.poll() is None and time.monotonic() < deadline:
        if healthy():
            verify_app()
            return
        time.sleep(1)
    raise RuntimeError("Stack unavailable")


def require_owner(checkout: str) -> None:
    owner = Path(checkout)
    if not owner.is_absolute() or owner.resolve() != Path.cwd():
        raise RuntimeError("Cannot verify service ownership")


def preflight() -> tuple[set[str], set[str]]:
    # Compose can restart stopped services without updating their checkout labels.
    existing = services(all_states=True)
    running = services()
    for key, (name, checkout) in existing.items():
        if name != "ai-trainer-db-1" or key not in running:
            require_owner(checkout)
    if any(name != "ai-trainer-db-1" for name, _ in running.values()):
        raise RuntimeError("Review resource claimed during setup")
    return set(running), existing.keys() | running.keys()


def stop(
    watch: Popen[bytes], previous: set[str], existing: set[str], owned: set[str] | None
) -> None:
    with suppress(ProcessLookupError):
        os.killpg(watch.pid, signal.SIGTERM)
    watch.wait(timeout=30)
    containers = services(all_states=True)
    running = services()
    # The only time we discover IDs here is a failed startup before handoff.
    # After readiness even a same-checkout replacement belongs to someone else.
    if owned is None:
        owned = (containers.keys() - existing) | (running.keys() - previous)
    for key in containers.keys() & owned:
        require_owner(containers[key][1])
    started = running.keys() & owned
    if started:
        worktree.subprocess_run(["docker", "stop", *sorted(started)])
    if services().keys() & owned:
        raise RuntimeError("Services still running")
    created = (containers.keys() & owned) - existing
    if created:
        worktree.subprocess_run(["docker", "rm", *sorted(created)])
    if services(all_states=True).keys() & created:
        raise RuntimeError("Review containers still present")


class PreviewCloseError(Exception):
    """Retain the reservation and stack if closing the isolated browser failed."""


def preview(scenarios: list[str]) -> None:
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            headless=False, handle_sigint=False, handle_sigterm=False, handle_sighup=False
        )
        try:
            baseline = open_history(browser)
            companions = [(name, open_scenario(browser, name)) for name in scenarios]
            baseline.bring_to_front()
            print("History ready. Enter approve, cancel, rebuild or refresh.", flush=True)
            while (action := input().strip()) not in {"approve", "cancel", "rebuild"}:
                if action == "refresh":
                    verify_app()
                    verify_history(baseline)
                    for name, page in companions:
                        verify_scenario(page, name)
                    baseline.bring_to_front()
                    print("History refreshed.", flush=True)
        finally:
            try:
                browser.close()
            except Exception, KeyboardInterrupt:
                raise PreviewCloseError from None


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
    previous: set[str] = set()
    existing: set[str] = set()
    owned: set[str] | None = None
    watch = None
    can_release = True
    try:
        queue.check(request)
        ticket_settings()
        previous, existing = preflight()
        watch = Popen(
            ["make", "start"], start_new_session=True, stdout=DEVNULL, stderr=DEVNULL, stdin=DEVNULL
        )
        wait_ready(watch)
        # Pin IDs before opening the browser, including exited migration jobs.
        ready = services(all_states=True)
        running = services()
        owned = (ready.keys() - existing) | (running.keys() - previous)
        if not any(name == "ai-trainer-app-1" for name, _ in running.values()):
            raise RuntimeError("Review app stopped during setup")
        for key in owned:
            require_owner(ready[key][1])
        preview(scenarios)
    except PreviewCloseError:
        can_release = False
        raise
    finally:
        if can_release:
            if watch is not None:
                stop(watch, previous, existing, owned)
            queue.release(request)


def interrupt(signum: int, frame: object) -> None:
    raise KeyboardInterrupt


def main(scenarios: list[str]) -> int:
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
    # Playwright protocol debugging would include BrowserContext.addCookies.
    os.environ.pop("DEBUG", None)
    os.environ.pop("DEBUGP", None)
    os.environ.pop("PWDEBUG", None)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--also", action="append", choices=SCENARIOS, default=[])
    raise SystemExit(main(parser.parse_args().also))
