import logging
from collections.abc import Callable
from uuid import UUID

from cryptography.fernet import Fernet, InvalidToken
from pydantic import SecretStr
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from ai_trainer.adapters.orm import ExternalConnectionOrm
from ai_trainer.domain.external_connections import ExternalConnection, ExternalProvider

logger = logging.getLogger(__name__)


def _encrypt(cipher: Fernet, token: SecretStr) -> str:
    return cipher.encrypt(token.get_secret_value().encode()).decode()


def _decrypt(cipher: Fernet, ciphertext: str) -> SecretStr:
    return SecretStr(cipher.decrypt(ciphertext).decode())


class SqlAlchemyExternalConnectionRepository:
    """Implements `ExternalConnectionsPort` (ADR-0040): every query is scoped by `user_id`, and
    tokens are encrypted on write and decrypted on read. Without a cipher nothing can be saved or
    read, but an athlete can still disconnect."""

    def __init__(
        self, session_factory: Callable[[], AsyncSession], *, cipher: Fernet | None
    ) -> None:
        self._session_factory = session_factory
        self._cipher = cipher

    async def save(self, connection: ExternalConnection) -> None:
        if self._cipher is None:
            raise RuntimeError("EXTERNAL_TOKEN_ENCRYPTION_KEY is not set")
        refresh_token = connection.refresh_token
        replaced = {
            "external_athlete_id": connection.external_athlete_id,
            "access_token": _encrypt(self._cipher, connection.access_token),
            "refresh_token": (
                None if refresh_token is None else _encrypt(self._cipher, refresh_token)
            ),
            "scopes": list(connection.scopes),
            "expires_at": connection.expires_at,
            "updated_at": connection.updated_at,
        }
        statement = (
            insert(ExternalConnectionOrm)
            .values(
                user_id=connection.user_id,
                provider=connection.provider.value,
                created_at=connection.created_at,
                **replaced,
            )
            .on_conflict_do_update(
                index_elements=[ExternalConnectionOrm.user_id, ExternalConnectionOrm.provider],
                set_=replaced,
            )
        )
        async with self._session_factory() as session:
            await session.execute(statement)
            await session.commit()

    async def get(self, user_id: UUID, provider: ExternalProvider) -> ExternalConnection | None:
        async with self._session_factory() as session:
            row = await session.scalar(
                select(ExternalConnectionOrm).where(
                    ExternalConnectionOrm.user_id == user_id,
                    ExternalConnectionOrm.provider == provider.value,
                )
            )
        if row is None or self._cipher is None:
            return None
        try:
            access_token = _decrypt(self._cipher, row.access_token)
            refresh_token = (
                None if row.refresh_token is None else _decrypt(self._cipher, row.refresh_token)
            )
        except InvalidToken:
            # The key changed since: the athlete reconnects, which overwrites the row.
            logger.warning("%s connection can't be decrypted, read as absent", provider.value)
            return None
        return ExternalConnection(
            user_id=row.user_id,
            provider=provider,
            external_athlete_id=row.external_athlete_id,
            access_token=access_token,
            refresh_token=refresh_token,
            scopes=tuple(row.scopes),
            expires_at=row.expires_at,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )

    async def delete(self, user_id: UUID, provider: ExternalProvider) -> None:
        async with self._session_factory() as session:
            await session.execute(
                delete(ExternalConnectionOrm).where(
                    ExternalConnectionOrm.user_id == user_id,
                    ExternalConnectionOrm.provider == provider.value,
                )
            )
            await session.commit()
