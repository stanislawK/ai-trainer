"""Open a seeded account in a headed Playwright Chromium browser (ADR-0013, #882)."""

from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, cast

from ai_trainer.domain.users import UserStatus
from scripts.seed.guard import SeedError
from scripts.seed.scenario import Account

if TYPE_CHECKING:
    from playwright._impl._api_structures import SetCookieParam


def ensure_served_checkout(served: str | None, here: Path) -> None:
    """Refuse `--open` unless the running `make start` app serves this exact checkout."""
    if served is None:
        raise SeedError("No running app container found. Run `make start` first. Nothing seeded.")
    if served == "unknown":
        raise SeedError(
            "Running app container cannot confirm which checkout it serves. Nothing seeded."
        )
    if Path(served).resolve() != here.resolve():
        raise SeedError(
            f"Running app serves a different checkout ({served}). "
            "Stop it and run `make start` here. Nothing seeded."
        )


def landing_url(origin: str, account: Account, *, in_chat: bool = False) -> str:
    """Where `--open` navigates once signed in. Pending accounts render the waiting screen
    in place via `ActiveUserGateMiddleware`."""
    base = origin.rstrip("/")
    if account.status is UserStatus.ACTIVE and not account.onboarded:
        return f"{base}/onboarding/sport"
    return f"{base}/" if in_chat else f"{base}/history"


def ensure_browser_installed() -> None:
    """Verify Playwright and its Chromium binary exist before any database delete or write."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise SeedError(
            "Playwright is not installed. Run `make e2e-install` first. Nothing seeded."
        ) from None
    try:
        with sync_playwright() as playwright:
            executable = Path(playwright.chromium.executable_path)
    except Exception as error:
        raise SeedError(
            f"Playwright Chromium could not be checked ({error}). "
            "Run `make e2e-install` first. Nothing seeded."
        ) from None
    if not executable.exists():
        raise SeedError(
            "Playwright Chromium is not installed. Run `make e2e-install` first. Nothing seeded."
        )


def open_signed_in_browser(cookie: Mapping[str, object], url: str) -> None:
    """Launch headed Chromium, inject `cookie` in memory without printing or logging it,
    navigate to `url`, and wait until the page is closed."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise SeedError(
            "Playwright is not installed. Run `make e2e-install` first. "
            "The user was already seeded."
        ) from None

    cookie_param = cast("SetCookieParam", dict(cookie))
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=False)
            try:
                context = browser.new_context()
                try:
                    context.add_cookies([cookie_param])
                    page = context.new_page()
                    page.goto(url)
                    page.wait_for_event("close", timeout=0)
                finally:
                    context.close()
            finally:
                browser.close()
    except Exception as error:
        raise SeedError(
            f"Could not open the browser ({error}). "
            "Run `make e2e-install` if Chromium is missing. The user was already seeded."
        ) from None
