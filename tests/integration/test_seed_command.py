"""`make seed` on PostgreSQL (ADR-0013, #881): the seed user rebuilt through the app's own
repositories, read back on the signed-in History page. In an `xdist_group` of its own: every test
creates the same seed users, so two workers would wait on each other's transactions."""

import json
import re
import runpy
import stat
from collections.abc import Callable
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.onboarding_repository import SqlAlchemyOnboardingRepository
from ai_trainer.adapters.orm import (
    ChatMessageOrm,
    GymExerciseEntryOrm,
    GymSetOrm,
    SessionOrm,
    TrainingSessionOrm,
    UserOrm,
)
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.domain.users import NewUser, User, UserStatus
from ai_trainer.web.auth import SESSION_COOKIE_NAME
from scripts import dev_session
from scripts.seed import __main__ as cli
from scripts.seed.guard import SeedError
from scripts.seed.scenario import Account, SeedData
from scripts.seed.writer import write
from tests.chat_support import FROZEN_NOW, FixedClock
from tests.integration.test_history_route import _client, _session, _user

type Factory = Callable[[], AsyncSession]


@pytest.fixture(autouse=True)
def command(monkeypatch: pytest.MonkeyPatch, db_session_factory: Factory) -> None:
    """`main` past its guard, inside the test's transaction and on a fixed clock."""
    monkeypatch.setattr(cli, "local_checkout", lambda _: True)
    monkeypatch.setattr(cli, "build_session_factory", lambda _: db_session_factory)
    monkeypatch.setattr(cli, "UtcClock", FixedClock)


async def _seeded(factory: Factory, sub: str = "seed-athlete") -> User:
    user = await SqlAlchemyUsersRepository(factory).get_by_sub(sub)
    assert user is not None
    return user


async def _sets(
    factory: Factory, user_id: UUID
) -> list[tuple[date, str, int, int | None, Decimal | None]]:
    async with factory() as db:
        rows = await db.execute(
            select(
                TrainingSessionOrm.occurred_on,
                GymExerciseEntryOrm.name_as_typed,
                GymSetOrm.set_no,
                GymSetOrm.reps,
                GymSetOrm.load_kg,
            )
            .join(GymExerciseEntryOrm, GymExerciseEntryOrm.session_id == TrainingSessionOrm.id)
            .join(GymSetOrm, GymSetOrm.entry_id == GymExerciseEntryOrm.id)
            .where(TrainingSessionOrm.user_id == user_id)
            .order_by(
                TrainingSessionOrm.occurred_on, GymExerciseEntryOrm.position, GymSetOrm.set_no
            )
        )
        return [row._tuple() for row in rows]


def _history(factory: Factory, user: User) -> str:
    page = _client(factory, user).get("/history")
    assert page.status_code == 200
    return re.sub(r"[0-9a-f]{8}-[0-9a-f-]{27}", "<id>", page.text)


async def test_seeding_gym_twice_shows_the_same_history_and_touches_no_other_user(
    db_session_factory: Factory, capsys: pytest.CaptureFixture[str]
) -> None:
    other = await _user(db_session_factory)
    # The dev-session user as `scripts/dev_session.py` makes it, but for the sub: another
    # worker's test may be creating the real one.
    dev = await SqlAlchemyUsersRepository(db_session_factory).create(
        NewUser(
            sub=f"{dev_session.DEV_SESSION_SUB}-{uuid4()}",
            email=dev_session.DEV_SESSION_EMAIL,
            name=None,
            locale="en",
            status=UserStatus.ACTIVE,
        )
    )
    for user in (other, dev):
        await _session(
            db_session_factory, user, date(2026, 9, 1), datetime(2026, 9, 1, 17, tzinfo=UTC),
            {"Pull-up": [(7, None, None)] * 2},
        )  # fmt: skip
    before = [await _sets(db_session_factory, user.id) for user in (other, dev)]

    assert await cli.main(["gym"]) == 0
    first = await _seeded(db_session_factory)
    first_output = capsys.readouterr()
    sets, page = (
        await _sets(db_session_factory, first.id),
        _history(db_session_factory, first),
    )
    assert await cli.main(["gym"]) == 0
    second = await _seeded(db_session_factory)

    assert capsys.readouterr() == first_output
    assert "seed-athlete@example.com: 8 sessions, 1 sport, 1 goal" in first_output.out
    assert "/history" in first_output.out
    assert second.id != first.id
    assert await _sets(db_session_factory, first.id) == []
    assert len({day for day, *_ in sets}) == 8
    assert "Back squat" in page
    assert await _sets(db_session_factory, second.id) == sets
    assert _history(db_session_factory, second) == page
    assert [await _sets(db_session_factory, user.id) for user in (other, dev)] == before


async def test_seeded_sessions_are_grouped_by_exercise_and_answered_after_each_log(
    db_session_factory: Factory,
) -> None:
    """History and stats group by `exercise_id`; a reply at the log's instant would let the chat
    read the log as unanswered."""
    assert await cli.main(["gym"]) == 0
    user = await _seeded(db_session_factory)
    async with db_session_factory() as db:
        entries = (
            await db.execute(
                select(GymExerciseEntryOrm.name_as_typed, GymExerciseEntryOrm.exercise_id).where(
                    GymExerciseEntryOrm.user_id == user.id
                )
            )
        ).all()
        times: dict[UUID, list[datetime]] = {}
        for message in await db.scalars(
            select(ChatMessageOrm)
            .where(ChatMessageOrm.user_id == user.id)
            .order_by(ChatMessageOrm.created_at)
        ):
            times.setdefault(message.conversation_id, []).append(message.created_at)
    assert None not in {exercise_id for _, exercise_id in entries}
    assert len(set(entries)) == len({name for name, _ in entries})
    assert len(times) == 8
    assert {(reply - log).total_seconds() for log, reply in times.values()} == {1}
    onboarding = SqlAlchemyOnboardingRepository(db_session_factory)
    assert list(await onboarding.list_sports(user.id)) == ["gym"]
    assert len(await onboarding.list_goals(user.id)) == 1
    assert await onboarding.get_profile(user.id) is not None
    assert (user.timezone, user.onboarded_at) == ("Europe/Warsaw", FROZEN_NOW)


async def test_admin_gym_seeds_the_admin_and_prints_the_admin_emails_hint(
    db_session_factory: Factory, capsys: pytest.CaptureFixture[str]
) -> None:
    assert await cli.main(["admin", "gym"]) == 0
    admin = await _seeded(db_session_factory, "seed-admin")
    assert (admin.email, admin.status) == ("seed-admin@example.com", UserStatus.ACTIVE)
    assert await _sets(db_session_factory, admin.id)
    assert "Add seed-admin@example.com to ADMIN_EMAILS in .env" in capsys.readouterr().out
    assert await SqlAlchemyUsersRepository(db_session_factory).get_by_sub("seed-athlete") is None


@pytest.mark.parametrize("names", [["nope"], ["gym", "nope"], ["athlete", "admin"]])
async def test_unknown_or_conflicting_names_write_nothing(
    db_session_factory: Factory,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    names: list[str],
) -> None:
    assert await cli.main([]) == 0
    seeded = await _seeded(db_session_factory)
    capsys.readouterr()
    monkeypatch.setattr(cli, "build_engine", lambda _: pytest.fail("engine created"))

    assert await cli.main(names) == 1

    output = capsys.readouterr()
    assert output.out == ""
    assert names[-1] in output.err
    assert await _seeded(db_session_factory) == seeded
    assert await SqlAlchemyUsersRepository(db_session_factory).get_by_sub("seed-admin") is None


async def _login_sessions(factory: Factory) -> list[UUID]:
    user = await _seeded(factory)
    async with factory() as db:
        return list(await db.scalars(select(SessionOrm.id).where(SessionOrm.user_id == user.id)))


async def test_only_the_cookie_option_outputs_the_cookie(
    db_session_factory: Factory, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    assert await cli.main([]) == 0
    assert await _login_sessions(db_session_factory) == []
    assert SESSION_COOKIE_NAME not in "".join(capsys.readouterr())

    wide = tmp_path / "wide.json"
    wide.write_text("an older and much longer file " * 40)
    wide.chmod(0o644)
    for path in (tmp_path / "new.json", wide):
        assert await cli.main(["--cookie", str(path)]) == 0
        [session_id] = await _login_sessions(db_session_factory)
        cookie = json.loads(path.read_text())
        assert (cookie["name"], cookie["value"]) == (SESSION_COOKIE_NAME, str(session_id))
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert str(session_id) not in "".join(capsys.readouterr())

    assert await cli.main(["--cookie", "-"]) == 0
    [session_id] = await _login_sessions(db_session_factory)
    output = capsys.readouterr()
    assert json.loads(output.out)["value"] == str(session_id)
    assert "seed-athlete@example.com" in output.err
    assert str(session_id) not in output.err


async def test_the_cookie_path_is_checked_before_anything_is_written(
    db_session_factory: Factory, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    assert await cli.main(["--cookie", str(tmp_path)]) == 1  # a folder, not a file
    assert f"Can't write the cookie to {tmp_path}" in capsys.readouterr().err
    assert await SqlAlchemyUsersRepository(db_session_factory).get_by_sub("seed-athlete") is None

    nested = tmp_path / ".acceptance" / "cookie.json"
    assert await cli.main(["--cookie", str(nested)]) == 0
    assert json.loads(nested.read_text())["name"] == SESSION_COOKIE_NAME


@pytest.mark.parametrize("argv", [["--list"], ["gym"]])
async def test_a_broken_scenario_shows_its_own_error(
    monkeypatch: pytest.MonkeyPatch, argv: list[str]
) -> None:
    """It holds no credentials, and "check the database" would send its author the wrong way."""

    def broken() -> None:
        raise ImportError("no SCENARIOS in cycling")

    monkeypatch.setattr(cli, "discover", broken)
    with pytest.raises(ImportError, match="cycling"):
        await cli.main(argv)


@pytest.mark.parametrize(
    ("sub", "email"),
    [("seed-athlete", "someone@real.example"), ("someone", "seed-athlete@example.com")],
    ids=["no-example-email", "no-seed-sub"],
)
async def test_a_user_without_both_markers_is_never_deleted(
    db_session_factory: Factory, sub: str, email: str
) -> None:
    async with db_session_factory() as db, db.begin():
        db.add(UserOrm(sub=sub, email=email, status="active"))
    existing = await _seeded(db_session_factory, sub)
    with pytest.raises(SeedError, match="not a seed user"):
        await write(
            db_session_factory,
            FixedClock(),
            Account(sub=sub, email="seed-athlete@example.com"),
            SeedData(),
            retention_days=14,
        )
    assert await _seeded(db_session_factory, sub) == existing


async def test_an_account_can_be_pending_and_not_onboarded(db_session_factory: Factory) -> None:
    user = await write(
        db_session_factory,
        FixedClock(),
        Account("seed-x", "seed-x@example.com", status=UserStatus.PENDING, onboarded=False),
        SeedData(),
        retention_days=14,
    )
    assert (user.status, user.onboarded_at) == (UserStatus.PENDING, None)


async def test_a_refused_database_is_never_opened(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "local_checkout", lambda _: False)
    monkeypatch.setattr(cli, "build_engine", lambda _: pytest.fail("engine created"))
    assert await cli.main(["gym"]) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert "this checkout's own local development database" in output.err


def test_a_failure_shows_no_connection_details(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DATABASE_URL", "invalid-sensitive-input")
    monkeypatch.setattr("sys.argv", ["seed", "gym"])
    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(cli.__file__, run_name="__main__")
    assert stopped.value.code == 1
    assert capsys.readouterr() == ("", "Seeding failed. Check the local database and .env.\n")
