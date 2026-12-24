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
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import timedelta
from functools import partial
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
    BrowserType,
    Page,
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
from ai_trainer.web import active_user_gate
from scripts import design_studio, dev_session, worktree
from scripts import seed_acceptance_history as seed
from scripts.seed.__main__ import seed as seed_user
from scripts.seed.guard import local_checkout
from scripts.seed.scenario import Account, SeedData, combine, discover, select

BASE = "http://localhost:8000"
HISTORY = f"{BASE}/history"
SIGN_IN = "/sign-in"
PENDING_SUB = "dev-history-pending"
PENDING_EMAIL = "dev-history-pending@example.com"
SCENARIOS = ("empty", "pending", "signed-out")
PROJECT = "ai-trainer"
REVIEW_SERVICES = {"app", "ingest", "migrate", "storage", "storage-init"}
SERVICE_NAMES = {f"{PROJECT}-{name}-1" for name in REVIEW_SERVICES}
STUDIO = "http://127.0.0.1:8010"
ACCOUNTS = ("history", "fresh", "empty", "pending", "signed-out")
SEED_PREFIX = "seed:"


class ReviewError(ValueError):
    """A refusal written here, free of session or database details, so it is safe to print."""


def is_seed(account: str | None) -> bool:
    return account is not None and account.startswith(SEED_PREFIX)


def seed_plan(account: str) -> tuple[Account, SeedData]:
    """The user and data that `seed:<scenario>[,<scenario>]` names, dated from now."""
    try:
        chosen = select(account.removeprefix(SEED_PREFIX).split(","), discover())
        user, data = combine(chosen, UtcClock().now())
    except seed.SeedError as error:
        raise ReviewError(str(error)) from None
    if user.status is not UserStatus.ACTIVE or not user.onboarded:
        raise ReviewError("Use --account fresh or pending instead of a seed account like them")
    return user, data


@dataclass(frozen=True)
class ReviewOptions:
    route: str = "/history"
    mock: str | None = None
    frame: str | None = None
    criteria: tuple[str, ...] = ()
    expected: str | None = None
    edge_expected: str | None = None
    account: str | None = None
    changed: str | None = None
    differences: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        route = urlsplit(self.route)
        if not self.route.startswith("/") or route.netloc or route.scheme:
            raise ReviewError("Review requires a local app route")
        if not all(re.fullmatch(r"[a-zA-Z0-9_-]+", label) for label in self.criteria):
            raise ReviewError("Invalid criterion ID")
        if len(set(self.criteria)) != len(self.criteria):
            raise ReviewError("Duplicate criterion ID")
        self._check_account()
        self._check_mock()

    def _check_account(self) -> None:
        if self.account is not None and is_seed(self.account):
            seed_plan(self.account)
        elif self.account not in {None, *ACCOUNTS}:
            raise ReviewError(
                f"Unknown review account. Use {', '.join(ACCOUNTS)} or seed:<scenario>[,<scenario>]"
            )
        if self.guided_history:
            if self.account not in {None, "history"}:
                raise ReviewError(
                    "Use a specific route and criterion for a different History account"
                )
            return
        if not self.criteria:
            raise ReviewError("Supply the criteria for this route with --criterion")
        if self.baseline_account not in {"pending", "signed-out"}:
            self._check_first_page()

    def _check_first_page(self) -> None:
        if not self.onboarding:
            if self.baseline_account == "fresh" and not active_user_gate._is_onboarding_exempt(
                self.path
            ):
                raise ReviewError("The fresh account has not finished onboarding to open this page")
            if not self.expected:
                raise ReviewError("Supply visible first-decision text for this route with --expect")
        elif self.baseline_account != "fresh":
            raise ReviewError("An onboarded account is redirected away from onboarding")
        elif self.first_route != "/onboarding/sport":
            raise ReviewError(
                "The fresh account starts at /onboarding/sport. Open that route "
                "and walk to the later cards from there"
            )

    def _check_mock(self) -> None:
        if self.mock is None:
            if self.frame or self.changed or self.differences:
                raise ReviewError("--frame, --changed and --difference need --mock")
            return
        if not (self.changed and self.changed.strip()):
            raise ReviewError("Name the changed area for the mock comparison with --changed")
        if not all(text.strip() for text in self.differences):
            raise ReviewError("Give each --difference its reason, or leave it out")
        try:
            design_studio.frame_selector(self.frame, "phone", "trainer-dark")
        except KeyError, IndexError, ValueError:
            raise ReviewError("--frame accepts only {device}, {device_short} and {theme}") from None

    def check_edges(self, scenarios: Sequence[str]) -> None:
        """Refuse an edge that could only fail after the whole stack has started."""
        if self.guided_history or "empty" not in scenarios:
            return
        if self.onboarding:
            raise ReviewError("The empty account is onboarded. Use another --also for onboarding")
        if not self.edge_expected:
            raise ReviewError("Supply visible text for --also empty with --edge-expect")

    @property
    def path(self) -> str:
        return urlsplit(self.route).path

    @property
    def guided_history(self) -> bool:
        """The handoff of the two November workouts, which only the controller's accounts hold."""
        return self.route == "/history" and not is_seed(self.account)

    @property
    def signed_out_status(self) -> int:
        """A first visit home goes to sign-in. Every other page is refused in place."""
        return 200 if self.path in {"/", SIGN_IN} else 401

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
    changed: str | None
    differences: tuple[str, ...]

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
                    "changed": self.changed,
                    "differences": self.differences,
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
            data["changed"],
            tuple(data["differences"]),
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
        if scenario == "empty":
            await seed.seed_empty(factory)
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


def seed_settings() -> seed.SeedSettings:
    """The controller's own check and the seed command's, because a seed run deletes a user."""
    settings = ticket_settings()
    if not local_checkout(settings, allow_main=False):
        raise ReviewError("Seeding needs this worktree's own local development database")
    return settings


async def seed_account(account: str) -> SetCookieParam:
    """Rebuild the seed user, which ends its open sessions, and sign it in."""
    settings = seed_settings()
    user, data = seed_plan(account)
    engine = build_engine(str(settings.database_url))
    try:
        signed_in = await seed_user(
            build_session_factory(engine), UtcClock(), user, data, settings, open_browser=True
        )
    finally:
        await engine.dispose()
    assert signed_in is not None, "open_browser returns the cookie"
    # The seed command uses PUBLIC_BASE_URL's host. The review browses BASE.
    return cast(SetCookieParam, {**signed_in[0], "domain": urlsplit(BASE).hostname})


async def renew_seed_session(account: str) -> SetCookieParam:
    """Sign the seed user in again and keep its data and other sessions."""
    settings = seed_settings()
    expected, _ = seed_plan(account)
    engine = build_engine(str(settings.database_url))
    try:
        factory = build_session_factory(engine)
        user = await SqlAlchemyUsersRepository(factory).get_by_sub(expected.sub)
        if user is None:
            return await seed_account(account)
        if (user.email, user.status) != (expected.email, expected.status):
            raise ValueError("Unexpected review identity")
        session = await SqlAlchemySessionsRepository(factory).create(
            NewSession(
                user_id=user.id,
                expires_at=UtcClock().now() + timedelta(days=settings.session_ttl_days),
            )
        )
        return cast(
            SetCookieParam,
            dev_session.build_cookie_payload(session, secure=settings.session_cookie_secure),
        )
    finally:
        await engine.dispose()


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


def authenticate(page: Page, scenario: str = "history", restore: bool = False) -> None:
    """Sign `scenario` in. Only `restore` rebuilds a seed user: that ends its other sessions."""
    if id(page.context.browser) not in _managed_browser_ids:
        raise RuntimeError("Review sessions require a managed browser")
    # Sync Playwright owns the caller's event loop. Keep the async DB work off it.
    with ThreadPoolExecutor(max_workers=1) as pool:
        if scenario == "history":
            setup = seed_baseline()
        elif scenario == "fresh":
            setup = seed_fresh()
        elif is_seed(scenario):
            setup = seed_account(scenario) if restore else renew_seed_session(scenario)
        else:
            setup = scenario_session(scenario)
        try:
            cookie = pool.submit(asyncio.run, setup).result()
        except seed.SeedError as error:
            raise ReviewError(str(error)) from None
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
    if existing := sorted(service.name for service in containers() if service.ordinary):
        raise ReviewError(f"Resolve these existing containers first: {', '.join(existing)}")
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
def launched(chromium: BrowserType, *, headless: bool) -> Iterator[Browser]:
    try:
        browser = chromium.launch(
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


@contextmanager
def managed_browser(*, headless: bool = False) -> Iterator[Browser]:
    """Only drivers started with protocol logging off may receive sessions."""
    quiet_transport()
    with sync_playwright() as pw, launched(pw.chromium, headless=headless) as browser:
        yield browser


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


def account_email(account: str) -> str:
    if is_seed(account):
        return seed_plan(account)[0].email
    return seed.EMPTY_EMAIL if account == "empty" else dev_session.DEV_SESSION_EMAIL


def route_state(page: Page, options: ReviewOptions, account: str, *, edge: bool = False) -> bool:
    """Verify the requested route using the chosen account, without repairing a lost session."""
    url = f"{BASE}{options.first_route}"
    response = page.goto(url)
    if account == "signed-out" and options.signed_out_status == 200:
        url = f"{BASE}{SIGN_IN}"
    if response is None or page.url != url:
        raise RuntimeError("Cannot open first decision")
    if account == "signed-out":
        if options.signed_out_status == 200:
            expect(page.locator("[data-google-sign-in]")).to_be_visible()
            return response.status == 200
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
        assert marker, "ReviewOptions requires the text"
        expect(page.get_by_text(marker, exact=True).first).to_be_visible()
        if account != "fresh":
            # A page may also list the account, as the admin's own people table does.
            sidebar = page.get_by_role("complementary", name="Primary")
            expect(sidebar.get_by_text(account_email(account), exact=True)).to_be_visible()
    return True


def verify_route(page: Page, options: ReviewOptions, account: str, *, edge: bool = False) -> None:
    if not route_state(page, options, account, edge=edge):
        authenticate(page, account)
        if not route_state(page, options, account, edge=edge):
            raise RuntimeError("Review session expired after retry")


def open_review_page(
    browser: Browser, options: ReviewOptions, account: str, *, edge: bool = False
) -> Page:
    if options.guided_history:
        return open_scenario(browser, account) if edge else open_history(browser)
    page = browser.new_context().new_page()
    if account != "signed-out":
        authenticate(page, account, True)
    verify_route(page, options, account, edge=edge)
    return page


def first_decision(page: Page, options: ReviewOptions) -> None:
    """Restore the starting data and session, whatever the reviewer changed while trying it."""
    if options.baseline_account != "signed-out":
        authenticate(page, options.baseline_account, True)
    if options.guided_history:
        verify_history(page)
    else:
        verify_route(page, options, options.baseline_account)


def session_open(page: Page) -> bool:
    """A fresh athlete may finish onboarding while trying it. Only the session has to hold."""
    if not page.url.startswith(f"{BASE}/"):
        return False
    response = page.goto(page.url)
    return response is not None and response.status == 200


def verify_edge(page: Page, options: ReviewOptions, account: str) -> None:
    if options.guided_history:
        verify_scenario(page, account)
    else:
        verify_route(page, options, account, edge=True)


def require_capture(row: Mapping[str, object]) -> None:
    """Refuse a comparison side that is incomplete, noisy or used an unapproved network host."""
    outside = row.get("blocked" if row.get("source") == "archive" else "external")
    if not row.get("ready") or outside or row.get("console") or row.get("network"):
        details = ", ".join(
            f"{key}={row[key]}"
            for key in ("ready", "error", "geometry", "blocked", "console", "network")
            if row.get(key) or key == "ready"
        )
        raise ReviewError(
            f"Comparison capture is incomplete for {row.get('source')} "
            f"{row.get('viewport')} {row.get('theme')}: {details}"
        )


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
    account = options.baseline_account
    signed_out = account == "signed-out"
    rows = []
    paths: dict[Path, str] = {}
    for width, height, device in design_studio._VIEWPORTS:
        source, reference = references[device]
        for theme in design_studio._THEMES:
            suffix = f"{width}x{height}-{theme}.png"
            mock = parity / f"{prefix}-mock-{suffix}"
            app = parity / f"{prefix}-app-{suffix}"
            row = design_studio._capture_page(
                browser,
                f"{STUDIO}{reference}?theme={theme}",
                source=source,
                size=(width, height),
                theme=theme,
                selector=design_studio.frame_selector(options.frame, device, theme),
                path=mock,
            )
            require_capture(row)
            rows.append(row)
            paths[mock] = image_digest(mock)
            row = design_studio._capture_page(
                browser,
                url,
                source="app",
                size=(width, height),
                theme=theme,
                selector=None,
                path=app,
                sign_in=None if signed_out else partial(authenticate, scenario=account),
                status=options.signed_out_status if signed_out else 200,
            )
            require_capture(row)
            rows.append(row)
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
            raise ReviewError("Another live review superseded this session")
        temporary = live / "current.tmp"
        temporary.write_text(str(directory.relative_to(live)))
        temporary.replace(current)
    return directory


def seal_evidence(evidence: ReviewEvidence) -> ReviewEvidence:
    if not evidence.current() or not evidence.valid():
        raise ReviewError("Review revision or evidence changed during capture")
    evidence.record("evidence.json")
    print(f"Evidence ready: {evidence.directory / 'evidence.json'}", flush=True)
    print(f"Return link: {evidence.return_link}", flush=True)
    if evidence.compare_link:
        print(f"Changed area: {evidence.changed}", flush=True)
        for difference in evidence.differences or ("none",):
            print(f"Intended difference: {difference}", flush=True)
        print(f"Design left / App right, curtain slider: {evidence.compare_link}", flush=True)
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
        if self.options.guided_history:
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
            if self.options.guided_history:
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
        # A visible window can draw scrollbars inside the frame, which clip the mock.
        with launched(self.browser.browser_type, headless=True) as hidden:
            comparisons = capture_comparisons(
                hidden, self.request, self.options, self.baseline.url, self.issue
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
        # Criterion IDs have no dot, so an edge capture never replaces another image.
        name = f"criterion-{label}.{scenario}.png" if scenario else f"criterion-{label}.png"
        self.shot(page, self.directory / name)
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
            ReviewEvidence(
                self.directory,
                Path(self.request.checkout),
                self.current_revision,
                dict(self.files),
                self.baseline.url,
                self.compare_link,
                self.options.changed,
                self.options.differences,
            )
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
            if self.options.guided_history:
                valid = check_history(self.baseline) and all(
                    check_scenario(page, name) for name, page in self.companions
                )
            else:
                account = self.options.baseline_account
                valid = (
                    session_open(self.baseline)
                    if account == "fresh"
                    else route_state(self.baseline, self.options, account)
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


def run_action(live: LiveReview, action: str) -> ReviewEvidence | None:
    """Run one command. A failure keeps the window open so its cause can be repaired."""
    try:
        if action == "approve":
            return live.approve()
        if action == "refresh":
            live.refresh()
        elif action == "ready":
            live.ready()
        elif action.startswith("capture "):
            live.capture_criterion(action.removeprefix("capture "))
    except ReviewError as error:
        print(f"Command failed: {error}", flush=True)
        live.block()
    except PreviewCloseError:
        raise
    except Exception:
        # Other messages may contain credentials.
        print(
            "Command failed: the app, a page, its expected text or its session is not as reviewed.",
            flush=True,
        )
        live.block()
    return None


def preview(
    scenarios: list[str], request: worktree.ReviewRequest, options: ReviewOptions = DEFAULT_OPTIONS
) -> ReviewEvidence | None:
    with managed_browser() as browser:
        baseline = open_review_page(browser, options, options.baseline_account)
        default_edge = "empty" if options.guided_history else "signed-out"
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
            if approved := run_action(live, action):
                return approved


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


def check_mock(checkout: Path, mock: str | None) -> None:
    if mock:
        try:
            design_studio.resolve_design(checkout, mock)
        except ValueError as error:
            raise ReviewError(str(error)) from None


def run_review(scenarios: list[str], options: ReviewOptions = DEFAULT_OPTIONS) -> None:
    # Refuse bad options before superseding an approval, queueing or starting anything.
    options.check_edges(scenarios)
    if is_seed(options.account):
        seed_settings()
    else:
        ticket_settings()
    run = worktree.subprocess_run
    checkout = worktree.current_checkout(run).resolve()
    check_mock(checkout, options.mock)
    directory = Path(
        run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"]).strip()
    )
    queue = worktree.ReviewQueue(directory / "review-queue", available)
    request = worktree.ReviewRequest(
        str(checkout), uuid4().hex, 8010 if options.mock else None, os.getpid()
    )
    select_round(request, review_issue(), 0)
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
                # On timeout, release itself reports what is still occupied.
                wait_free(lambda: available(request))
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


# Closed connections hold a port in TIME_WAIT: 30 s on macOS, 60 s on Linux.
PORT_WAIT_SECONDS = 75.0


def wait_free(free: Callable[[], bool]) -> bool:
    deadline = time.monotonic() + PORT_WAIT_SECONDS
    while not free():
        if time.monotonic() >= deadline:
            return False
        time.sleep(1)
    return True


def stop_studio(process: Popen[bytes]) -> None:
    with suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGTERM)
    process.wait(timeout=30)
    if not wait_free(lambda: worktree.review_port_free(8010)):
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
    except ReviewError as error:
        print(f"Codex review failed: {error}", file=sys.stderr)
        return 1
    except Exception, KeyboardInterrupt:
        # Playwright, child processes and DB exceptions may contain credentials.
        print("Codex review failed. Check ticket setup and service ownership.", file=sys.stderr)
        return 1
    finally:
        signal.signal(signal.SIGTERM, old_term)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--also", action="append", choices=SCENARIOS, default=[])
    parser.add_argument("--route", default="/history")
    parser.add_argument("--account", help=f"{', '.join(ACCOUNTS)} or seed:<scenario>[,<scenario>]")
    parser.add_argument("--criterion", action="append", default=[], help="one per AC, repeatable")
    parser.add_argument("--expect", help="exact text visible at the first decision")
    parser.add_argument("--edge-expect", help="exact text visible with --also empty")
    parser.add_argument("--mock", help="screen name in docs/design/README.md")
    parser.add_argument("--frame", help="selector with {device}, {device_short} and {theme}")
    parser.add_argument("--changed", help="what changed, required with --mock")
    parser.add_argument(
        "--difference",
        action="append",
        default=[],
        help="an intended difference from the mock and its reason, repeatable",
    )
    parser.add_argument("--verify-approval", type=Path)
    return parser


def parse_options(args: argparse.Namespace) -> ReviewOptions:
    return ReviewOptions(
        route=args.route,
        mock=args.mock,
        frame=args.frame,
        criteria=tuple(args.criterion),
        expected=args.expect,
        edge_expected=args.edge_expect,
        account=args.account,
        changed=args.changed,
        differences=tuple(args.difference),
    )


def cli(argv: Sequence[str]) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.verify_approval is not None:
        return verify_approval(args.verify_approval)
    try:
        options = parse_options(args)
    except ReviewError as error:
        parser.error(str(error))
    return main(args.also, options)


if __name__ == "__main__":
    raise SystemExit(cli(sys.argv[1:]))
