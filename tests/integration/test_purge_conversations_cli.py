"""`ai-trainer purge-conversations` against the real Postgres (ADR-0021, ticket #148). The CLI
opens its own engine and commits, so this writes real rows and cleans up after itself."""

import io
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text

from ai_trainer import cli
from ai_trainer.adapters.admin_api_read_repository import SqlAlchemyAdminApiReadsRepository
from ai_trainer.adapters.admin_token_repository import SqlAlchemyAdminTokensRepository
from ai_trainer.adapters.clock import UtcClock
from ai_trainer.adapters.conversation_repository import SqlAlchemyConversationRepository
from ai_trainer.adapters.db import build_engine, build_session_factory
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.application.admin_tokens import AdminTokens
from ai_trainer.domain.admin_api_reads import AdminApiReadOutcome, NewAdminApiRead
from ai_trainer.domain.admin_tokens import TokenScope
from ai_trainer.domain.users import NewUser, UserStatus
from ai_trainer.settings import Settings
from tests.chat_support import FixedClock

_SUB = "purge-cli-user"
_LONG_AGO = datetime(2000, 1, 1, tzinfo=UTC)


@pytest.fixture
async def seeded() -> AsyncIterator[tuple[UUID, UUID]]:
    """A committed user with an ancient conversation and a fresh one; the user, and with it
    whatever the purge left, is removed afterwards. Yields (ancient id, live id)."""
    engine = build_engine(str(Settings().database_url))
    factory = build_session_factory(engine)
    user = await SqlAlchemyUsersRepository(factory).create(
        NewUser(
            sub=_SUB, email=f"{_SUB}@example.com", name=None, locale="en", status=UserStatus.ACTIVE
        )
    )
    # A retention long enough to keep the live row visible to the repository that creates both.
    repository = SqlAlchemyConversationRepository(factory, clock=FixedClock(), retention_days=36500)
    ancient = await repository.create(user.id, "ancient", _LONG_AGO)
    live = await repository.create(user.id, "live", datetime.now(UTC) + timedelta(minutes=1))
    yield ancient.id, live.id
    async with engine.begin() as connection:
        await connection.execute(text("DELETE FROM users WHERE sub = :sub"), {"sub": _SUB})
    await engine.dispose()


async def _ids() -> set[UUID]:
    engine = build_engine(str(Settings().database_url))
    async with engine.begin() as connection:
        rows = await connection.execute(
            text(
                "SELECT c.id FROM conversations c JOIN users u ON u.id = c.user_id "
                "WHERE u.sub = :sub"
            ),
            {"sub": _SUB},
        )
        found = {row[0] for row in rows}
    await engine.dispose()
    return found


async def test_main_deletes_the_expired_conversation_prints_a_count_and_a_second_run_prints_zero(
    seeded: tuple[UUID, UUID],
) -> None:
    ancient, live = seeded
    first, second = io.StringIO(), io.StringIO()

    await cli.run(["purge-conversations"], output=first)
    after_first = await _ids()
    await cli.run(["purge-conversations"], output=second)

    assert first.getvalue().startswith("purge: result=ok deleted=")
    assert int(first.getvalue().rsplit("=", 1)[1]) >= 1
    assert after_first == {live}
    assert second.getvalue() == "purge: result=ok deleted=0\n"
    assert ancient not in after_first


async def test_main_deletes_expired_admin_api_reads_and_keeps_fresh() -> None:
    """Exercises `cli.run(['purge-conversations'])` end-to-end against Postgres for
    `admin_api_reads` retention wiring (runs in `db_schema` xdist group)."""
    sub = f"purge-reads-cli-{uuid4().hex}"
    engine = build_engine(str(Settings().database_url))
    factory = build_session_factory(engine)
    now = datetime.now(UTC)
    expired_id = uuid4()
    fresh_id = uuid4()
    try:
        user = await SqlAlchemyUsersRepository(factory).create(
            NewUser(
                sub=sub,
                email=f"{sub}@example.com",
                name=None,
                locale="en",
                status=UserStatus.ACTIVE,
            )
        )
        issuer = AdminTokens(
            tokens=SqlAlchemyAdminTokensRepository(factory),
            clock=UtcClock(),
        )
        issued = await issuer.issue(user.id, days=7, scopes=[TokenScope.KNOWLEDGE])
        reads = SqlAlchemyAdminApiReadsRepository(factory)
        await reads.record(
            NewAdminApiRead(
                id=expired_id,
                token_id=issued.token.id,
                user_id=user.id,
                route="/api/admin/knowledge/sources",
                parameters={},
                row_count=1,
                outcome=AdminApiReadOutcome.OK,
                created_at=now - timedelta(days=91),
            )
        )
        await reads.record(
            NewAdminApiRead(
                id=fresh_id,
                token_id=issued.token.id,
                user_id=user.id,
                route="/api/admin/knowledge/sources",
                parameters={},
                row_count=2,
                outcome=AdminApiReadOutcome.OK,
                created_at=now - timedelta(days=1),
            )
        )

        output = io.StringIO()
        code = await cli.run(["purge-conversations"], output=output)

        assert code == 0
        assert output.getvalue().startswith("purge: result=ok deleted=")
        remaining = await reads.list_for_user(user.id)
        assert [row.id for row in remaining] == [fresh_id]
    finally:
        async with engine.begin() as connection:
            await connection.execute(text("DELETE FROM users WHERE sub = :sub"), {"sub": sub})
        await engine.dispose()
