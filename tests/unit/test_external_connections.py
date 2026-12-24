"""Connecting and disconnecting an outside account (ADR-0040, #853), with a fake port and clock."""

from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from pydantic import SecretStr

from ai_trainer.application.external_connections import (
    connect_external_account,
    disconnect_external_account,
)
from ai_trainer.application.ports.cycling_platform import (
    CompletedRides,
    PlatformReconnectError,
    PlatformUnavailableError,
)
from ai_trainer.domain.external_connections import (
    ExternalConnection,
    ExternalGrant,
    ExternalProvider,
)

NOW = datetime(2026, 12, 23, 22, 30, tzinfo=UTC)
INTERVALS = ExternalProvider.INTERVALS_ICU


class FakeClock:
    def now(self) -> datetime:
        return NOW


class FakeConnections:
    def __init__(self) -> None:
        self.rows: dict[tuple[UUID, ExternalProvider], ExternalConnection] = {}

    async def save(self, connection: ExternalConnection) -> None:
        self.rows[connection.user_id, connection.provider] = connection

    async def get(self, user_id: UUID, provider: ExternalProvider) -> ExternalConnection | None:
        return self.rows.get((user_id, provider))

    async def delete(self, user_id: UUID, provider: ExternalProvider) -> None:
        self.rows.pop((user_id, provider), None)


class FakePlatform:
    """Records what it revokes, and refuses when given an error."""

    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.revoked: list[str] = []

    async def completed_rides(self, token: SecretStr, oldest: date) -> CompletedRides:
        raise AssertionError("a disconnect reads no rides")

    async def revoke(self, token: SecretStr) -> None:
        self.revoked.append(token.get_secret_value())
        if self.error is not None:
            raise self.error


def _grant(expires_in: timedelta | None = None) -> ExternalGrant:
    return ExternalGrant(
        provider=INTERVALS,
        external_athlete_id="i1",
        access_token=SecretStr("fake-access"),
        scopes=("ACTIVITY:READ",),
        expires_in=expires_in,
    )


async def test_connecting_stores_the_grant_under_the_user_at_the_clocks_time() -> None:
    connections = FakeConnections()
    user_id = uuid4()

    await connect_external_account(user_id, _grant(), connections=connections, clock=FakeClock())

    assert await connections.get(user_id, INTERVALS) == ExternalConnection(
        user_id=user_id,
        provider=INTERVALS,
        external_athlete_id="i1",
        access_token=SecretStr("fake-access"),
        refresh_token=None,
        scopes=("ACTIVITY:READ",),
        expires_at=None,
        created_at=NOW,
        updated_at=NOW,
    )


async def test_a_lifetime_becomes_an_expiry_counted_from_the_clock() -> None:
    connections = FakeConnections()
    user_id = uuid4()

    await connect_external_account(
        user_id, _grant(timedelta(hours=2)), connections=connections, clock=FakeClock()
    )

    stored = await connections.get(user_id, INTERVALS)
    assert stored is not None
    assert stored.expires_at == datetime(2026, 12, 24, 0, 30, tzinfo=UTC)


async def test_disconnecting_leaves_other_users_connected() -> None:
    connections = FakeConnections()
    leaving, staying = uuid4(), uuid4()
    for user_id in (leaving, staying):
        await connect_external_account(
            user_id, _grant(), connections=connections, clock=FakeClock()
        )

    platform = FakePlatform()

    await disconnect_external_account(
        leaving, INTERVALS, connections=connections, platform=platform
    )

    assert platform.revoked == ["fake-access"]

    assert await connections.get(leaving, INTERVALS) is None
    assert await connections.get(staying, INTERVALS) is not None


@pytest.mark.parametrize(
    "error", [PlatformReconnectError(), PlatformUnavailableError("timeout")], ids=["401", "slow"]
)
async def test_a_failed_revoke_still_deletes_the_connection(error: Exception) -> None:
    connections = FakeConnections()
    user_id = uuid4()
    await connect_external_account(user_id, _grant(), connections=connections, clock=FakeClock())

    await disconnect_external_account(
        user_id, INTERVALS, connections=connections, platform=FakePlatform(error)
    )

    assert await connections.get(user_id, INTERVALS) is None


def test_a_connections_repr_hides_its_token() -> None:
    assert "fake-access" not in repr(_grant())
