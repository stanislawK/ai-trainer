"""`external_connections` on PostgreSQL (ADR-0040, #853): every method is scoped to one athlete,
and a row the key can't open reads as not connected."""

import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.external_connection_repository import (
    SqlAlchemyExternalConnectionRepository,
)
from ai_trainer.adapters.users_repository import SqlAlchemyUsersRepository
from ai_trainer.domain.external_connections import ExternalConnection, ExternalProvider
from ai_trainer.domain.users import NewUser, UserStatus

type Factory = Callable[[], AsyncSession]

INTERVALS = ExternalProvider.INTERVALS_ICU
WHEN = datetime(2026, 12, 23, 22, 30, tzinfo=UTC)
LATER = WHEN + timedelta(days=1)
CIPHER = Fernet(Fernet.generate_key())


async def _user(factory: Factory, sub: str) -> UUID:
    created = await SqlAlchemyUsersRepository(factory).create(
        NewUser(
            sub=sub, email=f"{sub}@example.com", name=None, locale="en", status=UserStatus.ACTIVE
        )
    )
    return created.id


def _connection(user_id: UUID, *, token: str = "fake-access") -> ExternalConnection:
    return ExternalConnection(
        user_id=user_id,
        provider=INTERVALS,
        external_athlete_id=f"i-{token}",
        access_token=SecretStr(token),
        refresh_token=SecretStr(f"{token}-refresh"),
        scopes=("ACTIVITY:READ",),
        expires_at=LATER,
        created_at=WHEN,
        updated_at=WHEN,
    )


@pytest.fixture
def repository(db_session_factory: Factory) -> SqlAlchemyExternalConnectionRepository:
    return SqlAlchemyExternalConnectionRepository(db_session_factory, cipher=CIPHER)


async def test_each_user_reads_replaces_and_deletes_only_their_own(
    db_session_factory: Factory, repository: SqlAlchemyExternalConnectionRepository
) -> None:
    ada, ben = await _user(db_session_factory, "ext-a"), await _user(db_session_factory, "ext-b")
    await repository.save(_connection(ada, token="ada"))
    assert await repository.get(ben, INTERVALS) is None

    await repository.save(_connection(ben, token="ben"))
    assert await repository.get(ada, INTERVALS) == _connection(ada, token="ada")

    await repository.delete(ben, INTERVALS)
    assert await repository.get(ben, INTERVALS) is None
    assert await repository.get(ada, INTERVALS) == _connection(ada, token="ada")


async def test_saving_again_replaces_all_but_the_first_connection_time(
    db_session_factory: Factory, repository: SqlAlchemyExternalConnectionRepository
) -> None:
    user = await _user(db_session_factory, "ext-c")
    await repository.save(_connection(user))
    second = _connection(user, token="second").model_copy(
        update={
            "refresh_token": None,
            "expires_at": None,
            "scopes": ("ACTIVITY:READ", "CALENDAR:WRITE"),
            "created_at": LATER,
            "updated_at": LATER,
        }
    )

    await repository.save(second)

    assert await repository.get(user, INTERVALS) == second.model_copy(update={"created_at": WHEN})


async def test_a_row_another_key_wrote_reads_as_not_connected(
    db_session_factory: Factory,
    repository: SqlAlchemyExternalConnectionRepository,
    caplog: pytest.LogCaptureFixture,
) -> None:
    user = await _user(db_session_factory, "ext-d")
    await repository.save(_connection(user))
    rekeyed = SqlAlchemyExternalConnectionRepository(
        db_session_factory, cipher=Fernet(Fernet.generate_key())
    )

    with caplog.at_level(logging.WARNING, logger="ai_trainer"):
        assert await rekeyed.get(user, INTERVALS) is None

    assert "intervals_icu connection can't be decrypted" in caplog.text
    assert "fake-access" not in caplog.text


async def test_without_a_key_only_disconnecting_works(
    db_session_factory: Factory, repository: SqlAlchemyExternalConnectionRepository
) -> None:
    user = await _user(db_session_factory, "ext-e")
    await repository.save(_connection(user))
    keyless = SqlAlchemyExternalConnectionRepository(db_session_factory, cipher=None)

    assert await keyless.get(user, INTERVALS) is None
    with pytest.raises(RuntimeError, match="EXTERNAL_TOKEN_ENCRYPTION_KEY is not set"):
        await keyless.save(_connection(user))

    await keyless.delete(user, INTERVALS)
    assert await repository.get(user, INTERVALS) is None
