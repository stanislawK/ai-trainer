"""Importing completed rides as drafts (B52, ADR-0040, #855), with fake ports and clock."""

from collections.abc import Mapping
from datetime import UTC, date, datetime
from uuid import UUID, uuid4

import pytest
from pydantic import SecretStr

from ai_trainer.application.cycling_sync import NotConnectedError, SyncCyclingRides, SyncResult
from ai_trainer.application.external_connections import connect_external_account
from ai_trainer.application.ports.conversation import FixedReply, TemplateRef
from ai_trainer.application.ports.cycling_platform import (
    CompletedRides,
    PlatformReconnectError,
    PlatformUnavailableError,
    RideImports,
)
from ai_trainer.domain.external_connections import ExternalGrant, ExternalProvider
from ai_trainer.domain.sports.cycling.imports import PlatformRide, ride_to_draft
from ai_trainer.domain.sports.cycling.payload import CyclingPayload, Ride
from tests.unit.test_external_connections import FakeConnections

REPLY = FixedReply(text="Your rides.", template=TemplateRef("rides_imported", 1))
# 23:30 on the 23rd in UTC, already the 24th in Warsaw.
NOW = datetime(2026, 12, 23, 23, 30, tzinfo=UTC)


class FakeClock:
    def now(self) -> datetime:
        return NOW


class FakePlatform:
    def __init__(self, *rides: PlatformRide, error: Exception | None = None) -> None:
        self.rides = rides
        self.error = error
        self.calls: list[tuple[str, date]] = []

    async def completed_rides(self, token: SecretStr, oldest: date) -> CompletedRides:
        self.calls.append((token.get_secret_value(), oldest))
        if self.error is not None:
            raise self.error
        return CompletedRides(rides=self.rides, skipped=2)

    async def revoke(self, token: SecretStr) -> None:
        raise AssertionError("a sync never revokes")


class FakeImports:
    """Keeps what it is given; `known` rides count as already there."""

    def __init__(self, *known: str) -> None:
        self.known = set(known)
        self.calls: list[tuple[UUID, RideImports, datetime]] = []

    async def add_new(self, user_id: UUID, imports: RideImports, *, now: datetime) -> int:
        self.calls.append((user_id, imports, now))
        return len({ride.external_id for ride in imports.rides} - self.known)


def _ride(external_id: str = "i1", measures: Mapping[str, float] | None = None) -> PlatformRide:
    values = {"moving_time_s": 3600.0} | dict(measures or {})
    return PlatformRide(
        provider="intervals_icu",
        external_id=external_id,
        occurred_on=date(2026, 12, 20),
        **values,  # type: ignore[arg-type]
    )


async def _connected(user_id: UUID) -> FakeConnections:
    connections = FakeConnections()
    grant = ExternalGrant(
        provider=ExternalProvider.INTERVALS_ICU,
        external_athlete_id="i1",
        access_token=SecretStr(f"token-of-{user_id}"),
        scopes=("ACTIVITY:READ",),
    )
    await connect_external_account(user_id, grant, connections=connections, clock=FakeClock())
    return connections


def _use_case(
    platform: FakePlatform,
    connections: FakeConnections,
    imports: FakeImports,
    *,
    retention_days: int = 14,
) -> SyncCyclingRides:
    return SyncCyclingRides(
        platform=platform,
        connections=connections,
        imports=imports,
        clock=FakeClock(),
        reply=REPLY,
        retention_days=retention_days,
    )


@pytest.mark.parametrize(
    ("timezone", "oldest"),
    [("Europe/Warsaw", date(2026, 12, 11)), ("UTC", date(2026, 12, 10))],
)
async def test_a_sync_reads_the_last_14_local_days_with_the_athletes_token(
    timezone: str, oldest: date
) -> None:
    """14 days counting today, so a discarded ride has left the window before its draft is
    purged with its conversation."""
    user_id = uuid4()
    platform = FakePlatform()

    await _use_case(platform, await _connected(user_id), FakeImports())(user_id, timezone=timezone)

    assert platform.calls == [(f"token-of-{user_id}", oldest)]


@pytest.mark.parametrize(
    ("retention_days", "oldest"), [(7, date(2026, 12, 17)), (90, date(2026, 12, 10))]
)
async def test_a_sync_reads_no_further_back_than_chats_are_kept(
    retention_days: int, oldest: date
) -> None:
    """Past that, the draft that remembers a discarded ride is gone and the ride would return."""
    user_id = uuid4()
    platform = FakePlatform()
    sync = _use_case(
        platform, await _connected(user_id), FakeImports(), retention_days=retention_days
    )

    await sync(user_id, timezone="UTC")

    assert platform.calls == [(f"token-of-{user_id}", oldest)]


async def test_new_rides_are_stored_oldest_first_and_every_activity_is_counted() -> None:
    user_id = uuid4()
    platform = FakePlatform(
        _ride("i3"), _ride("i2"), _ride("i1"), _ride("i0", {"moving_time_s": 0})
    )
    imports = FakeImports("i2")

    result = await _use_case(platform, await _connected(user_id), imports)(user_id, timezone="UTC")

    assert result == SyncResult(imported=2, already_imported=1, skipped=3)
    ((owner, stored, now),) = imports.calls
    assert (owner, now) == (user_id, NOW)
    assert [ride.external_id for ride in stored.rides] == ["i1", "i2", "i3"]
    assert (stored.provider, stored.sport_id, stored.payload_version) == (
        "intervals_icu",
        "cycling",
        2,
    )
    assert (stored.request, stored.reply) == ("Import rides from Intervals.icu", REPLY)


async def test_another_athletes_connection_is_not_used() -> None:
    platform, imports = FakePlatform(_ride()), FakeImports()

    with pytest.raises(NotConnectedError):
        await _use_case(platform, await _connected(uuid4()), imports)(uuid4(), timezone="UTC")

    assert (platform.calls, imports.calls) == ([], [])


@pytest.mark.parametrize(
    "error", [PlatformReconnectError(), PlatformUnavailableError("timeout")], ids=["401", "slow"]
)
async def test_a_platform_error_stores_nothing(error: Exception) -> None:
    user_id = uuid4()
    imports = FakeImports()

    with pytest.raises(type(error)):
        await _use_case(FakePlatform(error=error), await _connected(user_id), imports)(
            user_id, timezone="UTC"
        )

    assert imports.calls == []


def _drafted(ride: PlatformRide) -> Ride:
    draft = ride_to_draft(ride, "Europe/Warsaw")
    assert draft is not None
    (activity,) = CyclingPayload.model_validate(draft.payload).activities
    assert draft.duration_min == activity.moving_time_min
    assert (draft.timezone, draft.date_source) == ("Europe/Warsaw", "stated")
    return activity


def test_seconds_and_metres_become_minutes_and_km() -> None:
    ride = _drafted(
        _ride(measures={"moving_time_s": 5430, "distance_m": 40_233.6, "avg_hr": 147.6})
    )

    assert ride.moving_time_min == 91  # 90.5 rounds half up, as the stored measures do
    assert ride.distance is not None
    assert (ride.distance.original, ride.distance.km) == ("40.23 km", 40.23)
    assert ride.avg_hr == 148


@pytest.mark.parametrize(
    ("measure", "value", "field"),
    [
        ("moving_time_s", 100_000, "moving_time_min"),
        ("distance_m", 1e9, "distance"),
        ("distance_m", -5, "distance"),
        ("avg_watts", -1, "avg_watts"),
        ("weighted_watts", 1e12, "weighted_watts"),
        ("avg_hr", 0, "avg_hr"),
        ("training_load", 1e6, "training_load"),
    ],
)
def test_an_out_of_range_measure_is_dropped_and_the_rest_kept(
    measure: str, value: float, field: str
) -> None:
    good = {"moving_time_s": 3600.0, "distance_m": 30_000.0, "avg_watts": 200.0}

    ride = _drafted(_ride(measures=good | {measure: value}))

    assert getattr(ride, field) is None
    kept = {"moving_time_min": 60, "avg_watts": 200} | {field: None}
    assert {name: getattr(ride, name) for name in kept} == kept
    assert ride.external_activity_id == "i1"


@pytest.mark.parametrize("measures", [{"moving_time_s": 0.0}, {"moving_time_s": -9.0}])
def test_a_ride_with_neither_duration_nor_distance_makes_no_draft(
    measures: dict[str, float],
) -> None:
    assert ride_to_draft(_ride(measures={"avg_watts": 200, **measures}), "UTC") is None
