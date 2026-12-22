"""Real History handoff against the numbered ticket app or the isolated CI stack."""

import os
import re
from collections.abc import Iterator
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest
from playwright.sync_api import Browser, Locator, Page, Playwright, Response, expect

from scripts import codex_review_browser as review
from scripts import dev_session, worktree
from scripts import seed_acceptance_history as seed
from tests.e2e.conftest import BASE_URL

# pytest-playwright starts its session-scoped driver before function fixtures.
# Scrub during collection, before *any* E2E test can start that shared driver.
review.quiet_transport()

CI_DATABASE_URL = "postgresql+psycopg://ai_trainer:ai_trainer@localhost:5432/ai_trainer"


def review_settings() -> seed.SeedSettings:
    """Only the disposable GitHub runner uses the default Compose database."""
    settings = seed.SeedSettings()
    if (
        os.getenv("GITHUB_ACTIONS") == "true"
        and os.getenv("CI") == "true"
        and settings.public_base_url == BASE_URL
        and str(settings.database_url) == CI_DATABASE_URL
        and settings.pghostaddr is None
        and settings.pgservice is None
        and settings.pgport is None
    ):
        return settings
    return review.ticket_settings()


@pytest.fixture
def browser(playwright: Playwright, monkeypatch: pytest.MonkeyPatch) -> Iterator[Browser]:
    # Reuse the sanitized plugin driver. A second synchronous Playwright loop
    # cannot run on its thread. The controller still creates and owns its browser.
    monkeypatch.setattr(review, "sync_playwright", lambda: nullcontext(playwright))
    with review.managed_browser(headless=True) as owned:
        yield owned


@pytest.fixture
def baseline(browser: Browser, monkeypatch: pytest.MonkeyPatch, worker_id: str) -> Page:
    monkeypatch.setenv("PUBLIC_BASE_URL", BASE_URL)
    if (
        os.getenv("CI") != "true"
        and os.getenv("GITHUB_ACTIONS") != "true"
        and str(seed.SeedSettings().database_url) == CI_DATABASE_URL
    ):
        pytest.skip("Preserve the local main database. Use a numbered ticket checkout.")
    settings = review_settings()
    monkeypatch.setattr(review, "ticket_settings", lambda: settings)
    # Reserve distinct subjects for these specs. Never populate the ordinary
    # dev account or change the manual reviewer's pending and empty identities.
    for module, prefix, scenario in (
        (dev_session, "DEV_SESSION", "history"),
        (seed, "EMPTY", "empty"),
        (review, "PENDING", "pending"),
    ):
        subject = f"e2e-codex-review-{scenario}-{worker_id}"
        monkeypatch.setattr(module, f"{prefix}_SUB", subject)
        monkeypatch.setattr(module, f"{prefix}_EMAIL", f"{subject}@example.com")
    return review.open_history(browser)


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


@pytest.mark.parametrize("when", ["detail", "click", "twice"])
def test_expiry_during_detail_retries_the_whole_handoff(
    baseline: Page, when: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    reload_page = baseline.reload
    original_click = Locator.click
    attempts = 0

    def reload() -> Response | None:
        nonlocal attempts
        if baseline.url.startswith(f"{BASE_URL}/history/"):
            attempts += 1
            if when == "twice" or (when == "detail" and attempts == 1):
                baseline.context.clear_cookies()
        return reload_page()

    def click(link: Locator) -> None:
        nonlocal attempts
        if when == "click" and not attempts:
            baseline.context.clear_cookies()
            attempts += 1
        original_click(link)

    monkeypatch.setattr(baseline, "reload", reload)
    monkeypatch.setattr(Locator, "click", click)
    if when == "twice":
        with pytest.raises(RuntimeError, match="expired"):
            review.verify_history(baseline)
    else:
        review.verify_history(baseline)
        expect(baseline.get_by_role("region", name="Saved session")).to_contain_text("Bench press")
    assert attempts == 2


def test_refresh_repairs_each_companion_without_signing_in_signed_out(
    browser: Browser, baseline: Page, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pages = {name: review.open_scenario(browser, name) for name in review.SCENARIOS}
    # Borrow the fixture browser. The preview must refresh these same windows.
    borrowed = SimpleNamespace(close=lambda: None)
    chromium = SimpleNamespace(launch=lambda **opts: borrowed)
    monkeypatch.setattr(
        review, "sync_playwright", lambda: nullcontext(SimpleNamespace(chromium=chromium))
    )
    monkeypatch.setattr(review, "open_history", lambda _: baseline)
    monkeypatch.setattr(review, "open_scenario", lambda _, name: pages[name])
    monkeypatch.setattr(review, "verify_app", lambda _: None)
    choices = iter(["refresh", "approve"])

    def read() -> str:
        action = next(choices)
        if action == "refresh":
            for page in pages.values():
                page.context.clear_cookies()
                page.goto("about:blank")
        return action

    monkeypatch.setattr("builtins.input", read)
    monkeypatch.setattr(review, "revision", lambda _: "revision")
    monkeypatch.setattr(review, "review_issue", lambda: "775")
    review.preview(list(pages), worktree.ReviewRequest(str(tmp_path), "test", None))
    for name, text in zip(
        review.SCENARIOS, ("No sessions yet", "You're on the list", "Please sign in"), strict=True
    ):
        expect(pages[name].get_by_text(text, exact=True)).to_be_visible()
    expect(baseline.get_by_role("region", name="Saved session")).to_contain_text("Bench press")


def test_ci_fixture_accepts_only_the_expected_local_stack(monkeypatch: pytest.MonkeyPatch) -> None:
    # Validate settings only. Never connect to the default DB from a worktree.
    monkeypatch.setenv("PUBLIC_BASE_URL", BASE_URL)
    monkeypatch.setenv("DATABASE_URL", CI_DATABASE_URL)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("CI", "true")
    assert review_settings().public_base_url == BASE_URL
    with pytest.raises(ValueError, match="matching local ticket"):
        review.ticket_settings()
    for key, value in (
        ("CI", "false"),
        ("GITHUB_ACTIONS", "false"),
        ("PGHOSTADDR", "192.0.2.1"),
        ("PGSERVICE", "elsewhere"),
        ("PGPORT", "5433"),
        ("DATABASE_URL", "postgresql+psycopg://elsewhere/ai_trainer"),
        ("PUBLIC_BASE_URL", "https://example.org"),
    ):
        with monkeypatch.context() as override:
            override.setenv(key, value)
            with pytest.raises(ValueError, match="matching local ticket"):
                review_settings()


def test_direct_browser_transport_never_logs_cookie(
    browser: Browser, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    # Exercise the installed Python transport. No session or database in this probe.
    sentinel = "synthetic-transport-sentinel"

    async def synthetic_cookie() -> dict[str, str]:
        return {"name": "synthetic", "value": sentinel, "domain": "localhost", "path": "/"}

    monkeypatch.setattr(review, "seed_baseline", synthetic_cookie)
    monkeypatch.setattr(review, "verify_history", lambda _: None)
    monkeypatch.setenv("DEBUGP", "1")
    page = review.open_history(browser)
    page.context.close()
    out, err = capfd.readouterr()
    leaked = sentinel in out or sentinel in err
    assert not leaked


def test_browser_accounts_are_worker_scoped(baseline: Page, worker_id: str) -> None:
    for subject in (dev_session.DEV_SESSION_SUB, seed.EMPTY_SUB, review.PENDING_SUB):
        assert subject.endswith(f"-{worker_id}")
    expect(baseline.get_by_text(dev_session.DEV_SESSION_EMAIL, exact=True)).to_be_visible()


def test_unmanaged_driver_rejected_before_seeding(
    playwright: Playwright, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def forbidden() -> None:
        pytest.fail("unmanaged driver reached session issuance")

    monkeypatch.setattr(review, "seed_baseline", forbidden)
    browser = playwright.chromium.launch(headless=True)
    try:
        with pytest.raises(RuntimeError, match="managed"):
            review.open_history(browser)
    finally:
        browser.close()


def test_transport_errors_do_not_surface_cookie_details(
    browser: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    page = browser.new_page()
    sentinel = "synthetic-exception-sentinel"

    async def synthetic_cookie() -> dict[str, str]:
        return {"value": sentinel}

    def reject(cookies: object) -> None:
        raise RuntimeError(str(cookies))

    monkeypatch.setattr(review, "seed_baseline", synthetic_cookie)
    monkeypatch.setattr(page.context, "add_cookies", reject)
    with pytest.raises(RuntimeError, match="Failed to install review session") as failure:
        review.authenticate(page)
    assert failure.value.__suppress_context__


def test_visible_review_prepares_populated_first_decision(
    browser: Browser,
    baseline: Page,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    empty = review.open_scenario(browser, "empty")
    borrowed = SimpleNamespace(close=lambda: None)
    chromium = SimpleNamespace(launch=lambda **opts: borrowed)
    monkeypatch.setattr(
        review, "sync_playwright", lambda: nullcontext(SimpleNamespace(chromium=chromium))
    )
    monkeypatch.setattr(review, "open_history", lambda _: baseline)
    monkeypatch.setattr(review, "open_scenario", lambda *_: empty)
    monkeypatch.setattr(review, "verify_app", lambda _: None)
    monkeypatch.setattr(review, "revision", lambda _: "revision")
    monkeypatch.setattr(review, "review_issue", lambda: "775")
    monkeypatch.setattr("builtins.input", lambda: "cancel")
    review.preview(["empty"], worktree.ReviewRequest(str(tmp_path), "test", None))
    expect(baseline.get_by_role("region", name="Saved session")).to_contain_text("Bench press")
    expect(empty.get_by_text("No sessions yet", exact=True)).to_be_visible()
    assert list(tmp_path.rglob("first-decision.png"))
    assert list(tmp_path.rglob("edge-empty.png"))
    assert "Evidence ready" in capsys.readouterr().out


def test_review_refresh_invalidates_revision_evidence(
    browser: Browser,
    baseline: Page,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    empty = review.open_scenario(browser, "empty")
    borrowed = SimpleNamespace(close=lambda: None)
    chromium = SimpleNamespace(launch=lambda **opts: borrowed)
    monkeypatch.setattr(
        review, "sync_playwright", lambda: nullcontext(SimpleNamespace(chromium=chromium))
    )
    monkeypatch.setattr(review, "open_history", lambda _: baseline)
    monkeypatch.setattr(review, "open_scenario", lambda *_: empty)
    monkeypatch.setattr(review, "verify_app", lambda _: None)
    monkeypatch.setattr(review, "review_issue", lambda: "775")
    revision = ["old"]
    monkeypatch.setattr(review, "revision", lambda _: revision[0], raising=False)
    actions = iter(["approve", "refresh", "cancel"])
    seen = []

    def read() -> str:
        action = next(actions)
        seen.append(action)
        if len(seen) == 1:
            revision[0] = "new"
            baseline.context.clear_cookies()
        return action

    monkeypatch.setattr("builtins.input", read)
    assert review.preview(["empty"], worktree.ReviewRequest(str(tmp_path), "test", None)) is None
    assert seen == ["approve", "refresh", "cancel"]
    assert "Evidence ready" in capsys.readouterr().out
    expect(baseline.get_by_role("region", name="Saved session")).to_contain_text("Bench press")
    assert not list(tmp_path.rglob("approval.json"))


def test_generic_mock_review_captures_each_criterion_and_reopens_live_decision(
    browser: Browser,
    baseline: Page,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    empty = review.open_scenario(browser, "empty")
    borrowed = SimpleNamespace(close=lambda: None)
    chromium = SimpleNamespace(launch=lambda **opts: borrowed)
    monkeypatch.setattr(
        review, "sync_playwright", lambda: nullcontext(SimpleNamespace(chromium=chromium))
    )
    monkeypatch.setattr(review, "open_history", lambda _: baseline)
    monkeypatch.setattr(review, "open_scenario", lambda *_: empty)
    monkeypatch.setattr(review, "verify_app", lambda _: None)
    monkeypatch.setattr(review, "revision", lambda _: "revision")
    monkeypatch.setattr(review, "review_issue", lambda: "775")
    baseline.context.route(
        f"{review.STUDIO}/compare/775",
        lambda route: route.fulfill(
            body='<input id="curtain-range" type="range">', content_type="text/html"
        ),
    )

    def comparisons(*args: object) -> list[Path]:
        files = []
        for size in [(390, 844), (1440, 900)]:
            for theme in ("trainer-dark", "trainer-light"):
                path = tmp_path / f"compare-{size[0]}-{theme}.png"
                row = review.capture_app(
                    browser, f"{BASE_URL}/settings", size=size, theme=theme, path=path
                )
                assert row["ready"]
                assert row["console"] == 0
                assert row["network"] == 0
                files.append(path)
        return files

    monkeypatch.setattr(review, "capture_comparisons", comparisons)
    choices = iter(
        [
            "approve",
            "ready",
            "capture unknown",
            "capture edge missing",
            "capture view",
            "capture edge empty",
            "ready",
            "approve",
        ]
    )
    monkeypatch.setattr("builtins.input", lambda: next(choices))
    options = review.ReviewOptions(route="/settings", mock="Example", criteria=("view", "edge"))
    result = review.preview(["empty"], worktree.ReviewRequest(str(tmp_path), "test", 8010), options)
    assert result is not None
    assert result.sealed()
    assert result.return_link == f"{BASE_URL}/settings"
    assert result.compare_link == f"{review.STUDIO}/compare/775"
    assert result.directory.joinpath("criterion-view.png").is_file()
    assert result.directory.joinpath("criterion-edge.png").is_file()
    assert "Approval blocked" in capsys.readouterr().out
    expect(baseline).to_have_url(f"{BASE_URL}/settings")
    with pytest.raises(RuntimeError, match="Cannot open first decision"):
        review.first_decision(
            baseline, review.ReviewOptions(route="/not-a-route", criteria=("view",))
        )
