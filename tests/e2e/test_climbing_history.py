"""E2E tests for climbing sessions in History (PRD 0015 B4, F3, tickets #977 and #978)."""

from collections.abc import Iterator

import pytest
from playwright.sync_api import BrowserContext, Page, expect

from tests.e2e.conftest import BASE_URL, seed_cookie


@pytest.fixture
def climbing_history_page(
    context: BrowserContext, request: pytest.FixtureRequest
) -> Iterator[Page]:
    slug = request.node.name.replace("[", "-").replace("]", "").replace("_", "-")
    context.add_cookies([seed_cookie("climbing", "--as", f"e2e-climb-{slug[:24]}")])
    page = context.new_page()
    yield page
    page.close()


def test_opens_climbing_session_from_history(climbing_history_page: Page) -> None:
    page = climbing_history_page
    page.goto(f"{BASE_URL}/history")
    card = page.locator("#history-content a[href^='/history/']").filter(has_text="Climbing").first
    expect(card).to_be_visible()
    card.click()
    session = page.get_by_role("region", name="Saved session")
    expect(session).to_be_visible()
    expect(session).to_contain_text("Climbing")
    expect(session.get_by_role("link", name="Edit")).to_be_visible()


def test_climbing_history_delete_asks_first_then_removes_session(
    climbing_history_page: Page,
) -> None:
    page = climbing_history_page
    page.goto(f"{BASE_URL}/history")
    cards = page.locator("#history-content a[href^='/history/']").filter(has_text="Climbing")
    before = cards.count()
    assert before >= 1
    cards.first.click()
    session = page.get_by_role("region", name="Saved session")
    expect(session).to_be_visible()
    session.get_by_role("button", name="Delete").click()
    dialog = page.get_by_role("alertdialog", name="Delete this session?")
    expect(dialog).to_be_visible()
    dialog.get_by_role("button", name="Delete session").click()
    expect(dialog).to_be_hidden()
    expect(
        page.locator("#history-content a[href^='/history/']").filter(has_text="Climbing")
    ).to_have_count(before - 1)
