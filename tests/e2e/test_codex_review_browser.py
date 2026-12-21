"""Real History handoff against the ticket worktree's running app."""

import re
from collections.abc import Iterator

import pytest
from playwright.sync_api import Browser, Page, expect

from scripts import codex_review_browser as review
from scripts import dev_session
from scripts import seed_acceptance_history as seed
from tests.e2e.conftest import BASE_URL


@pytest.fixture
def baseline(browser: Browser, monkeypatch: pytest.MonkeyPatch) -> Iterator[Page]:
    monkeypatch.setenv("PUBLIC_BASE_URL", BASE_URL)
    if not seed._local_ticket(seed.SeedSettings()):
        pytest.skip("Review fixtures require a numbered local ticket database")
    try:
        yield review.open_history(browser)
    finally:
        for context in browser.contexts:
            context.close()


def test_review_handoff_opens_refreshed_history_detail(baseline: Page) -> None:
    expect(baseline).to_have_url(re.compile(rf"^{BASE_URL}/history/[a-f0-9-]+$"))
    baseline.reload()
    expect(baseline.get_by_text(dev_session.DEV_SESSION_EMAIL, exact=True)).to_be_visible()
    detail = baseline.get_by_role("region", name="Saved session")
    for value in ("Thu 5 Nov", "Bench press", "3 \u00d7 8 · 60 kg"):
        expect(detail).to_contain_text(value)
    baseline.get_by_role("link", name="Close", exact=True).click()
    baseline.get_by_role("link", name=re.compile(r"Tue\s*3\s*Nov")).click()
    expect(detail).to_contain_text("Back squat")
    expect(detail).to_contain_text("80 kg")


def test_review_repairs_session_and_preserves_baseline_for_scenarios(
    browser: Browser, baseline: Page
) -> None:
    baseline.context.clear_cookies()
    response = baseline.reload()
    assert response is not None
    assert response.status == 401
    review.verify_history(baseline)
    detail = baseline.get_by_role("region", name="Saved session")
    expect(detail).to_contain_text("Bench press")
    empty = review.open_scenario(browser, "empty")
    pending = review.open_scenario(browser, "pending")
    signed_out = review.open_scenario(browser, "signed-out")
    assert len({page.context for page in (baseline, empty, pending, signed_out)}) == 4
    for page, text in (
        (empty, "No sessions yet"),
        (pending, "You're on the list"),
        (signed_out, "Please sign in"),
    ):
        page.reload()
        expect(page.get_by_text(text, exact=True)).to_be_visible()
        expect(page.get_by_text("Bench press")).to_have_count(0)
    baseline.reload()
    expect(detail).to_contain_text("Bench press")


def test_pending_scenario_rejects_unexpected_identity(
    baseline: Page, monkeypatch: pytest.MonkeyPatch
) -> None:
    # This identity already exists with a different address.
    review.authenticate(baseline, "pending")
    monkeypatch.setattr(review, "PENDING_EMAIL", "someone-else@example.com")
    with pytest.raises(ValueError, match="Unexpected review identity"):
        review.authenticate(baseline, "pending")
