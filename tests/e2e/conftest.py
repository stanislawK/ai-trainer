"""Fixtures shared by the pytest-playwright specs (ADR-0013): a signed-in page reached
through `scripts/dev_session.py`'s printed cookie, at the mobile viewport G11 requires by
default. These specs need the running compose stack — `make up` (or `make up-build`), then
`make e2e` — and are excluded from a bare `uv run pytest` (`testpaths` in `pyproject.toml`).
"""

import json
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from playwright._impl._api_structures import SetCookieParam
from playwright.sync_api import BrowserContext, Page

from tests.database import APP_DATABASE_URL

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DEV_SESSION_SCRIPT = REPO_ROOT / "scripts" / "dev_session.py"
BASE_URL = "http://localhost:8000"


@pytest.fixture(autouse=True)
def _app_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """The specs and their seeders use the database the running app serves, and its origin, not
    the `<db>_test` and `testserver` that `tests/conftest.py` sets (ADR-0013, #878). Per test, not
    at import, so a run that also collects integration tests leaves those on `<db>_test`."""
    if app_url := os.environ.get(APP_DATABASE_URL):
        monkeypatch.setenv("DATABASE_URL", app_url)
    monkeypatch.setenv("PUBLIC_BASE_URL", BASE_URL)


@pytest.fixture
def browser_context_args(browser_context_args: dict[str, Any]) -> dict[str, Any]:
    """Every spec runs at the 390x844 mobile viewport by default (PRD-0003 G11)."""
    return {**browser_context_args, "viewport": {"width": 390, "height": 844}}


def _seed_dev_session(*args: str) -> SetCookieParam:
    """Runs `scripts/dev_session.py` against the compose stack's Postgres and returns the
    cookie payload it prints, ready for `BrowserContext.add_cookies`."""
    return _run_seeder(str(DEV_SESSION_SCRIPT), *args)


def _run_seeder(*command: str) -> SetCookieParam:
    """Runs a seeder with this interpreter from the repo root and parses the cookie it
    prints on stdout. A failed one fails the spec with its stderr, never its stdout, which can
    hold the cookie."""
    result = subprocess.run(
        [sys.executable, *command],
        capture_output=True,
        text=True,
        check=False,
        cwd=REPO_ROOT,
    )
    if result.returncode != 0:
        pytest.fail(f"Seeding exited with {result.returncode}: {result.stderr}", pytrace=False)
    cookie: SetCookieParam = json.loads(result.stdout)
    return cookie


def seed_cookie(*args: str) -> SetCookieParam:
    """Runs `scripts.seed` with `args` and returns the seeded user's cookie. Pass `--as e2e-<name>`,
    so a spec never resets a developer's own seed user."""
    return _run_seeder("-m", "scripts.seed", *args, "--cookie", "-")


@pytest.fixture
def dev_session_cookie() -> SetCookieParam:
    return _seed_dev_session()


@pytest.fixture
def not_onboarded_cookie() -> SetCookieParam:
    """The fresh dev user, reset on every run to no sports, goals or `onboarded_at`, so a
    spec always starts at the sports step."""
    return _seed_dev_session("--not-onboarded")


@pytest.fixture
def signed_in_page(context: BrowserContext, dev_session_cookie: SetCookieParam) -> Iterator[Page]:
    """A page whose context already carries a valid `session_id` cookie, reached only
    through `dev_session.py` (ADR-0013) — never a real Google sign-in."""
    context.add_cookies([dev_session_cookie])
    page = context.new_page()
    yield page
    page.close()


@pytest.fixture
def gym_history_page(context: BrowserContext) -> Iterator[Page]:
    """A page signed in as the dedicated gym history user, freshly seeded with two gym
    sessions of one exercise, on 28 Oct and 4 Nov 2026 (#519)."""
    context.add_cookies(
        [seed_cookie("two-names", "--as", "e2e-gym-history", "--today", "2026-11-06")]
    )
    page = context.new_page()
    yield page
    page.close()


@pytest.fixture
def fitness_session_page(context: BrowserContext) -> Iterator[Page]:
    """A page signed in as the dedicated fitness session user, with an earlier rower session
    and a pending stretch, rower and circuit draft in today's chat (#634). Never with `--today`:
    `/` opens only a conversation active today."""
    context.add_cookies([seed_cookie("fitness-draft", "--as", "e2e-fitness-session")])
    page = context.new_page()
    yield page
    page.close()


@pytest.fixture
def stats_seeded_page(context: BrowserContext) -> Iterator[Page]:
    """A page signed in as the dedicated gym stats user, seeded with 2 sessions (`today` and
    `today - 20 days`) and 1 active goal (#746)."""
    context.add_cookies([seed_cookie("stats", "--as", "e2e-stats")])
    page = context.new_page()
    yield page
    page.close()


@pytest.fixture
def stats_cycling_page(context: BrowserContext) -> Iterator[Page]:
    """A page signed in as a dedicated athlete seeded with both gym (`stats`) and cycling
    (`cycling`) sessions for cross-sport Statistics switching (#943)."""
    context.add_cookies([seed_cookie("stats", "cycling", "--as", "e2e-stats-cycling")])
    page = context.new_page()
    yield page
    page.close()


@pytest.fixture
def stats_empty_page(context: BrowserContext) -> Iterator[Page]:
    """A page signed in as a dedicated athlete with zero sessions and zero goals (#746)."""
    context.add_cookies([seed_cookie("athlete", "--as", "e2e-stats-empty")])
    page = context.new_page()
    yield page
    page.close()


@pytest.fixture
def not_onboarded_page(
    context: BrowserContext, not_onboarded_cookie: SetCookieParam
) -> Iterator[Page]:
    """A page signed in as a brand-new account that still has to go through onboarding."""
    context.add_cookies([not_onboarded_cookie])
    page = context.new_page()
    yield page
    page.close()
