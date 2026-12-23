"""Hand a local ticket's synthetic History detail to its reviewer."""

import argparse
import asyncio
import fcntl
import hashlib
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
from subprocess import DEVNULL, Popen, check_output
from typing import cast
from urllib.parse import urlsplit
from urllib.request import urlopen
from uuid import uuid4

from PIL import Image
from playwright._impl._api_structures import SetCookieParam
from playwright.sync_api import (
    Browser,
    Page,
    Route,
    expect,
    sync_playwright,
)
from playwright.sync_api import (
    Error as PlaywrightError,
)

from ai_trainer.adapters.clock import UtcClock
from ai_trainer.adapters.db import build_engine, build_session_factory
from ai_trainer.adapters.sessions_repository import SqlAlchemySessionsRepository
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.domain.sessions import NewSession
from ai_trainer.domain.users import NewUser, UserAlreadyExistsError, UserStatus
from scripts import design_studio, dev_session, worktree
from scripts import seed_acceptance_history as seed

BASE = "http://localhost:8000"
HISTORY = f"{BASE}/history"
PENDING_SUB = "dev-history-pending"
PENDING_EMAIL = "dev-history-pending@example.com"
SCENARIOS = ("empty", "pending", "signed-out")
PROJECT = "ai-trainer"
REVIEW_SERVICES = {"app", "ingest", "migrate", "storage", "storage-init"}
SERVICE_NAMES = {f"{PROJECT}-{name}-1" for name in REVIEW_SERVICES}
STUDIO = "http://127.0.0.1:8010"


@dataclass(frozen=True)
class ReviewOptions:
    route: str = "/history"
    mock: str | None = None
    frame: str | None = None
    criteria: tuple[str, ...] = ()
    expected: str | None = None
    edge_expected: str | None = None
    account: str | None = None

    def __post_init__(self) -> None:
        route = urlsplit(self.route)
        if not self.route.startswith("/") or route.netloc or route.scheme:
            raise ValueError("Review requires a local app route")
        if not all(re.fullmatch(r"[a-zA-Z0-9_-]+", label) for label in self.criteria):
            raise ValueError("Invalid criterion ID")
        if len(set(self.criteria)) != len(self.criteria):
            raise ValueError("Duplicate criterion ID")
        if self.route != "/history" and not self.criteria:
            raise ValueError("Supply the criteria for this route")
        if self.route != "/history" and not self.onboarding and not self.expected:
            raise ValueError("Supply visible first-decision text for this route")
        if self.account not in {None, "history", "fresh", "empty", "pending", "signed-out"}:
            raise ValueError("Unknown review account")
        if self.route == "/history" and self.account not in {None, "history"}:
            raise ValueError("Use a specific route and criterion for a different History account")

    @property
    def onboarding(self) -> bool:
        return self.route == "/onboarding" or self.route.startswith("/onboarding/")

    @property
    def baseline_account(self) -> str:
        return self.account or ("fresh" if self.onboarding else "history")

    @property
    def first_route(self) -> str:
        return "/onboarding/sport" if self.route == "/onboarding" else self.route


DEFAULT_OPTIONS = ReviewOptions()


def revision(checkout: Path) -> str:
    """The reviewed HEAD and all local source changes, including untracked files."""

    def git(*args: str) -> bytes:
        return check_output(["git", *args], cwd=checkout)

    digest = hashlib.sha256(git("rev-parse", "HEAD"))
    digest.update(git("diff", "--binary", "HEAD"))
    digest.update(git("diff", "--cached", "--binary"))
    for name in git("ls-files", "--others", "--exclude-standard", "-z").split(b"\0")[:-1]:
        path = checkout / os.fsdecode(name)
        digest.update(name + b"\0")
        if path.is_symlink():
            digest.update(os.fsencode(os.readlink(path)))
        else:
            digest.update(path.read_bytes())
    return digest.hexdigest()


def image_digest(path: Path) -> str:
    data = path.read_bytes()
    with Image.open(io.BytesIO(data)) as image:
        image.load()
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class ReviewEvidence:
    directory: Path
    checkout: Path
    revision: str
    files: dict[str, str]
    return_link: str
    compare_link: str | None

    def valid(self) -> bool:
        try:
            return self.revision == revision(self.checkout) and all(
                image_digest(Path(path)) == digest for path, digest in self.files.items()
            )
        except OSError, ValueError:
            return False

    def payload(self) -> str:
        return (
            json.dumps(
                {
                    "revision": self.revision,
                    "files": self.files,
                    "return_link": self.return_link,
                    "compare_link": self.compare_link,
                },
                indent=2,
            )
            + "\n"
        )

    def record(self, filename: str) -> None:
        (self.directory / filename).write_text(self.payload())

    def current(self) -> bool:
        live = self.directory.parent.parent
        try:
            return (live / "current.json").read_text() == str(self.directory.relative_to(live))
        except OSError:
            return False

    def sealed(self) -> bool:
        try:
            return (self.directory / "evidence.json").read_text() == self.payload() and self.valid()
        except OSError:
            return False


def verify_approval(path: Path) -> int:
    """Recheck a recorded approval immediately before publishing the current checkout."""
    try:
        checkout = worktree.current_checkout(worktree.subprocess_run).resolve()
        path = path.resolve()
        if path.name != "approval.json" or not path.is_relative_to(checkout / ".acceptance"):
            raise ValueError("Invalid approval path")
        data = json.loads(path.read_text())
        if not isinstance(data, dict) or not isinstance(data.get("files"), dict):
            raise ValueError("Invalid approval evidence")
        evidence = ReviewEvidence(
            path.parent,
            checkout,
            data["revision"],
            data["files"],
            data["return_link"],
            data["compare_link"],
        )
        if not evidence.files or not evidence.current() or not evidence.sealed():
            raise ValueError("Missing or stale approval evidence")
    except OSError, ValueError, TypeError, KeyError:
        print("Approval verification failed. Repeat the live review.", file=sys.stderr)
        return 1
    print("Current review approval verified.", flush=True)
    return 0


def capture(page: Page, path: Path) -> Path:
    page.screenshot(path=path, animations="disabled")
    return path


def review_issue() -> str:
    database = urlsplit(str(ticket_settings().database_url)).path
    return database.removeprefix("/ai_trainer_wt")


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


async def seed_fresh() -> SetCookieParam:
    with io.StringIO() as output:
        await dev_session.main(settings=ticket_settings(), output=output, not_onboarded=True)
        return cast(SetCookieParam, json.loads(output.getvalue()))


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
        if scenario == "history":
            setup = seed_baseline()
        elif scenario == "fresh":
            setup = seed_fresh()
        else:
            setup = scenario_session(scenario)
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


def check_scenario(page: Page, scenario: str) -> bool:
    page.goto(HISTORY)
    response = page.reload()
    if scenario != "signed-out" and response is not None and response.status == 401:
        return False
    expect(page).to_have_url(HISTORY)
    if scenario == "empty":
        expect(page.get_by_text(seed.EMPTY_EMAIL, exact=True)).to_be_visible()
        expect(page.get_by_text("No sessions yet", exact=True)).to_be_visible()
    elif scenario == "pending":
        expect(page.get_by_text(f"Signed in as {PENDING_EMAIL}")).to_be_visible()
        expect(page.get_by_text("You're on the list", exact=True)).to_be_visible()
    else:
        expect(page.get_by_text("Please sign in", exact=True)).to_be_visible()
    return True


def verify_scenario(page: Page, scenario: str) -> None:
    if not check_scenario(page, scenario):
        authenticate(page, scenario)
        if not check_scenario(page, scenario):
            raise RuntimeError("Review companion session expired after retry")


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


def exercise_history(page: Page, directory: Path) -> dict[Path, str]:
    page.get_by_role("link", name="Close", exact=True).click()
    expect(page).to_have_url(HISTORY)
    listing = capture(page, directory / "history-list.png")
    captures = {listing: image_digest(listing)}
    page.get_by_role("link", name=re.compile(r"Tue\s*3\s*Nov")).click()
    detail = page.get_by_role("region", name="Saved session")
    expect(detail).to_contain_text("Back squat")
    expect(detail).to_contain_text("80 kg")
    other = capture(page, directory / "other-session.png")
    captures[other] = image_digest(other)
    verify_history(page)
    return captures


def route_state(page: Page, options: ReviewOptions, account: str, *, edge: bool = False) -> bool:
    """Verify the requested route using the chosen account, without repairing a lost session."""
    url = f"{BASE}{options.first_route}"
    response = page.goto(url)
    if response is None or page.url != url:
        raise RuntimeError("Cannot open first decision")
    if account == "signed-out":
        expect(page.get_by_text("Please sign in", exact=True)).to_be_visible()
        return response.status == 401
    if response.status == 401:
        return False
    if response.status != 200:
        raise RuntimeError("Cannot open first decision")
    if account == "pending":
        expect(page.get_by_text(f"Signed in as {PENDING_EMAIL}")).to_be_visible()
        expect(page.get_by_text("You're on the list", exact=True)).to_be_visible()
    else:
        marker = options.edge_expected if edge else options.expected
        if marker is None and account == "fresh" and options.onboarding:
            marker = "Pick a sport to start with"
        if not marker:
            raise ValueError("Supply visible edge-state text for this account")
        expect(page.get_by_text(marker, exact=True).first).to_be_visible()
        if account != "fresh":
            email = seed.EMPTY_EMAIL if account == "empty" else dev_session.DEV_SESSION_EMAIL
            expect(page.get_by_text(email, exact=True)).to_be_visible()
    return True


def verify_route(page: Page, options: ReviewOptions, account: str, *, edge: bool = False) -> None:
    if not route_state(page, options, account, edge=edge):
        authenticate(page, account)
        if not route_state(page, options, account, edge=edge):
            raise RuntimeError("Review session expired after retry")


def open_review_page(
    browser: Browser, options: ReviewOptions, account: str, *, edge: bool = False
) -> Page:
    if options.route == "/history":
        return open_scenario(browser, account) if edge else open_history(browser)
    page = browser.new_context().new_page()
    if account != "signed-out":
        authenticate(page, account)
    verify_route(page, options, account, edge=edge)
    return page


def first_decision(page: Page, options: ReviewOptions) -> None:
    if options.route == "/history":
        verify_history(page)
    else:
        if options.baseline_account == "fresh":
            authenticate(page, "fresh")
        verify_route(page, options, options.baseline_account)


def verify_edge(page: Page, options: ReviewOptions, account: str) -> None:
    if options.route == "/history":
        verify_scenario(page, account)
    else:
        verify_route(page, options, account, edge=True)


def capture_app(
    browser: Browser,
    url: str,
    *,
    size: tuple[int, int],
    theme: str,
    path: Path,
    account: str = "history",
) -> dict[str, object]:
    width, height = size
    context = browser.new_context(
        viewport={"width": width, "height": height}, device_scale_factor=1
    )
    try:
        page = context.new_page()
        if account != "signed-out":
            authenticate(page, account)
        page.add_init_script(f"localStorage.setItem('theme', {json.dumps(theme)});")
        external: set[str] = set()
        errors: list[str] = []
        network: list[str] = []
        origin = urlsplit(url)

        def route_request(route: Route) -> None:
            request_url = urlsplit(route.request.url)
            if request_url.scheme in {"http", "https"} and request_url.netloc != origin.netloc:
                external.add(request_url.netloc)
                route.abort()
            else:
                route.continue_()

        page.route("**/*", route_request)
        page.on(
            "console",
            lambda message: errors.append(message.type) if message.type == "error" else None,
        )
        page.on("pageerror", lambda _: errors.append("pageerror"))
        page.on("requestfailed", lambda request: network.append(urlsplit(request.url).path))
        page.on(
            "response",
            lambda response: (
                network.append(str(response.status)) if response.status >= 400 else None
            ),
        )
        response = page.goto(url)
        page.evaluate("document.fonts.ready")
        target = page.locator("html")
        result: dict[str, object] = target.evaluate(design_studio._PROBE_JS)
        result["ready"] = (
            response is not None
            and response.status == (401 if account == "signed-out" else 200)
            and page.url == url
            and result.get("actual_theme") == theme
            and bool(result.get("ready"))
        )
        capture(page, path)
        return {
            "source": "app",
            "viewport": f"{width}x{height}",
            "theme": theme,
            **result,
            "external": sorted(external),
            "console": len(errors),
            "network": len(network),
        }
    finally:
        context.close()


ARCHIVE_DEPENDENCIES = {
    "unpkg.com": (
        "/react@18.3.1/umd/react.production.min.js",
        "/react-dom@18.3.1/umd/react-dom.production.min.js",
        "/@babel/standalone@7.29.0/babel.min.js",
    ),
    "cdn.jsdelivr.net": (
        "/npm/daisyui@5.7.43",
        "/npm/@tailwindcss/browser@4.3.3",
        "/npm/lucide-static@1.47.0/icons/",
    ),
}


def capture_archive(
    browser: Browser,
    url: str,
    *,
    size: tuple[int, int],
    theme: str,
    selector: str | None,
    path: Path,
) -> dict[str, object]:
    """Render the approved archive in a cookie-free context with only its pinned dependencies."""
    width, height = size
    context = browser.new_context(
        viewport={"width": width, "height": height}, device_scale_factor=1
    )
    external: set[str] = set()
    blocked: set[str] = set()
    errors: list[str] = []
    network: list[str] = []
    try:
        page = context.new_page()
        page.set_default_timeout(10000)
        origin = urlsplit(url)

        def request_asset(route: Route) -> None:
            target = urlsplit(route.request.url)
            if (target.scheme, target.netloc) == (
                origin.scheme,
                origin.netloc,
            ) or target.scheme not in {"http", "https"}:
                route.continue_()
            elif target.scheme == "https" and any(
                target.path == prefix or (prefix.endswith("/") and target.path.startswith(prefix))
                for prefix in ARCHIVE_DEPENDENCIES.get(target.netloc, ())
            ):
                external.add(target.netloc)
                route.continue_()
            else:
                blocked.add(target.netloc)
                route.abort()

        page.route("**/*", request_asset)
        page.on(
            "console",
            lambda message: errors.append(message.type) if message.type == "error" else None,
        )
        page.on("pageerror", lambda _: errors.append("pageerror"))
        page.on("requestfailed", lambda request: network.append(urlsplit(request.url).path))
        page.on(
            "response",
            lambda response: (
                network.append(str(response.status)) if response.status >= 400 else None
            ),
        )
        page.goto(url, wait_until="load")
        target = page.locator(selector or "html")
        target.wait_for(state="visible")
        page.evaluate("document.fonts.ready")
        result: dict[str, object] = target.evaluate(design_studio._PROBE_JS)
        result["ready"] = (
            bool(result["ready"])
            and result.get("actual_theme") == theme
            and not (blocked or errors or network)
        )
        if selector:
            target.screenshot(path=path, animations="disabled")
        else:
            if page.locator("[data-screen-label]").count() > 1:
                result.update(ready=False, error="frame selector required")
            capture(page, path)
        with Image.open(path) as image:
            result["ready"] = bool(result["ready"]) and image.size == size
    except PlaywrightError as error:
        result = {"ready": False, "error": type(error).__name__}
    finally:
        context.close()
    return {
        "source": "archive",
        "viewport": f"{width}x{height}",
        "theme": theme,
        **result,
        "external": sorted(external),
        "blocked": sorted(blocked),
        "console": len(errors),
        "network": len(network),
    }


def capture_comparisons(
    browser: Browser, request: worktree.ReviewRequest, options: ReviewOptions, url: str, issue: str
) -> dict[Path, str]:
    assert options.mock is not None
    root = Path(request.checkout)
    references = design_studio.resolve_design(root, options.mock)
    parity = root / ".acceptance" / issue / "parity"
    parity.mkdir(parents=True, exist_ok=True)
    prefix = re.sub(r"[^a-z0-9]+", "-", options.mock.lower()).strip("-")
    design_studio._clear_capture(parity, prefix)
    rows = []
    paths: dict[Path, str] = {}
    for width, height, device in design_studio._VIEWPORTS:
        source, reference = references[device]
        for theme in design_studio._THEMES:
            suffix = f"{width}x{height}-{theme}.png"
            mock = parity / f"{prefix}-mock-{suffix}"
            app = parity / f"{prefix}-app-{suffix}"
            selector = (
                options.frame.format(
                    device=device,
                    device_short={"phone": "mob", "desktop": "desk"}[device],
                    theme=theme.removeprefix("trainer-"),
                )
                if options.frame
                else None
            )
            mock_url = f"{STUDIO}{reference}?theme={theme}"
            if source == "archive":
                rows.append(
                    capture_archive(
                        browser,
                        mock_url,
                        size=(width, height),
                        theme=theme,
                        selector=selector,
                        path=mock,
                    )
                )
            else:
                rows.append(
                    design_studio._capture_page(
                        browser,
                        mock_url,
                        source=source,
                        size=(width, height),
                        theme=theme,
                        selector=selector,
                        path=mock,
                    )
                )
            if not rows[-1].get("ready"):
                raise RuntimeError("Comparison capture is incomplete")
            paths[mock] = image_digest(mock)
            rows.append(
                capture_app(
                    browser,
                    url,
                    size=(width, height),
                    theme=theme,
                    path=app,
                    account=options.baseline_account,
                )
            )
            if any(
                not row.get("ready")
                or (
                    row.get("source") != "archive"
                    and (row.get("external") or row.get("console") or row.get("network"))
                )
                for row in rows[-2:]
            ):
                raise RuntimeError("Comparison capture is incomplete")
            paths[app] = image_digest(app)
            if image_digest(mock) != paths[mock]:
                raise RuntimeError("Mock capture changed before stitching")
            pair = design_studio.ParityPair(prefix, f"{width}x{height}", theme, mock, app)
            stitched = design_studio.stitch_pair(pair, output_dir=parity)
            paths[stitched] = image_digest(stitched)
    design_studio._write_capture_probes(parity, options.mock, url, rows)
    return paths


def select_round(request: worktree.ReviewRequest, issue: str, round_number: int) -> Path:
    """Atomically supersede the prior review, including a cancelled or waiting attempt."""
    live = Path(request.checkout) / ".acceptance" / issue / "live"
    live.mkdir(parents=True, exist_ok=True)
    current = live / "current.json"
    directory = live / request.session / str(round_number)
    with (live / "current.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if (
            round_number
            and current.exists()
            and not current.read_text().startswith(request.session + "/")
        ):
            raise RuntimeError("Another live review superseded this session")
        temporary = live / "current.tmp"
        temporary.write_text(str(directory.relative_to(live)))
        temporary.replace(current)
    return directory


def seal_evidence(
    directory: Path,
    request: worktree.ReviewRequest,
    current_revision: str,
    files: dict[str, str],
    *,
    return_link: str,
    compare_link: str | None,
) -> ReviewEvidence:
    evidence = ReviewEvidence(
        directory,
        Path(request.checkout),
        current_revision,
        dict(files),
        return_link,
        compare_link,
    )
    if not evidence.current() or not evidence.valid():
        raise RuntimeError("Review revision or evidence changed during capture")
    evidence.record("evidence.json")
    print(f"Evidence ready: {directory / 'evidence.json'}", flush=True)
    print(f"Return link: {return_link}", flush=True)
    if compare_link:
        print(f"Design left / App right, curtain slider: {compare_link}", flush=True)
    return evidence


@dataclass
class LiveReview:
    browser: Browser
    request: worktree.ReviewRequest
    options: ReviewOptions
    baseline: Page
    companions: list[tuple[str, Page]]
    issue: str
    round: int = 0
    evidence: ReviewEvidence | None = None
    comparison: Page | None = None

    def record_capture(self, path: Path) -> None:
        self.files[str(path)] = image_digest(path)

    def shot(self, page: Page, path: Path) -> None:
        self.record_capture(capture(page, path))

    def refresh(self, *, initial: bool = False) -> None:
        self.evidence = None
        self.refresh_required = False
        self.round += 1
        self.directory = select_round(self.request, self.issue, self.round)
        self.directory.mkdir(parents=True)
        self.current_revision = revision(Path(self.request.checkout))
        verify_app(self.request)
        self.files: dict[str, str] = {}
        if not initial:
            self.reopen_live_pages()
        if self.options.route == "/history":
            for path, digest in exercise_history(self.baseline, self.directory).items():
                self.files[str(path)] = digest
        self.shot(self.baseline, self.directory / "first-decision.png")
        for name, page in self.companions:
            self.shot(page, self.directory / f"edge-{name}.png")
        self.compare_link: str | None = None
        if self.options.mock:
            self.prepare_comparisons()
        self.baseline.bring_to_front()
        self.captured: set[str] = set()
        if not self.options.criteria:
            self.ready()
            if self.options.route == "/history":
                print("History ready." if initial else "History refreshed.", flush=True)
        else:
            print("Exercise and capture every criterion, then enter ready.", flush=True)

    def reopen_live_pages(self) -> None:
        if self.baseline.is_closed():
            self.baseline = open_review_page(
                self.browser, self.options, self.options.baseline_account
            )
        else:
            first_decision(self.baseline, self.options)
        for index, (name, page) in enumerate(self.companions):
            if page.is_closed():
                self.companions[index] = (
                    name,
                    open_review_page(self.browser, self.options, name, edge=True),
                )
            else:
                verify_edge(page, self.options, name)

    def prepare_comparisons(self) -> None:
        comparisons = capture_comparisons(
            self.browser, self.request, self.options, self.baseline.url, self.issue
        )
        for path, digest in comparisons.items():
            self.files[str(path)] = digest
            saved = self.directory / path.name
            saved.write_bytes(path.read_bytes())
            self.files[str(saved)] = digest
        self.compare_link = f"{STUDIO}/compare/{self.issue}"
        if self.comparison is None or self.comparison.is_closed():
            self.comparison = self.baseline.context.new_page()
        self.comparison.goto(self.compare_link)
        expect(self.comparison.locator("#curtain-range")).to_be_attached()

    def block(self) -> None:
        print("Approval blocked: missing or stale evidence. Refresh and repeat review.", flush=True)
        self.evidence = None
        self.refresh_required = True

    def capture_valid(self) -> bool:
        if self.refresh_required:
            return False
        try:
            return all(image_digest(Path(path)) == digest for path, digest in self.files.items())
        except OSError, ValueError:
            return False

    def capture_criterion(self, command: str) -> None:
        label, _, scenario = command.partition(" ")
        if label not in self.options.criteria:
            print("Unknown criterion ID", flush=True)
            return
        page = dict(self.companions).get(scenario) if scenario else self.baseline
        if page is None:
            print("Unknown edge scenario", flush=True)
            return
        if page.is_closed() or not self.capture_valid():
            self.block()
            return
        self.evidence = None
        self.shot(page, self.directory / f"criterion-{label}.png")
        self.captured.add(label)

    def ready(self) -> None:
        if not self.capture_valid():
            self.block()
            return
        if self.evidence is not None:
            # Never replace the capture-time digests of a sealed round.
            if not self.evidence.sealed():
                self.block()
            return
        if self.options.criteria and self.captured != set(self.options.criteria):
            print("Review evidence is incomplete", flush=True)
            return
        if self.options.criteria:
            first_decision(self.baseline, self.options)
            self.shot(self.baseline, self.directory / "first-decision.png")
            self.baseline.bring_to_front()
        self.evidence = seal_evidence(
            self.directory,
            self.request,
            self.current_revision,
            self.files,
            return_link=self.baseline.url,
            compare_link=self.compare_link,
        )

    def live_valid(self) -> bool:
        if self.baseline.is_closed() or any(page.is_closed() for _, page in self.companions):
            return False
        if self.compare_link and (
            self.comparison is None
            or self.comparison.is_closed()
            or self.comparison.url != self.compare_link
        ):
            return False
        try:
            if self.options.route == "/history":
                valid = check_history(self.baseline) and all(
                    check_scenario(page, name) for name, page in self.companions
                )
            else:
                valid = route_state(
                    self.baseline, self.options, self.options.baseline_account
                ) and all(
                    route_state(page, self.options, name, edge=True)
                    for name, page in self.companions
                )
            if self.comparison is not None:
                response = self.comparison.reload()
                if (
                    response is None
                    or response.status != 200
                    or self.comparison.url != self.compare_link
                ):
                    return False
                expect(self.comparison.locator("#curtain-range")).to_be_attached()
            self.baseline.bring_to_front()
            return valid
        except PlaywrightError, AssertionError, RuntimeError:
            return False

    def approve(self) -> ReviewEvidence | None:
        verify_app(self.request)
        if self.evidence is None and self.capture_valid():
            # Too early, not stale: keep the round so the remaining criteria can be captured.
            print("Approval blocked: capture every criterion, then enter ready.", flush=True)
            return None
        if (
            self.evidence is not None
            and self.evidence.current()
            and self.evidence.sealed()
            and self.live_valid()
        ):
            return self.evidence
        self.block()
        return None


def preview(
    scenarios: list[str], request: worktree.ReviewRequest, options: ReviewOptions = DEFAULT_OPTIONS
) -> ReviewEvidence | None:
    with managed_browser() as browser:
        baseline = open_review_page(browser, options, options.baseline_account)
        default_edge = "empty" if options.route == "/history" else "signed-out"
        companions = [
            (name, open_review_page(browser, options, name, edge=True))
            for name in (scenarios or [default_edge])
        ]
        live = LiveReview(browser, request, options, baseline, companions, review_issue())
        live.refresh(initial=True)
        print(
            "Enter approve, cancel, rebuild, refresh, "
            "capture <criterion> [<edge scenario>] or ready.",
            flush=True,
        )
        while True:
            action = input().strip()
            if action in {"cancel", "rebuild"}:
                return None
            if action == "approve":
                if approved := live.approve():
                    return approved
            elif action == "refresh":
                live.refresh()
            elif action.startswith("capture "):
                live.capture_criterion(action.removeprefix("capture "))
            elif action == "ready":
                live.ready()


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


def run_review(scenarios: list[str], options: ReviewOptions = DEFAULT_OPTIONS) -> None:
    ticket_settings()
    run = worktree.subprocess_run
    checkout = worktree.current_checkout(run).resolve()
    directory = Path(
        run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"]).strip()
    )
    queue = worktree.ReviewQueue(directory / "review-queue", available)
    request = worktree.ReviewRequest(
        str(checkout), uuid4().hex, 8010 if options.mock else None, os.getpid()
    )
    select_round(request, review_issue(), 0)
    if options.mock:
        design_studio.resolve_design(checkout, options.mock)
    print(f"Review reservation {request.session}", flush=True)
    queue.acquire(request)
    watch = None
    studio = None
    approved = None
    can_release = True
    try:
        queue.check(request)
        ticket_settings()
        with defer_cancellation():
            watch = start(request)
        wait_ready(watch, request)
        if options.mock:
            with defer_cancellation():
                studio = start_studio()
            wait_studio(studio)
        approved = preview(scenarios, request, options)
    except PreviewCloseError:
        can_release = False
        raise
    finally:
        if can_release:
            with defer_cancellation():
                try:
                    if studio is not None:
                        stop_studio(studio)
                finally:
                    if watch is not None:
                        stop(watch, request)
                queue.release(request)
    if approved is not None:
        if not approved.current() or not approved.sealed():
            raise RuntimeError("Review revision changed before approval was recorded")
        approved.record("approval.json")
        print(f"Approval recorded: {approved.directory / 'approval.json'}", flush=True)


def start_studio() -> Popen[bytes]:
    if not worktree.review_port_free(8010):
        raise RuntimeError("Studio port is in use")
    return Popen(
        ["make", "design-studio", "port=8010"],
        start_new_session=True,
        env={
            key: value
            for key, value in os.environ.items()
            if key not in {"MAKEFLAGS", "MAKEFILES", "GNUMAKEFLAGS", "MFLAGS", "MAKEOVERRIDES"}
        },
        stdout=DEVNULL,
        stderr=DEVNULL,
        stdin=DEVNULL,
    )


def wait_studio(process: Popen[bytes]) -> None:
    deadline = time.monotonic() + 120
    while process.poll() is None and time.monotonic() < deadline:
        try:
            with urlopen(f"{STUDIO}/health", timeout=5) as response:
                if response.status == 200:
                    return
        except OSError:
            pass
        time.sleep(1)
    raise RuntimeError("Studio unavailable")


def stop_studio(process: Popen[bytes]) -> None:
    with suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGTERM)
    process.wait(timeout=30)
    if not worktree.review_port_free(8010):
        raise RuntimeError("Studio port still in use")


def interrupt(signum: int, frame: object) -> None:
    raise KeyboardInterrupt


def main(scenarios: list[str], options: ReviewOptions | None = None) -> int:
    quiet_transport()
    old_term = signal.signal(signal.SIGTERM, interrupt)
    try:
        if options is None:
            run_review(scenarios)
        else:
            run_review(scenarios, options)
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
    parser.add_argument("--route", default="/history")
    parser.add_argument("--mock")
    parser.add_argument("--frame")
    parser.add_argument("--expect")
    parser.add_argument("--edge-expect")
    parser.add_argument("--account", choices=("history", "fresh", "empty", "pending", "signed-out"))
    parser.add_argument("--criterion", action="append", default=[])
    parser.add_argument("--verify-approval", type=Path)
    args = parser.parse_args()
    if args.verify_approval is not None:
        raise SystemExit(verify_approval(args.verify_approval))
    raise SystemExit(
        main(
            args.also,
            ReviewOptions(
                args.route,
                args.mock,
                args.frame,
                tuple(args.criterion),
                args.expect,
                args.edge_expect,
                args.account,
            ),
        )
    )
