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


def landing_url(origin: str, account: Account) -> str:
    """Where `--open` navigates once signed in. Pending accounts render the waiting screen
    in place via `ActiveUserGateMiddleware`."""
    base = origin.rstrip("/")
    if account.status is UserStatus.ACTIVE and not account.onboarded:
        return f"{base}/onboarding/sport"
    return f"{base}/history"


def open_signed_in_browser(cookie: Mapping[str, object], url: str) -> None:
    """Launch headed Chromium, inject `cookie` in memory without printing or logging it,
    navigate to `url`, and wait until the page is closed."""
    from playwright.sync_api import sync_playwright

    cookie_param = cast("SetCookieParam", dict(cookie))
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
