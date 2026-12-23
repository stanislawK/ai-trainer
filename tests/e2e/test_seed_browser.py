"""E2E specs for `make seed` browser sign-in and account landing pages (ADR-0013, #882)."""

import json
import subprocess
import sys

from playwright._impl._api_structures import SetCookieParam
from playwright.sync_api import BrowserContext, expect

from tests.e2e.conftest import BASE_URL, REPO_ROOT


def _seed_cookie(*args: str) -> SetCookieParam:
    result = subprocess.run(
        [sys.executable, "-m", "scripts.seed", *args, "--cookie", "-"],
        capture_output=True,
        text=True,
        check=True,
        cwd=REPO_ROOT,
    )
    cookie: SetCookieParam = json.loads(result.stdout)
    return cookie


def test_open_lands_signed_in_on_history_stats_and_chat(context: BrowserContext) -> None:
    context.add_cookies([_seed_cookie("gym", "--as", "e2e-gym", "--today", "2026-09-15")])
    page = context.new_page()
    try:
        page.goto(f"{BASE_URL}/history")
        expect(page.locator("body")).to_contain_text("Back squat")

        page.goto(f"{BASE_URL}/stats")
        expect(page).to_have_url(f"{BASE_URL}/stats")
        expect(page.locator("h1")).to_have_text("Statistics")
        expect(page.locator("body")).to_contain_text("Volume, sessions, and training load")

        page.goto(f"{BASE_URL}/")
        expect(page.locator("#chat-content")).to_be_visible()
        expect(page.locator("h1")).to_have_text("Chat")
    finally:
        page.close()


def test_fresh_lands_on_onboarding_and_pending_on_waiting_page(context: BrowserContext) -> None:
    context.add_cookies([_seed_cookie("fresh", "--as", "e2e-fresh")])
    fresh_page = context.new_page()
    try:
        fresh_page.goto(f"{BASE_URL}/history")
        expect(fresh_page).to_have_url(f"{BASE_URL}/onboarding/sport")
    finally:
        fresh_page.close()

    context.clear_cookies()
    context.add_cookies([_seed_cookie("pending", "--as", "e2e-pending")])
    pending_page = context.new_page()
    try:
        pending_page.goto(f"{BASE_URL}/history")
        expect(pending_page.locator("body")).to_contain_text("You're on the list")
    finally:
        pending_page.close()
