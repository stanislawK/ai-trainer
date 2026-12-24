"""Real History handoff against the numbered ticket app or the isolated CI stack."""

import asyncio
import os
import re
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from playwright.sync_api import Browser, Locator, Page, Playwright, Response, Route, expect
from sqlalchemy import delete

from ai_trainer.adapters.clock import UtcClock
from ai_trainer.adapters.db import build_engine, build_session_factory
from ai_trainer.adapters.onboarding_repository import SqlAlchemyOnboardingRepository
from ai_trainer.adapters.orm import ConversationOrm
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from scripts import codex_review_browser as review
from scripts import design_studio, dev_session, worktree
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
    borrowed = SimpleNamespace(close=lambda: None, browser_type=browser.browser_type)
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

    def open_generic(
        _: object, options: review.ReviewOptions, account: str, *, edge: bool = False
    ) -> Page:
        page = empty if edge else baseline
        review.verify_route(page, options, account, edge=edge)
        return page

    monkeypatch.setattr(review, "open_review_page", open_generic)

    def comparisons(*args: object) -> dict[Path, str]:
        files = {}
        for size in [(390, 844), (1440, 900)]:
            for theme in ("trainer-dark", "trainer-light"):
                path = tmp_path / f"compare-{size[0]}-{theme}.png"
                row = design_studio._capture_page(
                    browser,
                    f"{BASE_URL}/settings",
                    source="app",
                    size=size,
                    theme=theme,
                    selector=None,
                    path=path,
                    sign_in=review.authenticate,
                    status=200,
                )
                assert row["ready"]
                assert row["console"] == 0
                assert row["network"] == 0
                files[path] = review.image_digest(path)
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
    options = review.ReviewOptions(
        route="/settings",
        mock="Example",
        changed="The settings list",
        criteria=("view", "edge"),
        expected="Settings",
        edge_expected="Settings",
    )
    result = review.preview(["empty"], worktree.ReviewRequest(str(tmp_path), "test", 8010), options)
    assert result is not None
    assert result.sealed()
    assert result.return_link == f"{BASE_URL}/settings"
    assert result.compare_link == f"{review.STUDIO}/compare/775"
    assert result.directory.joinpath("criterion-view.png").is_file()
    assert result.directory.joinpath("criterion-edge.empty.png").is_file()
    assert "Approval blocked" in capsys.readouterr().out
    expect(baseline).to_have_url(f"{BASE_URL}/settings")
    with pytest.raises(RuntimeError, match="Cannot open first decision"):
        review.first_decision(
            baseline,
            review.ReviewOptions(route="/not-a-route", criteria=("view",), expected="Missing"),
        )


def test_archive_capture_allows_required_dependencies_and_renders_slider(
    browser: Browser, baseline: Page, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    loaded = []
    original_continue = Route.continue_
    reference = "/archive/fixture.html"
    dependencies = (
        "https://unpkg.com/react@18.3.1/umd/react.production.min.js",
        "https://cdn.jsdelivr.net/npm/@tailwindcss/browser@4.3.3",
    )

    def serve(route: Route, **kwargs: object) -> None:
        url = route.request.url
        if url.startswith(f"{review.STUDIO}{reference}"):
            theme = url.split("theme=")[-1]
            route.fulfill(
                content_type="text/html",
                body=(
                    f'<html data-theme="{theme}"><body style="margin:0">'
                    f'<script src="{dependencies[0]}"></script>'
                    f'<script src="{dependencies[1]}"></script></body></html>'
                ),
            )
        elif url in dependencies:
            loaded.append(url)
            body = (
                (
                    "document.body.innerHTML='<section class=frame "
                    'style="width:100vw;height:100vh">Archive</section>\''
                )
                if url == dependencies[1]
                else "window.React = {};"
            )
            route.fulfill(content_type="application/javascript", body=body)
        else:
            original_continue(route, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Route, "continue_", serve)
    monkeypatch.setattr(
        design_studio,
        "resolve_design",
        lambda *_: {"phone": ("archive", reference), "desktop": ("archive", reference)},
    )

    options = review.ReviewOptions(
        mock="Archive fixture", frame=".frame", changed="The session detail"
    )
    paths = review.capture_comparisons(
        browser, worktree.ReviewRequest(str(tmp_path), "test", 8010), options, baseline.url, "775"
    )
    assert loaded.count(dependencies[0]) == loaded.count(dependencies[1]) == 4
    assert len([p for p in paths if "-compare-" in p.name]) == 4
    compare = baseline.context.new_page()
    html = design_studio.render_compare_page(tmp_path, "775")
    assert html is not None
    compare.set_content(html)
    expect(compare.locator("#curtain-range")).to_be_attached()


def test_generic_route_selects_fresh_account_and_route_specific_edge(
    browser: Browser, baseline: Page, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dev_session, "DEV_FRESH_SUB", dev_session.DEV_SESSION_SUB + "-fresh")
    monkeypatch.setattr(dev_session, "DEV_FRESH_EMAIL", "fresh-" + dev_session.DEV_SESSION_EMAIL)
    monkeypatch.setattr(review, "managed_browser", lambda: nullcontext(browser))
    monkeypatch.setattr(review, "verify_app", lambda _: None)
    monkeypatch.setattr(review, "revision", lambda _: "revision")
    monkeypatch.setattr(review, "review_issue", lambda: "775")

    def read() -> str:
        pages = [page for context in browser.contexts for page in context.pages]
        decisions = [page for page in pages if page.url == f"{BASE_URL}/onboarding/sport"]
        assert len(decisions) == 2
        assert any(
            page.get_by_text("Pick a sport to start with").is_visible() for page in decisions
        )
        assert any(
            page.get_by_text("Please sign in", exact=True).is_visible() for page in decisions
        )
        return "cancel"

    monkeypatch.setattr("builtins.input", read)
    options = review.ReviewOptions(route="/onboarding/sport", criteria=("view", "edge"))
    assert (
        review.preview(["signed-out"], worktree.ReviewRequest(str(tmp_path), "test", None), options)
        is None
    )


@pytest.mark.parametrize("lost", ["closed", "expired"])
def test_approval_rejects_lost_live_first_decision(
    browser: Browser, baseline: Page, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lost: str
) -> None:
    monkeypatch.setattr(review, "managed_browser", lambda: nullcontext(browser))
    monkeypatch.setattr(review, "open_history", lambda _: baseline)
    monkeypatch.setattr(review, "verify_app", lambda _: None)
    monkeypatch.setattr(review, "revision", lambda _: "revision")
    monkeypatch.setattr(review, "review_issue", lambda: "775")
    actions = iter(["approve", "cancel"])
    observed = []

    def read() -> str:
        action = next(actions)
        observed.append(action)
        if action == "approve":
            if lost == "closed":
                baseline.close()
            else:
                baseline.context.clear_cookies()
        return action

    monkeypatch.setattr("builtins.input", read)
    assert review.preview(["empty"], worktree.ReviewRequest(str(tmp_path), "test", None)) is None
    assert observed == ["approve", "cancel"]


async def finish_onboarding() -> None:
    """What completing the last card stores for the fresh account."""
    engine = build_engine(str(review.ticket_settings().database_url))
    try:
        factory = build_session_factory(engine)
        user = await SqlAlchemyUsersRepository(factory).get_by_sub(dev_session.DEV_FRESH_SUB)
        assert user is not None
        await SqlAlchemyOnboardingRepository(factory).set_onboarded_at(user.id, UtcClock().now())
    finally:
        await engine.dispose()


def test_fresh_account_can_finish_onboarding_before_approval(
    browser: Browser, baseline: Page, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dev_session, "DEV_FRESH_SUB", dev_session.DEV_SESSION_SUB + "-finish")
    monkeypatch.setattr(dev_session, "DEV_FRESH_EMAIL", "finish-" + dev_session.DEV_SESSION_EMAIL)
    monkeypatch.setattr(review, "managed_browser", lambda: nullcontext(browser))
    monkeypatch.setattr(review, "verify_app", lambda _: None)
    monkeypatch.setattr(review, "revision", lambda _: "revision")
    monkeypatch.setattr(review, "review_issue", lambda: "775")
    actions = iter(["capture view", "ready", "expired", "refresh", "capture view", "ready", "done"])

    def read() -> str:
        action = next(actions)
        if action not in {"expired", "done"}:
            return action
        (page,) = [
            page
            for context in browser.contexts
            for page in context.pages
            if page.url == f"{BASE_URL}/onboarding/sport"
            and page.get_by_text("Pick a sport to start with").is_visible()
        ]
        if action == "expired":
            page.context.clear_cookies()
        else:
            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(asyncio.run, finish_onboarding()).result()
            page.reload()
            expect(page).to_have_url(f"{BASE_URL}/")
        return "approve"

    monkeypatch.setattr("builtins.input", read)
    options = review.ReviewOptions(route="/onboarding", criteria=("view",))
    approved = review.preview(
        ["signed-out"], worktree.ReviewRequest(str(tmp_path), "test", None), options
    )
    assert approved is not None
    assert next(actions, None) is None


def test_refresh_restores_a_workout_deleted_during_review(baseline: Page) -> None:
    baseline.get_by_role("button", name="Delete", exact=True).click()
    baseline.get_by_role("button", name="Delete session").click()
    expect(baseline).to_have_url(review.HISTORY)
    expect(baseline.get_by_role("link", name=re.compile(r"Thu\s*5\s*Nov"))).to_have_count(0)
    review.first_decision(baseline, review.DEFAULT_OPTIONS)
    detail = baseline.get_by_role("region", name="Saved session")
    expect(detail).to_contain_text("Bench press")


def test_signed_out_page_is_captured_with_its_own_status(
    browser: Browser, baseline: Page, tmp_path: Path
) -> None:
    row = design_studio._capture_page(
        browser,
        review.HISTORY,
        source="app",
        size=(390, 844),
        theme="trainer-dark",
        selector=None,
        path=tmp_path / "signed-out.png",
        status=401,
    )
    review.require_capture(row)


@pytest.mark.parametrize("route", ["/", "/sign-in"])
def test_signed_out_visitor_is_reviewed_on_the_sign_in_page(
    browser: Browser, baseline: Page, route: str
) -> None:
    options = review.ReviewOptions(route=route, criteria=("view",), account="signed-out")
    page = review.open_review_page(browser, options, "signed-out")
    expect(page).to_have_url(f"{BASE_URL}/sign-in")
    assert options.signed_out_status == 200


def test_signed_in_account_is_read_from_the_sidebar(baseline: Page) -> None:
    email = dev_session.DEV_SESSION_EMAIL
    baseline.route(
        "**/admin/users",
        lambda route: route.fulfill(
            content_type="text/html",
            body=f"<aside aria-label=Primary><span>{email}</span></aside>"
            f"<h1>People</h1><table><tr><td>{email}</td></tr></table>",
        ),
    )
    options = review.ReviewOptions(route="/admin/users", criteria=("view",), expected="People")
    assert review.route_state(baseline, options, "history")


# The newest seeded ride. Chat lists a conversation by its first message.
RIDE = "Long one: 94 km, 3 h 35, 980 m, Z2 and some Z3"
SEED = "seed:cycling"


@pytest.fixture
def seeded(baseline: Page, monkeypatch: pytest.MonkeyPatch, worker_id: str) -> review.ReviewOptions:
    """A review of Chat as this worker's own seed user, never the developer's `seed-athlete`."""
    if os.getenv("GITHUB_ACTIONS") == "true":
        # `baseline` accepted the disposable runner. Its checkout is no ticket worktree.
        monkeypatch.setattr(review, "local_checkout", lambda *_, **__: True)
    plan = review.seed_plan

    def own(account: str) -> tuple[object, object]:
        user, data = plan(account)
        sub = f"seed-e2e-codex-review-{worker_id}"
        return replace(user, sub=sub, email=f"{sub}@example.com"), data

    monkeypatch.setattr(review, "seed_plan", own)
    monkeypatch.setattr(review, "verify_app", lambda _: None)
    monkeypatch.setattr(review, "revision", lambda _: "revision")
    monkeypatch.setattr(review, "review_issue", lambda: "885")
    # Use the pending edge with it: signed out, `/` counts against the app's sign-in limit.
    return review.ReviewOptions(route="/", criteria=("view",), expected=RIDE, account=SEED)


def own_email() -> str:
    return review.seed_plan(SEED)[0].email


async def delete_seed_chats() -> None:
    engine = build_engine(str(review.ticket_settings().database_url))
    try:
        factory = build_session_factory(engine)
        user = await SqlAlchemyUsersRepository(factory).get_by_sub(review.seed_plan(SEED)[0].sub)
        assert user is not None
        async with factory() as session:
            await session.execute(delete(ConversationOrm).where(ConversationOrm.user_id == user.id))
            await session.commit()
    finally:
        await engine.dispose()


def test_seed_account_opens_with_its_rides(browser: Browser, seeded: review.ReviewOptions) -> None:
    page = review.open_review_page(browser, seeded, SEED)
    expect(page).to_have_url(f"{BASE_URL}/")
    sidebar = page.get_by_role("complementary", name="Primary")
    expect(sidebar.get_by_text(own_email(), exact=True)).to_be_visible()
    for title in (RIDE, "Easy spin 25 km in an hour, 110 m, all Z1"):
        expect(page.get_by_text(title, exact=True).first).to_be_visible()


def test_seed_account_check_rejects_another_account(
    browser: Browser, baseline: Page, seeded: review.ReviewOptions
) -> None:
    options = replace(seeded, route="/settings", expected="Appearance")
    page = review.open_review_page(browser, options, SEED)
    assert review.route_state(page, options, SEED)
    # The same page, signed in as the controller's own account.
    assert review.route_state(baseline, options, "history")
    with pytest.raises(AssertionError):
        review.route_state(baseline, options, SEED)


def test_refresh_restores_seed_data_and_session(
    browser: Browser, seeded: review.ReviewOptions, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(review, "managed_browser", lambda: nullcontext(browser))
    actions = iter(["lose", "capture view", "ready", "approve"])

    def read() -> str:
        action = next(actions)
        if action != "lose":
            return action
        (page,) = [
            page
            for context in browser.contexts
            for page in context.pages
            if page.url == f"{BASE_URL}/" and page.get_by_text(RIDE, exact=True).count()
        ]
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(asyncio.run, delete_seed_chats()).result()
        page.reload()
        expect(page.get_by_text(RIDE, exact=True)).to_have_count(0)
        page.context.clear_cookies()
        return "refresh"

    monkeypatch.setattr("builtins.input", read)
    request = worktree.ReviewRequest(str(tmp_path), "test", None)
    approved = review.preview(["pending"], request, seeded)
    assert approved is not None
    assert approved.directory.name == "2"


def test_renewed_seed_session_keeps_the_open_window(
    browser: Browser, seeded: review.ReviewOptions
) -> None:
    first = review.open_review_page(browser, seeded, SEED)
    second = browser.new_context().new_page()
    review.authenticate(second, SEED)
    assert review.route_state(second, seeded, SEED)
    assert review.route_state(first, seeded, SEED)


def test_seed_review_never_exposes_the_cookie(
    browser: Browser,
    seeded: review.ReviewOptions,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(review, "managed_browser", lambda: nullcontext(browser))
    actions = iter(["capture view", "ready", "refresh", "capture view", "ready", "approve"])
    sessions: set[str] = set()

    def read() -> str:
        for context in browser.contexts:
            sessions.update(
                cookie["value"] for cookie in context.cookies() if cookie["name"] == "session_id"
            )
        return next(actions)

    monkeypatch.setattr("builtins.input", read)
    request = worktree.ReviewRequest(str(tmp_path), "test", None)
    assert review.preview(["pending"], request, seeded) is not None
    out, err = capfd.readouterr()
    written = [path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()]
    assert out.count("Evidence ready") == 2
    assert len(sessions) >= 4  # each restore signs in again
    assert len(written) >= 4
    leaked = any(
        value in out + err or any(value.encode() in data for data in written) for value in sessions
    )
    assert not leaked
