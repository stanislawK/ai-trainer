"""Integration tests for seeded accounts, --as, --today, and --open guards (#882)."""

from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.orm import SessionOrm, TrainingSessionOrm
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.domain.users import User, UserStatus
from scripts.seed import __main__ as cli
from scripts.seed.guard import SeedError
from tests.chat_support import FROZEN_NOW, FixedClock

type Factory = Callable[[], AsyncSession]


@pytest.fixture(autouse=True)
def command(monkeypatch: pytest.MonkeyPatch, db_session_factory: Factory) -> None:
    monkeypatch.setattr(cli, "local_checkout", lambda _: True)
    monkeypatch.setattr(cli, "build_session_factory", lambda _: db_session_factory)
    monkeypatch.setattr(cli, "UtcClock", FixedClock)


async def _user(factory: Factory, sub: str) -> User | None:
    return await SqlAlchemyUsersRepository(factory).get_by_sub(sub)


async def _session_dates(factory: Factory, user: User) -> list[date]:
    async with factory() as db:
        return list(
            await db.scalars(
                select(TrainingSessionOrm.occurred_on)
                .where(TrainingSessionOrm.user_id == user.id)
                .order_by(TrainingSessionOrm.occurred_on)
            )
        )


async def test_as_seeds_separate_user_and_refuses_admin_or_reserved(
    db_session_factory: Factory,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert await cli.main(["gym"]) == 0
    athlete = await _user(db_session_factory, "seed-athlete")
    assert athlete is not None

    assert await cli.main(["gym", "--as", "review-12"]) == 0
    reviewer = await _user(db_session_factory, "seed-review-12")
    assert reviewer is not None
    assert reviewer.email == "seed-review-12@example.com"
    assert reviewer.id != athlete.id
    assert await _user(db_session_factory, "seed-athlete") == athlete
    assert await _session_dates(db_session_factory, reviewer) == await _session_dates(
        db_session_factory, athlete
    )

    monkeypatch.setattr(cli, "build_engine", lambda _: pytest.fail("engine created"))
    capsys.readouterr()
    for bad_args in (
        ["gym", "--as", "admin"],
        ["gym", "--as", "athlete"],
        ["gym", "--as", "fresh"],
        ["gym", "--as", "pending"],
        ["admin", "--as", "review-99"],
    ):
        assert await cli.main(bad_args) == 1
        assert capsys.readouterr().err
    assert await _user(db_session_factory, "seed-review-99") is None
    assert await _user(db_session_factory, "seed-admin") is None


@pytest.mark.parametrize("account_name", ["fresh", "pending"])
async def test_fresh_gym_and_pending_gym_write_nothing(
    db_session_factory: Factory,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    account_name: str,
) -> None:
    monkeypatch.setattr(cli, "build_engine", lambda _: pytest.fail("engine created"))
    assert await cli.main([account_name, "gym"]) == 1
    assert "cannot be combined with training" in capsys.readouterr().err
    assert await _user(db_session_factory, f"seed-{account_name}") is None


async def test_fresh_and_pending_accounts_seed_without_onboarding(
    db_session_factory: Factory,
) -> None:
    assert await cli.main(["fresh"]) == 0
    fresh = await _user(db_session_factory, "seed-fresh")
    assert fresh is not None
    assert (fresh.status, fresh.onboarded_at) == (UserStatus.ACTIVE, None)

    assert await cli.main(["pending"]) == 0
    pending = await _user(db_session_factory, "seed-pending")
    assert pending is not None
    assert (pending.status, pending.onboarded_at) == (UserStatus.PENDING, None)


@pytest.mark.parametrize("served", [None, "unknown", "/tmp/other-checkout"])
async def test_open_without_running_app_or_other_checkout_writes_nothing(
    db_session_factory: Factory,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    served: str | None,
) -> None:
    monkeypatch.setattr(cli, "current_checkout", lambda _: Path("/tmp/this-checkout"))
    monkeypatch.setattr(cli, "_served_checkout", lambda _: served)
    monkeypatch.setattr(cli, "build_engine", lambda _: pytest.fail("engine created"))

    assert await cli.main(["gym", "--open"]) == 1
    assert capsys.readouterr().err
    assert await _user(db_session_factory, "seed-athlete") is None


async def test_open_with_matching_checkout_creates_session_and_opens_browser(
    db_session_factory: Factory,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    opened: list[tuple[dict[str, object], str]] = []

    def fake_open(cookie: dict[str, object], url: str) -> None:
        opened.append((dict(cookie), url))

    monkeypatch.setenv("PUBLIC_BASE_URL", "http://127.0.0.1:8000")
    monkeypatch.setattr(cli, "current_checkout", lambda _: tmp_path)
    monkeypatch.setattr(cli, "_served_checkout", lambda _: str(tmp_path))
    monkeypatch.setattr(cli, "ensure_browser_installed", lambda: None)
    monkeypatch.setattr(cli, "open_signed_in_browser", fake_open)

    assert await cli.main(["fresh", "--open"]) == 0
    user = await _user(db_session_factory, "seed-fresh")
    assert user is not None
    async with db_session_factory() as db:
        [session] = list(await db.scalars(select(SessionOrm).where(SessionOrm.user_id == user.id)))
    assert len(opened) == 1
    cookie, url = opened[0]
    assert cookie["value"] == str(session.id)
    assert cookie["domain"] == "127.0.0.1"
    assert url == "http://127.0.0.1:8000/onboarding/sport"
    assert str(session.id) not in "".join(capsys.readouterr())


async def test_same_today_gives_same_dates_on_different_days(
    db_session_factory: Factory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert await cli.main(["gym", "--today", "2026-09-15"]) == 0
    first = await _user(db_session_factory, "seed-athlete")
    assert first is not None
    first_dates = await _session_dates(db_session_factory, first)
    assert first.onboarded_at == FROZEN_NOW

    class LaterClock:
        def now(self) -> datetime:
            return datetime(2027, 1, 20, 9, 0, tzinfo=UTC)

    monkeypatch.setattr(cli, "UtcClock", LaterClock)
    assert await cli.main(["gym", "--today", "2026-09-15"]) == 0
    second = await _user(db_session_factory, "seed-athlete")
    assert second is not None
    assert await _session_dates(db_session_factory, second) == first_dates
    assert second.onboarded_at == datetime(2027, 1, 20, 9, 0, tzinfo=UTC)
    assert all(day < date(2026, 9, 15) for day in first_dates)
    assert second.onboarded_at - FROZEN_NOW > timedelta(days=30)


async def test_open_with_missing_browser_writes_nothing(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(cli, "current_checkout", lambda _: tmp_path)
    monkeypatch.setattr(cli, "_served_checkout", lambda _: str(tmp_path))

    def missing() -> None:
        raise SeedError(
            "Playwright Chromium is not installed. Run `make e2e-install` first. Nothing seeded."
        )

    monkeypatch.setattr(cli, "ensure_browser_installed", missing)
    monkeypatch.setattr(cli, "build_engine", lambda _: pytest.fail("engine created"))

    assert await cli.main(["gym", "--open"]) == 1
    output = capsys.readouterr()
    assert "make e2e-install" in output.err
    assert "Nothing seeded" in output.err


async def test_today_older_than_retention_warns(
    db_session_factory: Factory,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert await cli.main(["gym", "--today", "2020-01-01"]) == 0
    output = capsys.readouterr()
    assert "Warning: --today 2020-01-01 dates chats older than" in output.out
    assert "Only gym sessions and rides stay visible, in History." in output.out


async def test_today_that_leaves_rides_in_history_does_not_warn(
    db_session_factory: Factory,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # The oldest ride is past the 14 days, but History keeps showing it.
    today = (FROZEN_NOW - timedelta(days=8)).date().isoformat()
    assert await cli.main(["cycling", "--today", today]) == 0
    assert "Warning" not in capsys.readouterr().out


@pytest.mark.parametrize(
    ("name", "days_back"), [("chats", 8), ("draft-question", 13)], ids=["chats", "question"]
)
async def test_today_that_hides_a_seeded_chat_warns(
    db_session_factory: Factory,
    capsys: pytest.CaptureFixture[str],
    name: str,
    days_back: int,
) -> None:
    # The anchor is inside the 14 days, but what the scenario dates before it is not.
    today = (FROZEN_NOW - timedelta(days=days_back)).date().isoformat()
    assert await cli.main([name, "--today", today]) == 0
    output = capsys.readouterr()
    assert f"Warning: --today {today} dates chats older than" in output.out
