"""History acceptance fixtures on PostgreSQL, including their real signed-in routes."""

import runpy
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import UUID, uuid4, uuid5

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.orm import (
    GymExerciseEntryOrm,
    GymSetOrm,
    SessionOrm,
    TrainingSessionOrm,
    TrainingSessionSourceOrm,
    UserOrm,
)
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.domain.users import User, UserStatus
from scripts import dev_session
from scripts import seed_acceptance_history as seed
from scripts.seed import guard
from tests.integration.test_history_route import _client, _session, _user

type Factory = Callable[[], AsyncSession]
_LOGGED = datetime(2026, 11, 1, 17, tzinfo=UTC)


@pytest.fixture(autouse=True)
def isolated_accounts(monkeypatch: pytest.MonkeyPatch) -> None:
    # A running worktree may already have the actual dev account.
    monkeypatch.setattr(dev_session, "DEV_SESSION_SUB", f"dev-{uuid4()}")
    monkeypatch.setattr(seed, "EMPTY_SUB", f"empty-{uuid4()}")


@pytest.fixture
async def athlete(db_session_factory: Factory) -> User:
    async with db_session_factory() as db, db.begin():
        db.add(
            UserOrm(
                sub=dev_session.DEV_SESSION_SUB,
                email=dev_session.DEV_SESSION_EMAIL,
                status="active",
                onboarded_at=_LOGGED,
            )
        )
    user = await SqlAlchemyUsersRepository(db_session_factory).get_by_sub(
        dev_session.DEV_SESSION_SUB
    )
    assert user is not None
    return user


async def _sessions(factory: Factory, user_id: UUID) -> dict[date, UUID]:
    async with factory() as db:
        rows = await db.scalars(
            select(TrainingSessionOrm).where(TrainingSessionOrm.user_id == user_id)
        )
        return {row.occurred_on: row.id for row in rows}


async def test_empty_account_needs_no_history_seed(db_session_factory: Factory) -> None:
    """A review whose windows never show the History account still gets the empty one."""
    for _ in range(2):
        await seed.seed_empty(db_session_factory)
    empty = await SqlAlchemyUsersRepository(db_session_factory).get_by_sub(seed.EMPTY_SUB)
    assert empty is not None
    assert (empty.email, empty.status) == (seed.EMPTY_EMAIL, UserStatus.ACTIVE)
    assert empty.onboarded_at is not None


async def test_acceptance_history_populated_seed_account(
    db_session_factory: Factory, athlete: User
) -> None:
    await seed.seed_history(db_session_factory)
    client = _client(db_session_factory, athlete)
    page = client.get("/history")
    assert page.status_code == 200
    assert "Bench press" in page.text
    assert "Back squat" in page.text
    sessions = await _sessions(db_session_factory, athlete.id)
    assert set(sessions) == {date(2026, 11, 3), date(2026, 11, 5)}
    session_id = sessions[date(2026, 11, 5)]
    assert f"/history/{session_id}" in page.text
    detail = client.get(f"/history/{session_id}")
    assert detail.status_code == 200
    panel = detail.text.split('id="history-session"', 1)[1].split("</section>", 1)[0]
    assert 'aria-label="Saved session"' in panel
    assert "Thu 5 Nov" in panel
    assert "Bench press" in panel
    assert "3 \u00d7 8 · 60 kg" in panel


async def _ids(factory: Factory, user_id: UUID) -> tuple[set[UUID], ...]:
    async with factory() as db:
        return tuple(
            [
                set(await db.scalars(select(model.id).where(model.user_id == user_id)))
                for model in (
                    TrainingSessionOrm,
                    TrainingSessionSourceOrm,
                    GymExerciseEntryOrm,
                    GymSetOrm,
                )
            ]
        )


async def _unrelated(factory: Factory, user: User) -> UUID:
    return await _session(
        factory, user, _LOGGED.date(), _LOGGED, {"Pull-up": [(7, None, None)] * 2}
    )


async def test_acceptance_history_rerun_preserves_unrelated_sessions(
    db_session_factory: Factory, athlete: User
) -> None:
    other = await _user(db_session_factory)
    own = await _unrelated(db_session_factory, athlete)
    theirs = await _unrelated(db_session_factory, other)
    original = await _ids(db_session_factory, athlete.id)
    other_rows = await _ids(db_session_factory, other.id)

    await seed.seed_history(db_session_factory)
    first = await _ids(db_session_factory, athlete.id)
    await seed.seed_history(db_session_factory)

    assert await _ids(db_session_factory, athlete.id) == first
    assert [len(after - before) for after, before in zip(first, original, strict=True)] == [
        2,
        2,
        2,
        6,
    ]
    assert all(before <= after for before, after in zip(original, first, strict=True))
    assert await _ids(db_session_factory, other.id) == other_rows
    for user, session_id in ((athlete, own), (other, theirs)):
        page = _client(db_session_factory, user).get(f"/history/{session_id}")
        assert page.status_code == 200
        assert "Pull-up" in page.text
        assert "2 \u00d7 7" in page.text


async def test_acceptance_history_separate_empty_account(
    db_session_factory: Factory, athlete: User
) -> None:
    await seed.seed_history(db_session_factory)
    empty = await SqlAlchemyUsersRepository(db_session_factory).get_by_sub(seed.EMPTY_SUB)
    assert empty is not None
    assert empty.id != athlete.id
    assert empty.status == UserStatus.ACTIVE
    assert empty.onboarded_at is not None
    assert not any(await _ids(db_session_factory, empty.id))
    sessions, sources, entries, sets = await _ids(db_session_factory, athlete.id)
    assert [len(sessions), len(sources), len(entries), len(sets)] == [2, 2, 2, 6]
    async with db_session_factory() as db:
        linked = await db.scalars(
            select(GymSetOrm.id)
            .join(GymExerciseEntryOrm, GymSetOrm.entry_id == GymExerciseEntryOrm.id)
            .join(
                TrainingSessionSourceOrm,
                GymExerciseEntryOrm.source_id == TrainingSessionSourceOrm.id,
            )
            .where(
                GymSetOrm.user_id == athlete.id,
                GymExerciseEntryOrm.user_id == athlete.id,
                TrainingSessionSourceOrm.user_id == athlete.id,
                TrainingSessionSourceOrm.session_id == GymExerciseEntryOrm.session_id,
                GymExerciseEntryOrm.session_id.in_(sessions),
            )
        )
        assert set(linked) == sets
    client = _client(db_session_factory, empty)
    page = client.get("/history")
    assert page.status_code == 200
    assert "No sessions yet" in page.text
    assert "Bench press" not in page.text
    for session_id in sessions:
        assert client.get(f"/history/{session_id}").status_code == 404


@pytest.mark.parametrize("status", ["missing", "pending", "disabled", "unfinished"])
async def test_default_account_requires_active_dev_login(
    db_session_factory: Factory, status: str
) -> None:
    if status != "missing":
        async with db_session_factory() as db, db.begin():
            db.add(
                UserOrm(
                    sub=dev_session.DEV_SESSION_SUB,
                    email=dev_session.DEV_SESSION_EMAIL,
                    status="active" if status == "unfinished" else status,
                    onboarded_at=None if status == "unfinished" else _LOGGED,
                )
            )
    with pytest.raises(seed.SeedError, match="dev_session"):
        await seed.seed_history(db_session_factory)
    assert await SqlAlchemyUsersRepository(db_session_factory).get_by_sub(seed.EMPTY_SUB) is None


async def test_conflict_rolls_back_both_workouts_and_empty_user(
    db_session_factory: Factory, athlete: User
) -> None:
    collision = uuid5(athlete.id, "acceptance-history/2026-11-05")
    async with db_session_factory() as db, db.begin():
        db.add(
            TrainingSessionOrm(
                id=collision,
                user_id=athlete.id,
                sport_id="gym",
                occurred_on=_LOGGED.date(),
                timezone="UTC",
                payload={},
                payload_version=2,
                created_at=_LOGGED,
                updated_at=_LOGGED,
            )
        )
    with pytest.raises(seed.SeedError, match=r"conflict.*delete it in the app"):
        await seed.seed_history(db_session_factory)
    assert await _sessions(db_session_factory, athlete.id) == {_LOGGED.date(): collision}
    assert await SqlAlchemyUsersRepository(db_session_factory).get_by_sub(seed.EMPTY_SUB) is None


async def test_used_empty_account_is_not_reset(db_session_factory: Factory, athlete: User) -> None:
    await seed.seed_history(db_session_factory)
    empty = await SqlAlchemyUsersRepository(db_session_factory).get_by_sub(seed.EMPTY_SUB)
    assert empty is not None
    existing = await _unrelated(db_session_factory, empty)
    with pytest.raises(seed.SeedError, match="empty"):
        await seed.seed_history(db_session_factory)
    assert await _sessions(db_session_factory, empty.id) == {_LOGGED.date(): existing}


_DB = "postgresql+psycopg://tester:synthetic@localhost/ai_trainer_wt42"
_ROOT = "/project/ai-trainer"
_HERE = f"{_ROOT}/.worktrees/ai-trainer-42"
_BRANCH = "infra/42-history"
_LOCAL = "http://localhost:8000"


def _checkout(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    here: str = _HERE,
    branch: str = _BRANCH,
    *,
    configured_url: str = _DB,
) -> None:
    root = tmp_path / "ai-trainer"
    checkout = Path(here.replace(_ROOT, str(root)))
    checkout.mkdir(parents=True)
    (checkout / ".env").write_text(f"DATABASE_URL={configured_url}\n")

    def git(args: list[str]) -> str:
        return {
            "--show-toplevel": str(checkout),
            "--git-common-dir": str(root / ".git"),
            "HEAD": branch,
        }[args[-1]]

    monkeypatch.setattr(guard, "subprocess_run", git)
    monkeypatch.delenv("PGHOSTADDR", raising=False)
    monkeypatch.delenv("PGSERVICE", raising=False)
    monkeypatch.delenv("PGPORT", raising=False)
    monkeypatch.setenv("DATABASE_URL", configured_url)
    monkeypatch.setenv("PUBLIC_BASE_URL", _LOCAL)


@pytest.mark.parametrize(
    ("url", "here", "branch", "origin"),
    [
        pytest.param(_DB.removesuffix("_wt42"), _HERE, _BRANCH, _LOCAL, id="default"),
        pytest.param(_DB + "1", _HERE, _BRANCH, _LOCAL, id="wrong-ticket"),
        pytest.param(
            _DB.replace("localhost", "localhost:5433"), _HERE, _BRANCH, _LOCAL, id="wrong-port"
        ),
        pytest.param(
            _DB.replace("localhost", "remote.invalid"), _HERE, _BRANCH, _LOCAL, id="remote"
        ),
        pytest.param(_DB + "?host=remote.invalid", _HERE, _BRANCH, _LOCAL, id="host-override"),
        pytest.param(_DB + "?dbname=ai_trainer", _HERE, _BRANCH, _LOCAL, id="database-override"),
        pytest.param(_DB, _ROOT, _BRANCH, _LOCAL, id="main-checkout"),
        pytest.param(_DB, _HERE, "main", _LOCAL, id="main-branch"),
        pytest.param(_DB, _HERE, "infra/421-history", _LOCAL, id="wrong-branch"),
        pytest.param(_DB, _HERE, _BRANCH, "https://remote.invalid", id="remote-app"),
    ],
)
async def test_acceptance_history_rejects_non_worktree_database_before_engine(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    url: str,
    here: str,
    branch: str,
    origin: str,
) -> None:
    _checkout(monkeypatch, tmp_path, here, branch)
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv("PUBLIC_BASE_URL", origin)
    monkeypatch.setattr(seed, "build_engine", lambda _: pytest.fail("engine created"))
    assert await seed.main() == 1
    assert capsys.readouterr() == ("", "History seed requires a matching local ticket worktree.\n")


async def test_matching_non_compose_port_is_rejected(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _checkout(monkeypatch, tmp_path, configured_url=_DB.replace("localhost", "localhost:5433"))
    monkeypatch.setattr(seed, "build_engine", lambda _: pytest.fail("engine created"))
    assert await seed.main() == 1
    assert capsys.readouterr() == ("", "History seed requires a matching local ticket worktree.\n")


@pytest.mark.parametrize("key", ["PGHOSTADDR", "PGSERVICE", "PGPORT"])
@pytest.mark.parametrize("masked", [False, True], ids=["plain", "case-masked"])
async def test_database_environment_override_rejected(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    key: str,
    masked: bool,
) -> None:
    _checkout(monkeypatch, tmp_path)
    monkeypatch.setenv(key, "external")
    if masked:
        monkeypatch.setenv(key.lower(), "")
    monkeypatch.setattr(seed, "build_engine", lambda _: pytest.fail("engine created"))
    assert await seed.main() == 1
    assert capsys.readouterr() == ("", "History seed requires a matching local ticket worktree.\n")


async def test_acceptance_history_command_output_has_no_cookies(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    db_session_factory: Factory,
    athlete: User,
) -> None:
    _checkout(monkeypatch, tmp_path)
    monkeypatch.setattr(seed, "build_session_factory", lambda _: db_session_factory)
    assert await seed.main() == 0
    assert capsys.readouterr() == (
        "History ready at /history (2 gym sessions, 1 empty account).\n",
        "",
    )
    empty = await SqlAlchemyUsersRepository(db_session_factory).get_by_sub(seed.EMPTY_SUB)
    assert empty is not None
    assert len(await _sessions(db_session_factory, athlete.id)) == 2
    async with db_session_factory() as db:
        assert (
            await db.scalar(
                select(SessionOrm.id).where(SessionOrm.user_id.in_([athlete.id, empty.id]))
            )
            is None
        )


def test_invalid_configuration_exits_without_disclosing_input(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DATABASE_URL", "invalid-sensitive-input")
    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(seed.__file__, run_name="__main__")
    assert stopped.value.code == 1
    assert capsys.readouterr() == (
        "",
        "History seed failed. Check local configuration and database.\n",
    )
