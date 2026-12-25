"""Unit tests for seeded accounts, --as, --today, and browser helpers (ADR-0013, #882)."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from ai_trainer.domain.users import UserStatus
from scripts.seed import __main__ as cli
from scripts.seed.browser import ensure_served_checkout, landing_url, open_signed_in_browser
from scripts.seed.guard import SeedError
from scripts.seed.scenario import Account, combine, describe, discover, select

_ANCHOR = datetime(2026, 9, 15, 12, 0, tzinfo=UTC)


def test_fresh_and_pending_account_scenarios_exist() -> None:
    known = discover()
    fresh = known["fresh"].build(_ANCHOR).account
    pending = known["pending"].build(_ANCHOR).account

    assert fresh == Account(
        sub="seed-fresh",
        email="seed-fresh@example.com",
        status=UserStatus.ACTIVE,
        onboarded=False,
    )
    assert pending == Account(
        sub="seed-pending",
        email="seed-pending@example.com",
        status=UserStatus.PENDING,
        onboarded=False,
    )


@pytest.mark.parametrize("account_name", ["fresh", "pending"])
def test_fresh_and_pending_reject_training_scenarios(account_name: str) -> None:
    known = discover()
    chosen = select([account_name, "gym"], known)
    with pytest.raises(SeedError, match="cannot be combined with training"):
        combine(chosen, _ANCHOR)

    listed = describe(known)
    blocks = dict(block.split("\n", 1) for block in listed.strip().split("\n\n"))
    assert "Combines with: catalogue, knowledge" in blocks[f"{account_name} (account)"]
    assert account_name not in blocks["gym (training)"]


@pytest.mark.parametrize(
    "bad_name",
    ["", "Admin", "review_12", "review.12", "a@b", "-lead", "trail-", "two words"],
)
async def test_as_name_validation_rejects_invalid_slugs(
    bad_name: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(cli, "build_engine", lambda _: pytest.fail("engine created"))
    assert await cli.main(["gym", f"--as={bad_name}"]) == 1
    assert capsys.readouterr().err


@pytest.mark.parametrize("reserved", ["admin", "athlete", "fresh", "pending"])
async def test_as_name_validation_and_reserved_account_guards(
    reserved: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(cli, "build_engine", lambda _: pytest.fail("engine created"))
    assert await cli.main(["gym", "--as", reserved]) == 1
    assert "reserved" in capsys.readouterr().err.lower()


async def test_as_refuses_admin_account_scenario(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(cli, "build_engine", lambda _: pytest.fail("engine created"))
    assert await cli.main(["admin", "--as", "review-12"]) == 1
    assert "admin" in capsys.readouterr().err.lower()


async def test_today_fixes_anchor_independently_of_clock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen_anchors: list[datetime] = []
    real_combine = combine

    def capture(chosen: Any, anchor: datetime) -> Any:
        seen_anchors.append(anchor)
        return real_combine(chosen, anchor)

    monkeypatch.setattr(cli, "combine", capture)
    monkeypatch.setattr(cli, "local_checkout", lambda _: False)

    assert await cli.main(["gym", "--today", "2026-09-15"]) == 1
    assert seen_anchors == [datetime(2026, 9, 15, 12, 0, tzinfo=UTC)]

    # Different real clock still produces the exact same anchor.
    class LaterClock:
        def now(self) -> datetime:
            return datetime(2027, 3, 2, 23, 55, tzinfo=UTC) + timedelta(days=10)

    monkeypatch.setattr(cli, "UtcClock", LaterClock)
    assert await cli.main(["gym", "--today", "2026-09-15"]) == 1
    assert seen_anchors == [
        datetime(2026, 9, 15, 12, 0, tzinfo=UTC),
        datetime(2026, 9, 15, 12, 0, tzinfo=UTC),
    ]


async def test_invalid_today_is_rejected_before_engine(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(cli, "build_engine", lambda _: pytest.fail("engine created"))
    assert await cli.main(["gym", "--today", "not-a-date"]) == 1
    assert "YYYY-MM-DD" in capsys.readouterr().err


async def test_open_and_cookie_together_are_rejected(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(cli, "build_engine", lambda _: pytest.fail("engine created"))
    assert await cli.main(["gym", "--open", "--cookie", "-"]) == 1
    assert "both" in capsys.readouterr().err.lower()


def test_ensure_served_checkout_accepts_matching_and_rejects_mismatch(tmp_path: Path) -> None:
    other = tmp_path / "other"
    here = tmp_path / "here"
    other.mkdir()
    here.mkdir()

    ensure_served_checkout(str(here), here)

    with pytest.raises(SeedError, match="No running app"):
        ensure_served_checkout(None, here)
    with pytest.raises(SeedError, match="cannot confirm"):
        ensure_served_checkout("unknown", here)
    with pytest.raises(SeedError, match="different checkout"):
        ensure_served_checkout(str(other), here)


def test_landing_url_for_account_types() -> None:
    origin = "http://localhost:8000"
    athlete = Account(sub="seed-athlete", email="seed-athlete@example.com")
    fresh = Account(sub="seed-fresh", email="seed-fresh@example.com", onboarded=False)
    pending = Account(
        sub="seed-pending",
        email="seed-pending@example.com",
        status=UserStatus.PENDING,
        onboarded=False,
    )

    assert landing_url(origin, athlete) == "http://localhost:8000/history"
    assert landing_url(origin, fresh) == "http://localhost:8000/onboarding/sport"
    assert landing_url(origin, pending) == "http://localhost:8000/history"
    # What History doesn't list, a climbing session say, is in Chat.
    assert landing_url(origin, athlete, in_chat=True) == "http://localhost:8000/"
    assert landing_url(origin, fresh, in_chat=True) == "http://localhost:8000/onboarding/sport"


@pytest.mark.parametrize(
    ("names", "path"),
    [
        (["gym", "cycling"], "/history"),
        (["cycling"], "/history"),
        (["gym", "climbing"], "/"),
        (["cycling", "draft"], "/"),
        (["gym", "chats"], "/"),
    ],
    ids=["gym-cycling", "cycling", "climbing", "draft", "chats"],
)
def test_gym_and_cycling_land_on_history(names: list[str], path: str) -> None:
    account, data = combine(select(names, discover()), _ANCHOR)

    url = landing_url("http://localhost:8000", account, in_chat=cli.in_chat(data))

    assert url == f"http://localhost:8000{path}"


def test_open_signed_in_browser_sets_cookie_and_navigates(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    events: list[tuple[str, Any]] = []

    class FakePage:
        def goto(self, url: str) -> None:
            events.append(("goto", url))

        def wait_for_event(self, event: str, *, timeout: int = 0) -> None:
            events.append(("wait", (event, timeout)))

    class FakeContext:
        def add_cookies(self, cookies: list[dict[str, Any]]) -> None:
            events.append(("cookies", cookies))

        def new_page(self) -> FakePage:
            return FakePage()

        def close(self) -> None:
            events.append(("context_close", None))

    class FakeBrowser:
        def new_context(self) -> FakeContext:
            return FakeContext()

        def close(self) -> None:
            events.append(("browser_close", None))

    class FakeChromium:
        def launch(self, *, headless: bool) -> FakeBrowser:
            events.append(("launch", headless))
            return FakeBrowser()

    class FakePlaywrightCM:
        def __enter__(self) -> SimpleNamespace:
            return SimpleNamespace(chromium=FakeChromium())

        def __exit__(self, *args: object) -> None:
            events.append(("exit", None))

    import playwright.sync_api as sync_api

    monkeypatch.setattr(sync_api, "sync_playwright", FakePlaywrightCM)
    cookie = {"name": "session_id", "value": "secret-token", "domain": "localhost", "path": "/"}

    open_signed_in_browser(cookie, "http://localhost:8000/history")

    assert ("launch", False) in events
    assert ("cookies", [cookie]) in events
    assert ("goto", "http://localhost:8000/history") in events
    assert ("wait", ("close", 0)) in events
    assert ("context_close", None) in events
    assert ("browser_close", None) in events
    captured = capsys.readouterr()
    assert "secret-token" not in captured.out + captured.err


def test_ensure_browser_installed_checks_executable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts.seed.browser import ensure_browser_installed

    binary = tmp_path / "chrome"
    binary.write_text("")

    class FakePlaywrightCM:
        def __init__(self, path: Path) -> None:
            self._path = path

        def __enter__(self) -> SimpleNamespace:
            return SimpleNamespace(chromium=SimpleNamespace(executable_path=str(self._path)))

        def __exit__(self, *args: object) -> None:
            return None

    import playwright.sync_api as sync_api

    monkeypatch.setattr(sync_api, "sync_playwright", lambda: FakePlaywrightCM(binary))
    ensure_browser_installed()

    missing = tmp_path / "missing-chrome"
    monkeypatch.setattr(sync_api, "sync_playwright", lambda: FakePlaywrightCM(missing))
    with pytest.raises(SeedError, match=r"make e2e-install.*Nothing seeded"):
        ensure_browser_installed()


def test_open_signed_in_browser_wraps_launch_error_as_seed_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import playwright.sync_api as sync_api

    class FailingChromium:
        def launch(self, *, headless: bool) -> None:
            raise RuntimeError("Executable doesn't exist")

    class FakePlaywrightCM:
        def __enter__(self) -> SimpleNamespace:
            return SimpleNamespace(chromium=FailingChromium())

        def __exit__(self, *args: object) -> None:
            return None

    monkeypatch.setattr(sync_api, "sync_playwright", FakePlaywrightCM)
    with pytest.raises(SeedError, match=r"make e2e-install.*already seeded"):
        open_signed_in_browser({"name": "session_id", "value": "tok"}, "http://localhost:8000/")
